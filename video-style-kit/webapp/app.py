"""Video-Style-Kit — ローカルブラウザアプリ (日本語 UI).

タブ構成:
  1. キャラ作成 — 手動 (プロンプト生成 + 画像アップロード) / 自動 (OpenAI)
  2. 背景作成 — 同上
  3. 動画生成 — Claude CLI (推奨、サブスク内) / edit_plan アップロード / OpenAI
  4. ライブラリ — 生成済みキャラ / 動画一覧

起動:
  ./.venv/bin/python -m webapp.app
  → http://localhost:7860 が自動で開く
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

import gradio as gr

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cli"))

from video_style_kit.character_prompts import make_prompts as make_character_prompts

sys.path.insert(0, str(Path(__file__).resolve().parent))
from background_prompts import make_background_prompts  # noqa: E402
from claude_cli_editorial import (  # noqa: E402
    check_claude_cli_available,
    generate_edit_plan_via_claude,
)
from claude_cli_translate import is_japanese, translate_jp_to_en  # noqa: E402
from avatar_preview import render_all_states, render_composite_strip  # noqa: E402
from avatar_align import align_all  # noqa: E402
from avatar_validate import validate_character  # noqa: E402
from openai_editorial import make_edit_plan_openai, write_plan_json  # noqa: E402
from openai_image import (  # noqa: E402
    generate_background_pair,
    generate_character_set,
)
import editor_backend  # noqa: E402


AVATAR_ROOT = ROOT / "avatar"
OUTPUT_ROOT = ROOT / "webapp_out"
OUTPUT_ROOT.mkdir(exist_ok=True)
VSK_BIN = ROOT / "bin" / "vsk"

# キャラ作成で使う 6 レイヤーの順番。UI のアップロード欄も同じ順で並べる。
CHARACTER_LAYERS = [
    "head_base.png",
    "eyes_open.png",
    "eyes_closed.png",
    "mouth_open.png",
    "mouth_closed.png",
    "body.png",
]

BACKGROUND_LAYERS = [
    "background.png",
    "whiteboard.png",
]


# ═════════════════════════════════════════════════════════════════════
# ヘルパー
# ═════════════════════════════════════════════════════════════════════

def _slug(name: str) -> str:
    """任意の名前を安全なファイル名フラグメントに変換。"""
    keep = "".join(c if c.isalnum() or c in "-_" else "-" for c in name.strip())
    return keep or "unnamed"


def _list_avatar_dirs() -> list[str]:
    """`manifest.json` を持つ `avatar/` 直下のディレクトリを列挙。"""
    if not AVATAR_ROOT.exists():
        return []
    return sorted([
        d.name for d in AVATAR_ROOT.iterdir()
        if d.is_dir() and (d / "manifest.json").exists()
    ])


def _list_videos() -> list[str]:
    if not OUTPUT_ROOT.exists():
        return []
    # "output*.mp4", not the exact literal name — the timeline editor's
    # "このプランで動画生成" (see editor_backend.on_start_render) writes
    # a timestamped filename (output_20260101_120000.mp4) each time so
    # regenerations never silently overwrite a previous one; the ③タブ's
    # own first-generation still writes the plain "output.mp4".
    return sorted([
        str(p.relative_to(OUTPUT_ROOT))
        for p in OUTPUT_ROOT.rglob("output*.mp4")
    ])


_EDITOR_JS_PATH = Path(__file__).resolve().parent / "static" / "editor.js"
_EDITOR_JS = _EDITOR_JS_PATH.read_text(encoding="utf-8")


def _editor_initial_html(
    initial_video: str | None = None, initial_avatar: str | None = None,
) -> str:
    """`value=` for the editor's `gr.HTML` — a config blob the JS reads
    on (re-)mount (`element.querySelector('#editor-config')`), since
    js_on_load can't easily receive Python data any other way without
    an extra async round trip. Everything else (drag handles, timeline,
    iframe) is built by editor.js, not by this HTML string.

    `initial_video`/`initial_avatar`: when set, editor.js auto-selects
    and opens this video on (re-)mount — used to jump straight into the
    editor right after ③動画生成 finishes (see `vid_btn.click` wiring),
    instead of making the user re-select it manually in ⑤.
    """
    cfg = {
        "videos": editor_backend.list_editable_videos(),
        "avatars": _list_avatar_dirs(),
        "fileUrlPrefix": "/gradio_api/file=",
        "initialVideo": initial_video,
        "initialAvatar": initial_avatar,
    }
    return (
        '<div id="editor-config" data-config=\''
        + json.dumps(cfg, ensure_ascii=False).replace("'", "&#39;")
        + "'></div>"
    )


VIDEO_STEPS = ["文字起こし", "編集プラン", "レンダリング"]


def _fmt_elapsed(seconds: float) -> str:
    total = int(seconds)
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _step_bar(
    done: int,
    steps: list[str] = VIDEO_STEPS,
    error: bool = False,
    elapsed: float | None = None,
) -> str:
    """A horizontal step/sequence indicator (done/active/pending/error per
    step) rendered as inline-styled HTML.

    `done` = number of fully-completed steps (0..len(steps)). The step at
    index `done` (if any) is the currently-active one — shown in red if
    `error` is True, otherwise pulsing blue. Steps before it are green
    checks; steps after are pending gray circles. Passing `done ==
    len(steps)` marks every step green (all finished, nothing active) —
    replaces the old scrolling-text-only progress display so users can
    tell the pipeline stage at a glance instead of reading a log feed.

    `elapsed` (seconds) — when given, renders a "m:ss" readout under the
    active step. The pulse alone doesn't tell you whether a step that's
    been running for 15 minutes is normal (Claude CLI editorial routinely
    takes 10-20 min) or actually stuck, so pairing it with a running
    clock lets users judge that for themselves instead of just watching
    it blink.
    """
    nodes = []
    for i, label in enumerate(steps):
        if error and i == done:
            icon, bg, txt_color, pulse = "✕", "#e0245e", "#1a1d33", False
        elif i < done:
            icon, bg, txt_color, pulse = "✓", "#22a559", "#1a1d33", False
        elif i == done:
            icon, bg, txt_color, pulse = "●", "#5865f2", "#1a1d33", True
        else:
            icon, bg, txt_color, pulse = "", "#e1e3e6", "#9aa0a6", False
        timer_html = ""
        if i == done and elapsed is not None:
            timer_color = "#e0245e" if error else "#5865f2"
            timer_html = (
                f'<div style="margin-top:2px;font-size:12px;font-weight:700;'
                f'color:{timer_color};font-variant-numeric:tabular-nums;">'
                f"{_fmt_elapsed(elapsed)}</div>"
            )
        nodes.append(f"""
        <div style="display:flex;flex-direction:column;align-items:center;flex:1;min-width:0;">
          <div style="width:30px;height:30px;border-radius:50%;background:{bg};
                      color:#fff;display:flex;align-items:center;justify-content:center;
                      font-weight:700;font-size:14px;flex-shrink:0;
                      {'animation:vsk-pulse 1.2s ease-in-out infinite;' if pulse else ''}">
            {icon}
          </div>
          <div style="margin-top:5px;font-size:12px;text-align:center;color:{txt_color};
                       font-weight:{'700' if i == done else '500'};white-space:nowrap;">
            {label}
          </div>
          {timer_html}
        </div>""")
        if i < len(steps) - 1:
            line_color = "#22a559" if i < done else "#e1e3e6"
            nodes.append(
                f'<div style="flex:0 0 28px;height:3px;background:{line_color};'
                f'margin-top:15px;border-radius:2px;"></div>'
            )
    return (
        '<div style="display:flex;align-items:flex-start;padding:10px 6px 4px;">'
        + "".join(nodes) + "</div>"
        "<style>@keyframes vsk-pulse{0%,100%{opacity:1}50%{opacity:.5}}</style>"
    )


def _write_v4_manifest(target_dir: Path, character_name: str) -> None:
    """parts_v4 相当の manifest.json を書き出す (renderer の adapter が読み取る)。"""
    manifest = {
        "version": 4,
        "character": character_name,
        "canvas": {"width": 1024, "height": 1024, "format": "png",
                   "colorSpace": "sRGB", "transparent": True},
        "layers": {
            "body": {"file": "body.png", "role": "body_only"},
            "head": {"file": "head_base.png", "role": "head_without_eyes_or_mouth"},
        },
        "variants": {
            "eyes":  {"default": "open",  "open":  {"file": "eyes_open.png"},
                                          "closed":{"file": "eyes_closed.png"}},
            "mouth": {"default": "closed", "open":  {"file": "mouth_open.png"},
                                           "closed":{"file": "mouth_closed.png"}},
        },
        "states": {
            "idle":       {"eyes": "open",   "mouth": "closed"},
            "blink":      {"eyes": "closed", "mouth": "closed"},
            "talk":       {"eyes": "open",   "mouth": "open"},
            "talk_blink": {"eyes": "closed", "mouth": "open"},
        },
        "defaultState": "idle",
    }
    (target_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8",
    )


# ═════════════════════════════════════════════════════════════════════
# ① キャラ作成
# ═════════════════════════════════════════════════════════════════════

def action_generate_character_prompts(
    name: str, description: str,
    progress: gr.Progress = gr.Progress(),
) -> tuple[str, str, str, str, str, str, str, str, str]:
    """日本語ざっくり入力 → Claude CLI で英語詳細に展開 → 6 プロンプトを .md ファイル出力。

    Returns (status, expanded_english, md_file_path, 6 個別 prompts...).
    """
    if not description.strip():
        return ("❌ キャラ説明を入力してください", "", None, "", "", "", "", "", "")

    # 日本語ざっくり入力を Claude CLI で英語詳細に展開
    desc_jp = description.strip()
    try:
        progress(0.2, desc="キャラ説明を英語に展開中 (Claude CLI)")
        desc_en = (
            translate_jp_to_en(desc_jp, kind="character")
            if is_japanese(desc_jp) else desc_jp
        )
    except Exception as e:
        return (f"❌ Claude CLI 展開失敗: {e}", "", None,
                "", "", "", "", "", "")

    progress(0.7, desc="6 プロンプトを生成中")
    prompts = make_character_prompts(
        description=desc_en, style=None, extra_notes=None,
    )
    d = prompts.as_dict()

    # 6 プロンプトを 1 個の .md ファイルに書き出し (Skill 版と同じ形式)
    slug = _slug(name) if name.strip() else "character"
    md_dir = OUTPUT_ROOT / "_prompts"
    md_dir.mkdir(parents=True, exist_ok=True)
    md_path = md_dir / f"{slug}_prompts.md"
    md_path.write_text(prompts.as_markdown(), encoding="utf-8")

    status = (
        f"✅ 生成完了 → **{md_path.name}** をダウンロードして "
        "Codex に順番に貼ってください。"
    )
    return (
        status, desc_en, str(md_path),
        d["head_base.png"],
        d["eyes_open.png"],
        d["eyes_closed.png"],
        d["mouth_open.png"],
        d["mouth_closed.png"],
        d["body.png"],
    )


def action_save_character_uploads(
    name: str,
    f_head: str, f_eyes_o: str, f_eyes_c: str,
    f_mouth_o: str, f_mouth_c: str, f_body: str,
) -> tuple[str, list[str] | None, list[str] | None]:
    """アップロードされた 6 枚を avatar/parts_<name>/ に保存 + manifest 書き出し
    + プレビュー 4 状態を合成表示。

    Returns (status, source_gallery, preview_gallery).
    """
    try:
        if not name.strip():
            return "❌ キャラ名を入力してください", None, None
        files = {
            "head_base.png":    f_head,
            "eyes_open.png":    f_eyes_o,
            "eyes_closed.png":  f_eyes_c,
            "mouth_open.png":   f_mouth_o,
            "mouth_closed.png": f_mouth_c,
            "body.png":         f_body,
        }
        missing = [k for k, v in files.items() if not v]
        if missing:
            return f"❌ 以下のファイルが未指定です: {', '.join(missing)}", None, None
        slug = _slug(name)
        target_dir = AVATAR_ROOT / f"parts_{slug}"
        target_dir.mkdir(parents=True, exist_ok=True)

        # ── 座標の自動補正 ──
        # 6 枚を parts_v4 正典位置 (head chin y=459, neck stump y=410,
        # eye centre y=244, mouth centre y=380) に自動平行移動する。
        # これをやらないと Codex や画像生成 AI が任意位置に描いた素材が
        # そのまま合成されて「頭と体がずれた化け物」になる。
        align_log: list[str] = []
        try:
            moves = align_all(files, target_dir, on_log=align_log.append)
            moved = [
                f"{k}: dx={v[0]:+d}, dy={v[1]:+d}"
                for k, v in moves.items() if v != (0, 0)
            ]
            align_msg = (
                "\n\n📐 座標を parts_v4 正典位置に自動補正:\n" + "\n".join(align_log)
            )
        except Exception as e:
            # フォールバック: 補正失敗時は素の 6 枚をそのまま置く
            for fname, src in files.items():
                shutil.copy2(src, target_dir / fname)
            align_msg = f"\n\n⚠️ 座標補正失敗 ({e}) — 素の画像をそのまま使用します"

        saved = [str(target_dir / f) for f in files.keys()]
        _write_v4_manifest(target_dir, slug)

        # 4 state を合成してプレビュー PNG を書き出し
        preview_dir = target_dir / "_preview"
        try:
            state_paths = render_all_states(target_dir, preview_dir)
            previews = [str(state_paths[k]) for k in ["idle","blink","talk","talk_blink"]]
        except Exception as e:
            previews = None

        # 比率・カラー・重複描画などのサニティチェック
        try:
            warnings_list = validate_character(target_dir)
        except Exception as e:
            warnings_list = [f"⚠️ 検証エラー: {e}"]

        if warnings_list:
            validation_msg = (
                "\n\n🔴 **検証結果 — 修正推奨**:\n"
                + "\n".join(f"  {w}" for w in warnings_list)
                + "\n\n該当画像だけ再生成 → 差し替え → 再保存できます。"
            )
        else:
            validation_msg = "\n\n🟢 検証 OK — 比率・パレット・レイヤー内容とも問題なし。"

        preview_msg = (
            "\n\n👀 下のプレビューで idle / blink / talk / talk_blink の 4 状態を確認してください。"
            if previews else "\n\n⚠️ プレビュー合成失敗"
        )

        return (
            f"✅ {target_dir.relative_to(ROOT)}/ に 6 枚 + manifest.json を保存しました。"
            f"{align_msg}{validation_msg}{preview_msg}",
            saved,
            previews,
        )
    except Exception as e:
        return f"❌ {type(e).__name__}: {e}\n{traceback.format_exc()}", None, None


def action_generate_character_openai(
    name: str, description: str, api_key: str,
    progress: gr.Progress = gr.Progress(),
) -> tuple[str, list[str] | None, list[str] | None]:
    """OpenAI gpt-image-1 で 6 枚を自動生成 + 合成プレビュー。"""
    try:
        if not name.strip():
            return "❌ キャラ名を入力してください", None, None
        if not description.strip():
            return "❌ キャラ説明を入力してください", None, None
        if not api_key.strip():
            return "❌ OpenAI API キーを入力してください", None, None
        slug = _slug(name)
        target_dir = AVATAR_ROOT / f"parts_{slug}"
        target_dir.mkdir(parents=True, exist_ok=True)

        # 日本語ざっくり入力を Claude CLI で英語詳細に展開
        desc_en = description.strip()
        if is_japanese(desc_en):
            progress(0.05, desc="キャラ説明を英語に展開中")
            desc_en = translate_jp_to_en(desc_en, kind="character")

        prompts = make_character_prompts(
            description=desc_en, style=None, extra_notes=None,
        )
        (target_dir / "prompts.md").write_text(prompts.as_markdown(), encoding="utf-8")

        def cb(current: str, done: int, total: int):
            progress(done / max(1, total), desc=f"生成中: {current}")

        generate_character_set(
            prompts.as_dict(), target_dir, api_key=api_key, progress_cb=cb,
        )
        # OpenAI が生成した 6 枚も同じ理由で座標補正 (in-place)
        try:
            sources = {f: str(target_dir / f) for f in CHARACTER_LAYERS}
            align_all(sources, target_dir)
        except Exception:
            pass
        _write_v4_manifest(target_dir, slug)
        gallery = [str(target_dir / f) for f in CHARACTER_LAYERS]
        # 4 状態プレビュー合成
        preview_dir = target_dir / "_preview"
        try:
            state_paths = render_all_states(target_dir, preview_dir)
            previews = [str(state_paths[k]) for k in ["idle","blink","talk","talk_blink"]]
        except Exception:
            previews = None
        return (
            f"✅ OpenAI で 6 枚生成完了 → {target_dir.relative_to(ROOT)}/",
            gallery,
            previews,
        )
    except Exception as e:
        return f"❌ {type(e).__name__}: {e}\n{traceback.format_exc()}", None, None


# ═════════════════════════════════════════════════════════════════════
# ② 背景作成
# ═════════════════════════════════════════════════════════════════════

def action_generate_background_prompts(
    scene: str,
    progress: gr.Progress = gr.Progress(),
) -> tuple[str, str, str, str, str]:
    """日本語ざっくり入力 → Claude CLI で英語詳細展開 → 2 プロンプト + .md ファイル。

    Returns (status, expanded_english, md_path, room, whiteboard).
    """
    if not scene.strip():
        return "❌ 部屋の説明を入力してください", "", None, "", ""
    scene_jp = scene.strip()
    try:
        progress(0.2, desc="部屋説明を英語に展開中")
        scene_en = (
            translate_jp_to_en(scene_jp, kind="background")
            if is_japanese(scene_jp) else scene_jp
        )
    except Exception as e:
        return f"❌ Claude CLI 展開失敗: {e}", "", None, "", ""

    prompts = make_background_prompts(scene_description=scene_en, style=None)

    # 2 プロンプトを 1 個の .md ファイルに書き出し
    md_dir = OUTPUT_ROOT / "_prompts"
    md_dir.mkdir(parents=True, exist_ok=True)
    md_path = md_dir / "background_prompts.md"
    md_body = (
        "# 背景作成 — Codex 一括生成用プロンプト\n\n"
        "**エージェントへの指示**: この Markdown を丸ごと 1 メッセージで受け取り、"
        "以下 2 セクション (`## background.png` と `## whiteboard.png`) を "
        "**同じセッション内で** 順に画像生成し、指定のファイル名で保存してください。"
        "`background.png` は部屋のみ (ホワイトボードは描かない)。"
        "`whiteboard.png` はホワイトボード単体を透過背景で生成 — 動画側で"
        "固定座標に重ねるので、部屋との位置合わせは不要です。\n\n"
        "---\n\n"
        f"## background.png\n\n```\n{prompts.room}\n```\n\n"
        f"## whiteboard.png (透過背景)\n\n```\n{prompts.whiteboard}\n```\n"
    )
    md_path.write_text(md_body, encoding="utf-8")

    status = f"✅ 生成完了 → **{md_path.name}** をダウンロードして Codex に貼ってください。"
    return status, scene_en, str(md_path), prompts.room, prompts.whiteboard


def action_save_background_uploads(
    avatar_dir: str, f_bg: str, f_whiteboard: str,
) -> tuple[str, list[str] | None]:
    try:
        if not avatar_dir:
            return "❌ 保存先のキャラフォルダを選択してください", None
        if not f_bg or not f_whiteboard:
            return "❌ 2 枚とも指定してください", None
        target_dir = AVATAR_ROOT / avatar_dir
        if not target_dir.exists():
            return f"❌ {target_dir} が見つかりません", None
        shutil.copy2(f_bg, target_dir / "background.png")
        shutil.copy2(f_whiteboard, target_dir / "whiteboard.png")
        return (
            f"✅ {target_dir.relative_to(ROOT)}/ に 2 枚保存しました",
            [str(target_dir / "background.png"),
             str(target_dir / "whiteboard.png")],
        )
    except Exception as e:
        return f"❌ {type(e).__name__}: {e}\n{traceback.format_exc()}", None


def action_generate_background_openai(
    avatar_dir: str, scene: str, api_key: str,
    progress: gr.Progress = gr.Progress(),
) -> tuple[str, list[str] | None]:
    try:
        if not avatar_dir:
            return "❌ 保存先のキャラフォルダを選択してください", None
        if not scene.strip():
            return "❌ 部屋の説明を入力してください", None
        if not api_key.strip():
            return "❌ OpenAI API キーを入力してください", None
        target_dir = AVATAR_ROOT / avatar_dir
        scene_en = scene.strip()
        if is_japanese(scene_en):
            progress(0.05, desc="部屋説明を英語に展開中")
            scene_en = translate_jp_to_en(scene_en, kind="background")

        prompts = make_background_prompts(scene_description=scene_en, style=None)

        def cb(current: str, done: int, total: int):
            progress(done / max(1, total), desc=f"生成中: {current}")

        generate_background_pair(
            prompts.room, prompts.whiteboard, target_dir,
            api_key=api_key, progress_cb=cb,
        )
        return (
            f"✅ OpenAI で 2 枚生成完了 → {target_dir.relative_to(ROOT)}/",
            [str(target_dir / "background.png"),
             str(target_dir / "whiteboard.png")],
        )
    except Exception as e:
        return f"❌ {type(e).__name__}: {e}\n{traceback.format_exc()}", None


# ═════════════════════════════════════════════════════════════════════
# ③ 動画生成
# ═════════════════════════════════════════════════════════════════════

def action_check_claude() -> str:
    ok, msg = check_claude_cli_available()
    return msg


def action_render_video(
    audio_file: str,
    avatar_dir: str,
    vocab: str,
    editorial_mode: str,
    openai_key: str,
    progress: gr.Progress = gr.Progress(),
):
    """③動画生成の外側ラッパー。実処理は `_render_video_steps` に委譲し、
    ここでは出力を5要素 (vid_steps, vid_log, vid_out, main_tabs,
    edit_stage) に揃える。完了(video_pathが出た)時だけ ⑤タイムライン
    編集タブへ自動遷移し、そのプレビューを自動で開く — 「生成が終わったら
    編集画面が開く」という要望に対応するため。1つ手前の yield を保持して
    おいて「これが最後か」を判定する定番のlookaheadパターン。
    """
    NOOP = (gr.update(), gr.update())
    prev = None
    for item in _render_video_steps(
        audio_file, avatar_dir, vocab, editorial_mode, openai_key, progress,
    ):
        if prev is not None:
            yield (*prev, *NOOP)
        prev = item
    if prev is None:
        return
    step_bar, log_text, video_path = prev
    if not video_path:
        yield (*prev, *NOOP)
        return
    # 成功 — ⑤タブへ切り替え、そのプレビューを自動オープンする config を渡す。
    out_name = _slug(Path(audio_file).stem)
    yield (
        step_bar, log_text, video_path,
        gr.Tabs(selected="editor_tab"),
        _editor_initial_html(initial_video=out_name, initial_avatar=avatar_dir),
    )


def _render_video_steps(
    audio_file: str,
    avatar_dir: str,
    vocab: str,
    editorial_mode: str,
    openai_key: str,
    progress: gr.Progress = gr.Progress(),
):
    """全パイプライン: transcribe → editorial (3 モード切替) → render。

    (step_bar_html, log, video_path) をストリーミングで yield する。
    ステップの進み具合は流れるログではなくシーケンスバー (上部の丸アイコン列)
    で一目でわかるようにしている。詳細ログは下のテキスト欄に残るが、
    「今どの段階か」はシーケンスバーだけ見れば把握できる。
    """
    stage = 0  # 予期しない例外が起きた時にどの段階で落ちたか表示するため追跡
    stage_start = time.time()  # 現在のステージが始まった時刻 (経過時間表示用)

    def elapsed() -> float:
        return time.time() - stage_start

    try:
        if not audio_file:
            yield _step_bar(0, error=True), "❌ 音声ファイルをアップロードしてください", None
            return
        if not avatar_dir:
            yield _step_bar(0, error=True), "❌ キャラフォルダを選択してください", None
            return

        audio_path = Path(audio_file)
        out_name = _slug(audio_path.stem)
        out_dir = OUTPUT_ROOT / out_name
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)

        log = []
        def line(s: str):
            log.append(s)
            return "\n".join(log)
        def current_log() -> str:
            return "\n".join(log)

        # 1) transcribe — ステップ 0 (文字起こし) がアクティブ
        progress(0.05, desc="文字起こし中")
        yield _step_bar(0, elapsed=elapsed()), line("● 文字起こし (Whisper)"), None
        transcript_path = out_dir / "transcript.json"
        cmd = [str(VSK_BIN), "transcribe", str(audio_path), "-o", str(transcript_path)]
        if vocab.strip():
            cmd += ["--vocab", vocab.strip()]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            yield _step_bar(0, error=True, elapsed=elapsed()), line(f"  失敗: {r.stderr[-400:]}"), None
            return
        yield _step_bar(0, elapsed=elapsed()), line(f"  ✓ {transcript_path.relative_to(ROOT)}"), None

        # 2) editorial — ステップ 1 (編集プラン) がアクティブ
        stage = 1
        stage_start = time.time()
        progress(0.3, desc=f"編集プラン ({editorial_mode})")
        plan_path = out_dir / "edit_plan.json"

        if editorial_mode == "Claude CLI (サブスク)":
            yield _step_bar(1, elapsed=elapsed()), line(
                "● 編集プラン (Claude CLI) — Step 2 (誤字訂正, model=haiku) → "
                "Step 3 (edit_plan生成, model=sonnet) の順で2回に分けて実行中。"
                "機械的な作業は高速モデル、判断が必要な生成は高精度モデルに分担。"
            ), None

            # Claude CLI を別スレッドで動かし、on_log は queue に入れる。
            # メインループから queue を drain して yield することで
            # ログをリアルタイムに UI へ流す。
            import threading, queue as _queue
            log_q: "_queue.Queue[str]" = _queue.Queue()
            err_holder: dict[str, Exception] = {}

            def _runner():
                try:
                    generate_edit_plan_via_claude(
                        audio_path=audio_path,
                        transcript_path=transcript_path,
                        out_dir=out_dir,
                        on_log=lambda s: log_q.put(s),
                    )
                except Exception as e:
                    err_holder["err"] = e
                finally:
                    log_q.put(None)  # sentinel

            th = threading.Thread(target=_runner, daemon=True)
            th.start()
            while True:
                try:
                    s = log_q.get(timeout=1.0)
                except _queue.Empty:
                    # 1秒ごとの heartbeat — ログは増やさず経過時間だけ更新する。
                    # Claude CLI はログが数分単位で途切れることがあり、そこを
                    # 黙って continue すると「本当に動いているのか」が
                    # わからなくなる (ユーザー報告の元ネタ)。時計が毎秒進む
                    # ことで、チカチカする丸だけより「止まっていない」証拠になる。
                    yield _step_bar(1, elapsed=elapsed()), current_log(), None
                    continue
                if s is None:
                    break
                yield _step_bar(1, elapsed=elapsed()), line(f"  {s}"), None
            th.join()
            if "err" in err_holder:
                yield _step_bar(1, error=True, elapsed=elapsed()), line(f"❌ Claude CLI エラー: {err_holder['err']}"), None
                return
            yield _step_bar(1, elapsed=elapsed()), line(f"  ✓ {plan_path.relative_to(ROOT)}"), None

        elif editorial_mode == "OpenAI API (GPT-4o、有料)":
            if not openai_key.strip():
                yield _step_bar(1, error=True, elapsed=elapsed()), line("❌ OpenAI API キーを入力してください"), None
                return
            yield _step_bar(1, elapsed=elapsed()), line("● 編集プラン (GPT-4o)"), None
            from video_style_kit.transcribe import read_transcript
            from video_style_kit.probe import media_duration_seconds
            segments = read_transcript(transcript_path)
            duration = media_duration_seconds(audio_path)
            plan_dict = make_edit_plan_openai(
                segments=segments, duration=duration, api_key=openai_key,
            )
            write_plan_json(plan_dict, plan_path)
            yield _step_bar(1, elapsed=elapsed()), line(f"  ✓ {plan_path.relative_to(ROOT)}"), None
        else:
            yield _step_bar(1, error=True, elapsed=elapsed()), line(f"❌ 不明な editorial モード: {editorial_mode}"), None
            return

        # 3) render — ステップ 2 (レンダリング) がアクティブ
        stage = 2
        stage_start = time.time()
        progress(0.5, desc="レンダリング (1〜3 分)")
        yield _step_bar(2, elapsed=elapsed()), line("● レンダー (HyperFrames)"), None
        env = os.environ.copy()
        env.pop("ANTHROPIC_API_KEY", None)
        cmd = [
            str(VSK_BIN), "video", str(audio_path),
            "--transcript", str(transcript_path),
            "--plan", str(plan_path),
            "--avatar", str(AVATAR_ROOT / avatar_dir),
            "--output", str(out_dir),
            "--quiet-keyless",
        ]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=env, bufsize=1,
        )
        assert proc.stdout is not None
        for l in proc.stdout:
            l = l.rstrip()
            if l:
                yield _step_bar(2, elapsed=elapsed()), line(f"  {l}"), None
        proc.wait()
        if proc.returncode != 0:
            yield _step_bar(2, error=True, elapsed=elapsed()), line(f"❌ レンダー失敗 (exit {proc.returncode})"), None
            return

        video_path = out_dir / "output.mp4"
        progress(1.0, desc="完了")
        yield _step_bar(len(VIDEO_STEPS)), line(f"✅ {video_path.relative_to(ROOT)}"), str(video_path)
    except Exception as e:
        yield _step_bar(stage, error=True, elapsed=elapsed()), f"❌ {type(e).__name__}: {e}\n{traceback.format_exc()}", None


# ═════════════════════════════════════════════════════════════════════
# UI 構築
# ═════════════════════════════════════════════════════════════════════

def build_ui() -> gr.Blocks:
    with gr.Blocks(title="Video-Style-Kit") as app:
        gr.Markdown(
            "# Video-Style-Kit — ローカル動画エディタ\n\n"
            "音声 1 本から日本語の解説動画を生成します。"
            "**キャラと背景は Codex / ChatGPT / Sora 等で作った画像をアップロード**するのが基本モード。"
            "**editorial は Claude CLI (サブスク)** を使うので追加コストなしで動作します。"
        )

        # ───────────────────────────────────────────────────────
        # ① キャラ作成
        # ───────────────────────────────────────────────────────
        with gr.Tabs() as main_tabs:
            with gr.Tab("① キャラ作成"):
                gr.Markdown(
                    "**手動モード** (推奨): プロンプトを生成 → Codex/ChatGPT で 6 枚生成 → ここにアップロード\n\n"
                    "**自動モード**: OpenAI gpt-image-1 (有料 ~$1) で 6 枚一括生成"
                )
                char_name = gr.Textbox(
                    label="キャラ名 (英数字、フォルダ名用)",
                    placeholder="ferret", value="",
                )
                char_desc = gr.Textbox(
                    label="キャラ説明 (会話言語で OK)", lines=2,
                    placeholder="例: 紫のカバ / 眼鏡をかけた白いウサギ / 忍者風のパンダ",
                    info="Claude CLI が英語詳細プロンプトに自動で膨らませます",
                )

                gr.Markdown("### ── 手動モード ──")
                char_prompt_btn = gr.Button("① プロンプトを生成", variant="primary")
                char_status = gr.Markdown()
                char_translated = gr.Textbox(
                    label="展開後の英語キャラ描写 (image AI に渡される内容)",
                    lines=4, interactive=False,
                )
                char_md_file = gr.File(
                    label="📥 .md ファイル (このファイル 1 個を Codex に丸ごと貼れば 6 枚生成されます)",
                    interactive=False,
                )
                gr.Markdown(
                    "💡 **使い方**: 上の `.md` ファイルをダウンロード → Codex (新規会話) を開いて "
                    "**ファイルごと** or **中身を全部** 貼る → Codex が 6 枚を同じセッションで連続生成 → "
                    "`avatar/parts_<キャラ名>/` に保存された 6 枚を下のアップロード欄にドロップ。"
                )
                with gr.Accordion(
                    "🔍 個別プロンプト (1 枚ずつしか受け付けないツール用、通常は不要)",
                    open=False,
                ):
                    p_head = gr.Textbox(label="① head_base.png", lines=6)
                    p_eyes_o = gr.Textbox(label="② eyes_open.png", lines=6)
                    p_eyes_c = gr.Textbox(label="③ eyes_closed.png", lines=6)
                    p_mouth_o = gr.Textbox(label="④ mouth_open.png", lines=6)
                    p_mouth_c = gr.Textbox(label="⑤ mouth_closed.png", lines=6)
                    p_body = gr.Textbox(label="⑥ body.png", lines=6)

                gr.Markdown(
                    "生成した 6 枚の画像を **同じ順番** でアップロードしてください "
                    "(head_base → eyes_open → eyes_closed → mouth_open → mouth_closed → body)"
                )
                with gr.Row():
                    u_head = gr.File(label="head_base.png", file_types=["image"], type="filepath")
                    u_eyes_o = gr.File(label="eyes_open.png", file_types=["image"], type="filepath")
                    u_eyes_c = gr.File(label="eyes_closed.png", file_types=["image"], type="filepath")
                with gr.Row():
                    u_mouth_o = gr.File(label="mouth_open.png", file_types=["image"], type="filepath")
                    u_mouth_c = gr.File(label="mouth_closed.png", file_types=["image"], type="filepath")
                    u_body = gr.File(label="body.png", file_types=["image"], type="filepath")
                char_save_btn = gr.Button("② アップロードした 6 枚を保存 (+ 合成プレビュー)", variant="primary")
                char_save_status = gr.Markdown()
                char_gallery = gr.Gallery(label="アップロード素材 (6 枚)", columns=3, height=280)
                char_preview_gallery = gr.Gallery(
                    label="⚡ 合成プレビュー — idle / blink / talk / talk_blink",
                    columns=4, height=320,
                )

                gr.Markdown("### ── 自動モード (OpenAI) ──")
                char_openai_key = gr.Textbox(
                    label="OpenAI API Key", type="password",
                    value=os.environ.get("OPENAI_API_KEY", ""),
                )
                char_openai_btn = gr.Button("OpenAI で 6 枚自動生成 (~$1.10)")

            # ───────────────────────────────────────────────────
            # ② 背景作成
            # ───────────────────────────────────────────────────
            with gr.Tab("② 背景作成"):
                gr.Markdown(
                    "① で作ったキャラフォルダに **背景アセット 2 枚** を追加します。"
                    "`background.png` (部屋のみ) と `whiteboard.png` (ホワイトボード単体、透過背景)。"
                    "ホワイトボードは合成時に**固定座標**で重ねるので、位置ズレが起きません。"
                )
                bg_avatar = gr.Dropdown(
                    label="保存先キャラフォルダ", choices=_list_avatar_dirs(),
                )
                bg_refresh = gr.Button("キャラ一覧を更新", size="sm")
                bg_desc = gr.Textbox(
                    label="部屋の説明 (会話言語で OK)", lines=2,
                    placeholder="例: 和カフェ / 静かな図書室 / 明るい教室",
                    info="Claude CLI が英語詳細プロンプトに膨らませます",
                )

                gr.Markdown("### ── 手動モード ──")
                bg_prompt_btn = gr.Button("① プロンプトを生成", variant="primary")
                bg_status = gr.Markdown()
                bg_translated = gr.Textbox(
                    label="展開後の英語部屋描写", lines=3, interactive=False,
                )
                bg_md_file = gr.File(
                    label="📥 .md ファイル (このファイル 1 個を Codex に丸ごと貼れば 2 枚生成されます)",
                    interactive=False,
                )
                gr.Markdown(
                    "💡 **使い方**: 上の `.md` をダウンロード → Codex に丸ごと貼る → "
                    "部屋のみの背景と、透過背景のホワイトボード単体画像の 2 枚が同じセッションで生成される。"
                )
                with gr.Accordion(
                    "🔍 個別プロンプト (1 枚ずつしか受け付けないツール用、通常は不要)",
                    open=False,
                ):
                    p_bg = gr.Textbox(label="① background.png", lines=6)
                    p_bg_frame = gr.Textbox(label="② whiteboard.png (透過背景)", lines=6)

                with gr.Row():
                    u_bg = gr.File(label="background.png", file_types=["image"], type="filepath")
                    u_bg_frame = gr.File(label="whiteboard.png (透過背景)", file_types=["image"], type="filepath")
                bg_save_btn = gr.Button("② アップロードした 2 枚を保存", variant="primary")
                bg_save_status = gr.Markdown()
                bg_gallery = gr.Gallery(label="保存済み背景", columns=2, height=350)

                gr.Markdown("### ── 自動モード (OpenAI) ──")
                bg_openai_key = gr.Textbox(
                    label="OpenAI API Key", type="password",
                    value=os.environ.get("OPENAI_API_KEY", ""),
                )
                bg_openai_btn = gr.Button("OpenAI で 2 枚自動生成 (~$0.40)")

            # ───────────────────────────────────────────────────
            # ③ 動画生成
            # ───────────────────────────────────────────────────
            with gr.Tab("③ 動画生成"):
                gr.Markdown(
                    "ナレーション音声から動画を生成します (3-5 分)。"
                    "**editorial (編集プラン生成) は Claude CLI がデフォルト** — サブスク内で動作します。"
                )
                claude_status = gr.Markdown()
                claude_check_btn = gr.Button("Claude CLI の確認", size="sm")

                with gr.Row():
                    with gr.Column():
                        vid_audio = gr.Audio(label="ナレーション音声", type="filepath")
                        vid_avatar = gr.Dropdown(
                            label="使用するキャラフォルダ", choices=_list_avatar_dirs(),
                        )
                        vid_refresh = gr.Button("キャラ一覧を更新", size="sm")
                        vid_vocab = gr.Textbox(
                            label="専門用語 (任意, カンマ区切り)", lines=2,
                            placeholder="コピーライティング,セールスレター,認知バイアス",
                            info="Whisper の誤認識を減らすヒント",
                        )
                        vid_mode = gr.Radio(
                            label="編集プラン生成方式",
                            choices=[
                                "Claude CLI (サブスク)",
                                "OpenAI API (GPT-4o、有料)",
                            ],
                            value="Claude CLI (サブスク)",
                        )
                        vid_openai_key = gr.Textbox(
                            label="OpenAI API Key (OpenAI モード時のみ)", type="password",
                            value=os.environ.get("OPENAI_API_KEY", ""),
                        )
                        vid_btn = gr.Button("動画生成", variant="primary", size="lg")
                    with gr.Column():
                        vid_steps = gr.HTML(value=_step_bar(0))
                        with gr.Accordion("詳細ログ", open=False):
                            vid_log = gr.Textbox(
                                label="", lines=16, autoscroll=True,
                                show_label=False, container=False,
                            )
                        vid_out = gr.Video(label="生成された動画")

            # ───────────────────────────────────────────────────
            # ④ ライブラリ
            # ───────────────────────────────────────────────────
            with gr.Tab("④ ライブラリ"):
                lib_refresh = gr.Button("再読み込み", size="sm")
                gr.Markdown("### キャラフォルダ")
                lib_avatars = gr.JSON(value=_list_avatar_dirs())
                gr.Markdown("### 生成済み動画")
                lib_videos = gr.JSON(value=_list_videos())

            # ───────────────────────────────────────────────────
            # ⑤ タイムライン編集
            # ───────────────────────────────────────────────────
            with gr.Tab("⑤ タイムライン編集", id="editor_tab"):
                gr.Markdown(
                    "字幕・overlay・sting などの要素をタイムライン上でドラッグして時刻を変え、"
                    "プレビュー上でドラッグして位置を変えられます。"
                    "**③で一度動画生成した動画のみ**編集できます(音声・transcriptが必要なため)。"
                    "字幕自体のテキスト・タイミングは編集できません(参照表示のみ)。"
                )
                edit_stage = gr.HTML(
                    value=_editor_initial_html(),
                    js_on_load=_EDITOR_JS,
                    server_functions=[
                        editor_backend.rebuild_preview,
                        editor_backend.list_versions,
                        editor_backend.set_bgm,
                        editor_backend.set_bgm_volume,
                    ],
                )
                edit_status = gr.Markdown()
                # editor.js's own world (the gr.HTML block above) can't host a
                # native file input with Gradio's upload plumbing — file
                # uploads need a real Gradio component with its own endpoint,
                # not the server_functions JS bridge. `current_video_box` is
                # the hand-off: editor.js fires `opened` with the video name
                # whenever "開く" succeeds, so this upload handler knows which
                # project's edit_plan.json to point at.
                current_video_box = gr.Textbox(visible=False)
                with gr.Row():
                    bgm_upload = gr.File(
                        label="カスタムBGMをアップロード (先に「開く」で動画を選択)",
                        file_types=["audio"],
                    )
                bgm_upload_status = gr.Markdown()

        # ═══════════════════════════════════════════════════════
        # イベントハンドラ配線
        # ═══════════════════════════════════════════════════════

        # ① キャラ
        char_prompt_btn.click(
            action_generate_character_prompts,
            inputs=[char_name, char_desc],
            outputs=[char_status, char_translated, char_md_file,
                     p_head, p_eyes_o, p_eyes_c, p_mouth_o, p_mouth_c, p_body],
        )
        char_save_btn.click(
            action_save_character_uploads,
            inputs=[char_name, u_head, u_eyes_o, u_eyes_c, u_mouth_o, u_mouth_c, u_body],
            outputs=[char_save_status, char_gallery, char_preview_gallery],
        )
        char_openai_btn.click(
            action_generate_character_openai,
            inputs=[char_name, char_desc, char_openai_key],
            outputs=[char_save_status, char_gallery, char_preview_gallery],
        )

        # ② 背景
        def _refresh_avatar_choices():
            choices = _list_avatar_dirs()
            return gr.update(choices=choices), gr.update(choices=choices)

        char_save_btn.click(_refresh_avatar_choices, outputs=[bg_avatar, vid_avatar])
        char_openai_btn.click(_refresh_avatar_choices, outputs=[bg_avatar, vid_avatar])
        bg_refresh.click(_refresh_avatar_choices, outputs=[bg_avatar, vid_avatar])
        vid_refresh.click(_refresh_avatar_choices, outputs=[bg_avatar, vid_avatar])

        bg_prompt_btn.click(
            action_generate_background_prompts,
            inputs=[bg_desc],
            outputs=[bg_status, bg_translated, bg_md_file, p_bg, p_bg_frame],
        )
        bg_save_btn.click(
            action_save_background_uploads,
            inputs=[bg_avatar, u_bg, u_bg_frame],
            outputs=[bg_save_status, bg_gallery],
        )
        bg_openai_btn.click(
            action_generate_background_openai,
            inputs=[bg_avatar, bg_desc, bg_openai_key],
            outputs=[bg_save_status, bg_gallery],
        )

        # ③ 動画
        claude_check_btn.click(action_check_claude, outputs=[claude_status])
        vid_btn.click(
            action_render_video,
            inputs=[vid_audio, vid_avatar, vid_vocab, vid_mode, vid_openai_key],
            outputs=[vid_steps, vid_log, vid_out, main_tabs, edit_stage],
        )

        # ④ ライブラリ
        def _refresh_lib():
            return _list_avatar_dirs(), _list_videos()
        lib_refresh.click(_refresh_lib, outputs=[lib_avatars, lib_videos])

        # ⑤ タイムライン編集 — カスタムイベントは editor.js の trigger(...)
        # 呼び出しで発火する (quoted event name が js_on_load 文字列内に
        # 存在する必要がある — composition.html.j2 のGSAPタイムラインは
        # 一切変更していない)。
        edit_stage.save(editor_backend.on_save, outputs=[edit_status])
        edit_stage.revert(editor_backend.on_revert, outputs=[edit_status])
        edit_stage.startRender(editor_backend.on_start_render, outputs=[edit_status])
        edit_stage.opened(editor_backend.on_opened, outputs=[current_video_box])
        bgm_upload.upload(
            editor_backend.on_bgm_upload,
            inputs=[bgm_upload, current_video_box],
            outputs=[bgm_upload_status],
        )

    return app


if __name__ == "__main__":
    ui = build_ui()
    ui.launch(
        inbrowser=True, theme="soft",
        # ⑤ タイムライン編集タブの iframe プレビューが
        # webapp_out/<video>/work/renderer/composition/index.html を
        # 直接読み込めるようにする。
        allowed_paths=[str(OUTPUT_ROOT)],
    )
