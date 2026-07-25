"""Backend handlers for the timeline editor tab (webapp/app.py).

Kept in its own module — `app.py` was already large before this feature,
and this module's concerns (patch edit_plan.json, rebuild a preview
composition, manage plan versions) are self-contained enough to live
apart from the rest of the Gradio UI wiring.

Design recap (see /Users/user/.claude/plans/swirling-beaming-hippo.md):
  - `rebuild_preview` / `list_versions` are called from
    JS via `gr.HTML(server_functions=[...])` — the JS `await`s a
    return value directly.
  - `on_save` / `on_revert` / `on_start_render` are registered as
    custom-event listeners (`html_component.save(...)`, `.revert(...)`,
    `.startRender(...)`) driven by `trigger()` calls in editor.js —
    fire-and-forget from JS's perspective, Python updates other Gradio
    components (status text, version dropdown) as the event's outputs.
"""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import gradio as gr

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cli"))

from video_style_kit.avatar import assign_expressions, load_avatar  # noqa: E402
from video_style_kit.config import load_preset  # noqa: E402
from video_style_kit.editorial import EditPlan, read_plan, write_plan  # noqa: E402
from video_style_kit.probe import media_duration_seconds  # noqa: E402
from video_style_kit.renderer.hyperframes import HyperFramesRenderer  # noqa: E402
from video_style_kit.transcribe import read_transcript  # noqa: E402
from video_style_kit.video_pipeline import (  # noqa: E402
    build_render_spec,
    run_video_pipeline,
)

OUTPUT_ROOT = ROOT / "webapp_out"
AVATAR_ROOT = ROOT / "avatar"

# Fields that live under overlays[i]["position"] rather than top-level —
# every other editable field (start/end/at/duration/label) is top-level
# across scene_track/overlays/negations/affirmations/insights/surprises.
_OVERLAY_POSITION_FIELDS = {"x", "y", "size", "x_locked", "y_locked", "size_locked"}


def list_editable_videos() -> list[str]:
    if not OUTPUT_ROOT.exists():
        return []
    return sorted(
        d.name for d in OUTPUT_ROOT.iterdir()
        if d.is_dir() and (d / "edit_plan.json").exists()
    )


def _find_staged_audio(out_dir: Path) -> Path | None:
    """The original upload is a Gradio temp file that may be GC'd by the
    time the editor opens — find the DURABLE copy of the PRISTINE
    narration (never a BGM-mixed derivative of it).

    `audio_wrapped.mp4` (written once by `run_video_pipeline`'s step 1,
    for audio-only inputs) is checked first because it's guaranteed
    untouched after creation. The composition's own staged copy is only
    a fallback for older outputs that predate it — and even there,
    `audio_with_bgm.m4a` is explicitly excluded: it's `_mix_bgm`'s own
    OUTPUT, copied into `composition/assets/` as the render's audio
    source. Returning it here as if it were the raw narration meant
    every `rebuild_preview` call re-mixed BGM on top of the PREVIOUS
    call's already-mixed result — compounding louder and noisier with
    every single preview rebuild, not just once.
    """
    wrapped = out_dir / "work" / "audio_wrapped.mp4"
    if wrapped.exists():
        return wrapped
    comp_assets = out_dir / "work" / "renderer" / "composition" / "assets"
    if comp_assets.is_dir():
        for p in comp_assets.iterdir():
            if (
                p.is_file()
                and p.suffix.lower() in (".mp3", ".wav", ".m4a", ".mp4")
                and p.stem != "audio_with_bgm"
            ):
                return p
    return None


def _find_transcript(out_dir: Path) -> Path | None:
    corrected = out_dir / "transcript.corrected.json"
    if corrected.exists():
        return corrected
    raw = out_dir / "transcript.json"
    if raw.exists():
        return raw
    work_raw = out_dir / "work" / "transcript.json"
    if work_raw.exists():
        return work_raw
    return None


def _apply_edits(plan: EditPlan, edits: list[dict]) -> None:
    """Mutate `plan` in place per a list of `{id, ...fields}` patches,
    where `id` is `"{list_name}:{index}"` (see backend.py's `plan_id`
    scheme). Unknown ids / out-of-range indices are silently skipped —
    the plan may have been regenerated since the editor last loaded it."""
    for e in edits:
        eid = e.get("id", "")
        if eid == "avatar":
            # Not a list item — a single top-level plan.avatar_x/y pair
            # (same x_locked/y_locked trust model as everything else).
            for k, v in e.items():
                if k in ("x", "y"):
                    setattr(plan, "avatar_" + k, v)
                elif k in ("x_locked", "y_locked"):
                    setattr(plan, "avatar_" + k, v)
            continue
        if ":" not in eid:
            continue
        list_name, idx_str = eid.split(":", 1)
        try:
            idx = int(idx_str)
        except ValueError:
            continue
        if list_name == "captions":
            _apply_caption_override(plan, idx, e)
            continue
        lst = getattr(plan, list_name, None)
        if not isinstance(lst, list) or idx >= len(lst):
            continue
        item = lst[idx]
        if not isinstance(item, dict):
            continue
        for k, v in e.items():
            if k == "id":
                continue
            if list_name == "overlays" and k in _OVERLAY_POSITION_FIELDS:
                item.setdefault("position", {})[k] = v
            elif list_name == "scene_track" and k in ("x", "y"):
                # scene_track's x/y drag reports an ABSOLUTE pixel
                # position (matching overlays/stings' convention), but
                # the render side only knows how to apply a CSS
                # transform OFFSET from the slide's own default center
                # (see backend.py's `content_dx`/`content_dy`) — store
                # under a distinct key so it's never confused with the
                # slide's own default centring.
                item["content_" + k] = v
            else:
                item[k] = v


def _apply_caption_override(plan: EditPlan, idx: int, e: dict) -> None:
    """Captions have no stable identity in `edit_plan.json` — they're
    fully re-derived from the transcript on every build (see
    `_captions_from_plan`). Store edits in `plan.caption_overrides`,
    keyed by index into that build's caption list, and apply them on
    top after regeneration instead."""
    entry = next((o for o in plan.caption_overrides if o.get("index") == idx), None)
    if entry is None:
        entry = {"index": idx}
        plan.caption_overrides.append(entry)
    for k, v in e.items():
        if k == "id":
            continue
        entry[k] = v


def _emphasis_elements(plan: EditPlan) -> list[dict]:
    """Emphasis never reaches backend.py's RenderSpec (it's folded into
    caption run colors upstream, in `_captions_from_plan`) and has no
    pixel position — so it isn't part of `edit_meta.json`. Build its
    editor-facing entries directly from the plan here instead."""
    out = []
    for i, em in enumerate(plan.emphasis or []):
        out.append({
            "id": f"emphasis:{i}",
            "track": "emphasis",
            "start": float(em.get("start", 0.0)),
            "end": float(em.get("end", em.get("start", 0.0) + 0.3)),
            "label": em.get("word", ""),
            "editable_fields": ["start", "end"],
            "note": (
                "ハイライト対象は単語のテキストマッチで決まるため、"
                "時刻をずらしてもハイライトされる単語自体は移動しません。"
            ),
        })
    return out


def _next_version_number(versions_dir: Path) -> int:
    existing = list(versions_dir.glob("edit_plan.v*.json"))
    nums = []
    for p in existing:
        try:
            nums.append(int(p.stem.rsplit("v", 1)[-1]))
        except ValueError:
            continue
    return (max(nums) + 1) if nums else 1


async def rebuild_preview(args: list) -> dict:
    """Rebuild a preview composition (no video encode) from the plan on
    disk plus in-memory-only edits. Never writes edit_plan.json — that
    only happens on explicit save (`on_save`). Safe to call repeatedly
    (e.g. after every drag-end) since it never touches the network
    (B-roll is skipped: `section_broll={}`).

    Takes a single `args` list, not 3 separate parameters — Gradio's
    `gr.HTML(server_functions=...)` bridge only auto-unwraps a JS call
    with exactly ONE argument (`server.fn(x)` → Python `fn(x)`); a call
    with multiple arguments (`server.fn(a, b, c)`) is bundled into ONE
    array and lands entirely in the first parameter instead of being
    spread across three (confirmed by reading the bundled frontend JS:
    `n.length===1&&(n=n[0])` in `gradio/templates/frontend/assets/
    index-DPvEbAoz.js`'s `q()` — no equivalent spread happens
    server-side for longer arrays). editor.js calls
    `server.rebuild_preview(video, avatar, edits_json)` with 3 args,
    so this must accept them bundled and unpack manually.
    """
    video_name, avatar_name, edits_json = args
    if not video_name:
        raise ValueError("video_name is required")
    out_dir = OUTPUT_ROOT / video_name
    plan_path = out_dir / "edit_plan.json"
    if not plan_path.exists():
        raise FileNotFoundError(f"{plan_path} が見つかりません")
    plan = read_plan(plan_path)
    edits = json.loads(edits_json or "[]")
    _apply_edits(plan, edits)

    transcript_path = _find_transcript(out_dir)
    if transcript_path is None:
        raise FileNotFoundError("transcript.json が見つかりません")
    segments = read_transcript(transcript_path)

    audio_path = _find_staged_audio(out_dir)
    if audio_path is None:
        raise FileNotFoundError(
            "音声ファイルが見つかりません。先に③動画生成タブで一度レンダリングしてください。"
        )
    duration = media_duration_seconds(audio_path)

    avatar_spec = None
    avatar_events_view = []
    if avatar_name:
        avatar_spec = load_avatar(AVATAR_ROOT / avatar_name)
        avatar_events_view = assign_expressions(
            segments=segments, emphasis=plan.emphasis, sections=plan.sections,
            duration=duration, avatar=avatar_spec, llm_hints=plan.avatar_hints,
        )

    preset = load_preset("business-explainer")
    work_dir = out_dir / "work"
    spec = build_render_spec(
        plan, segments, preset, duration, avatar_spec, avatar_events_view,
        audio_path, work_dir, section_broll={},
    )
    renderer = HyperFramesRenderer()
    composition_dir = renderer.build_composition(spec, work_dir / "renderer")

    edit_meta = json.loads((composition_dir / "edit_meta.json").read_text(encoding="utf-8"))
    elements = edit_meta["elements"] + _emphasis_elements(plan)

    return {
        "index_url": str(composition_dir / "index.html"),
        "cache_bust": int(time.time() * 1000),
        "bgm": bool(plan.bgm) if not isinstance(plan.bgm, str) else True,
        "bgm_volume": float(plan.bgm_volume),
        "duration_seconds": edit_meta["duration_seconds"],
        "width": edit_meta["width"],
        "height": edit_meta["height"],
        "elements": elements,
    }


async def list_versions(video_name: str) -> list[dict]:
    if not video_name:
        return []
    versions_dir = OUTPUT_ROOT / video_name / "versions"
    if not versions_dir.exists():
        return []
    out = []
    for p in sorted(versions_dir.glob("edit_plan.v*.json")):
        try:
            n = int(p.stem.rsplit("v", 1)[-1])
        except ValueError:
            continue
        out.append({"version": n})
    return sorted(out, key=lambda v: v["version"])


async def set_bgm(args: list) -> dict:
    """Toggle `plan.bgm` (the persistent ambient-pad track — see
    `_mix_bgm` in video_pipeline.py) on/off, writing straight to
    `edit_plan.json` immediately rather than going through the
    pending-edits/save flow the drag-based edits use. There's nothing
    to preview live for this — BGM only ever gets mixed in during an
    actual render — so a plain persisted toggle is simpler than routing
    it through `rebuild_preview`'s edit-list mechanism.

    Takes a single `args` list for the same reason `rebuild_preview`
    does — see its docstring for the Gradio multi-arg bundling quirk.
    """
    video_name, enabled = args
    if not video_name:
        raise ValueError("video_name is required")
    plan_path = OUTPUT_ROOT / video_name / "edit_plan.json"
    if not plan_path.exists():
        raise FileNotFoundError(f"{plan_path} が見つかりません")
    plan = read_plan(plan_path)
    plan.bgm = bool(enabled)
    write_plan(plan, plan_path)
    return {"bgm": plan.bgm}


async def set_bgm_volume(args: list) -> dict:
    """Persist `plan.bgm_volume` (the BGM's linear gain relative to the
    narration — see `_mix_bgm` in video_pipeline.py) immediately, same
    reasoning as `set_bgm`: nothing to preview live, so no need to
    route it through the pending-edits/save flow."""
    video_name, volume = args
    if not video_name:
        raise ValueError("video_name is required")
    plan_path = OUTPUT_ROOT / video_name / "edit_plan.json"
    if not plan_path.exists():
        raise FileNotFoundError(f"{plan_path} が見つかりません")
    plan = read_plan(plan_path)
    plan.bgm_volume = float(volume)
    write_plan(plan, plan_path)
    return {"bgm_volume": plan.bgm_volume}


def on_bgm_upload(file: str | None, video_name: str) -> str:
    """Wired to a real `gr.File(...).upload(...)` — regular Gradio
    component, not the server_functions JS bridge, since file uploads
    need Gradio's own multipart endpoint. `video_name` comes from
    `current_video_box`, which editor.js keeps in sync by firing
    `opened` whenever "開く" succeeds (see doOpen() in editor.js).

    Copies the upload into the project's own directory (so it survives
    independently of wherever Gradio's temp upload file happens to
    live) and points `plan.bgm` at it directly — `_mix_bgm` in
    video_pipeline.py treats any non-boolean `bgm` value as a literal
    file path.
    """
    if not video_name:
        return "❌ 先に「開く」で動画を選択してください"
    if not file:
        return "❌ ファイルが選択されていません"
    out_dir = OUTPUT_ROOT / video_name
    if not out_dir.exists():
        return f"❌ {video_name} が見つかりません"
    src = Path(file)
    dst = out_dir / f"custom_bgm{src.suffix}"
    shutil.copy2(src, dst)
    plan_path = out_dir / "edit_plan.json"
    plan = read_plan(plan_path)
    plan.bgm = str(dst)
    write_plan(plan, plan_path)
    return (
        f"✅ BGMをアップロードしました → {dst.name}"
        "(保存済み・次のプレビュー再構築/動画生成から反映。"
        "上の「BGMを使用する」チェックが古い場合は「開く」を押し直してください)"
    )


def on_opened(evt: gr.EventData) -> str:
    """Wired via `edit_stage.opened(on_opened, outputs=[current_video_box])`
    — mirrors the currently-open project name into a plain gr.Textbox
    so the BGM-upload `gr.File` handler (a separate, real Gradio
    component — see `on_bgm_upload`) knows which project to target."""
    return evt.video


def _save_edits(video: str, edits_json: str) -> tuple[EditPlan, int]:
    """Apply a pending-edits list to `video`'s plan and persist it as a
    new version (non-destructive — old versions are never touched).
    Shared by `on_save` and `on_start_render`: generating a video
    should always include whatever's currently on-screen, not require
    a separate manual "バージョン保存" first — see `on_start_render`."""
    out_dir = OUTPUT_ROOT / video
    plan_path = out_dir / "edit_plan.json"
    plan = read_plan(plan_path)
    edits = json.loads(edits_json or "[]")
    _apply_edits(plan, edits)

    versions_dir = out_dir / "versions"
    versions_dir.mkdir(exist_ok=True)
    n = _next_version_number(versions_dir)
    write_plan(plan, versions_dir / f"edit_plan.v{n}.json")
    write_plan(plan, plan_path)  # update the "head" pointer
    return plan, n


def on_save(evt: gr.EventData):
    """Wired via `edit_stage.save(on_save, outputs=[edit_status])` — a
    single text output. The editor's version dropdown is owned by JS,
    not a separate Gradio component (see editor.js `refreshVersions`),
    so there's nothing else to update here; JS re-polls
    `server.list_versions` a moment after triggering `save`."""
    try:
        _plan, n = _save_edits(evt.video, evt.edits)
        return f"✅ v{n} として保存しました"
    except Exception as e:
        return f"❌ 保存失敗: {e}"


def on_revert(evt: gr.EventData):
    video = evt.video
    try:
        version = int(evt.version)
        out_dir = OUTPUT_ROOT / video
        versions_dir = out_dir / "versions"
        src = versions_dir / f"edit_plan.v{version}.json"
        if not src.exists():
            return f"❌ v{version} が見つかりません"
        plan = read_plan(src)
        # Non-destructive: copy the OLD version forward as a NEW version
        # rather than truncating history.
        n = _next_version_number(versions_dir)
        write_plan(plan, versions_dir / f"edit_plan.v{n}.json")
        write_plan(plan, out_dir / "edit_plan.json")
        return f"✅ v{version} の内容を v{n} として復元しました"
    except Exception as e:
        return f"❌ 復元失敗: {e}"


def on_start_render(evt: gr.EventData):
    """Generator so the status text updates immediately on click and
    keeps ticking while the render runs — previously this was a single
    blocking call that left the UI showing nothing at all until the
    whole (multi-minute) render finished, with no way to tell it was
    even running. `run_video_pipeline` has no internal progress hook of
    its own, so we run it on a background thread and yield an elapsed-
    time heartbeat every few seconds while it's alive, rather than
    silently blocking the single Gradio event handler thread."""
    video = evt.video
    avatar = evt.avatar
    out_dir = OUTPUT_ROOT / video

    # "このプランで動画生成" should generate exactly what's on screen —
    # dragging a position/timing edit only updates the live preview and
    # `state.pendingEdits` in editor.js; it never touches edit_plan.json
    # until a separate "バージョン保存" click. Without this, clicking
    # 生成 right after a drag (the natural next step) silently renders
    # the OLD on-disk plan, and the drag "doesn't show up in the video"
    # even though it looked right in the preview. Save first — as a new
    # version, same as clicking バージョン保存 — so the two are never
    # out of sync.
    edits = json.loads(evt.edits or "[]")
    if edits:
        try:
            _save_edits(video, evt.edits)
        except Exception as e:
            yield f"❌ 保存失敗(生成を中止しました): {e}"
            return

    audio_path = _find_staged_audio(out_dir)
    if audio_path is None:
        yield "❌ 音声ファイルが見つかりません。先に③動画生成タブで一度レンダリングしてください。"
        return
    transcript_path = _find_transcript(out_dir)
    if transcript_path is None:
        yield "❌ transcript.json が見つかりません"
        return

    yield "🔄 動画生成を開始しました…(数分かかることがあります)"

    # Timestamped filename — the ⑤タブは同じプロジェクトを何度も
    # 再生成できるので、固定名 "output.mp4" だと毎回無言で上書きされ、
    # 前の生成がどれだったか分からなくなる。③タブの初回生成は
    # 引き続き固定名のまま(既存の参照箇所を壊さないため)。
    out_filename = f"output_{datetime.now().strftime('%Y%m%d_%H%M%S')}.mp4"
    out_path = out_dir / out_filename
    result: dict[str, object] = {}

    def _run() -> None:
        try:
            run_video_pipeline(
                input_path=audio_path,
                output_dir=out_dir,
                avatar_dir=(AVATAR_ROOT / avatar) if avatar else None,
                fetch_broll=False,
                quiet_keyless=True,
                precomputed_plan=out_dir / "edit_plan.json",
                precomputed_transcript=transcript_path,
                output_filename=out_filename,
            )
            result["ok"] = True
        except Exception as e:  # noqa: BLE001 — surfaced to the UI below
            result["ok"] = False
            result["error"] = e

    thread = threading.Thread(target=_run, daemon=True)
    started = time.time()
    thread.start()
    while thread.is_alive():
        thread.join(timeout=3.0)
        if thread.is_alive():
            elapsed = int(time.time() - started)
            yield f"🎬 レンダリング中…({elapsed}秒経過)"

    if result.get("ok"):
        # Gradio serves any file under `allowed_paths` (OUTPUT_ROOT is
        # one — see app.py's `ui.launch(...)`) at `/gradio_api/file=
        # <abs path>`; a plain filesystem path in the status text isn't
        # clickable, so link to that route instead.
        link = f"/gradio_api/file={out_path}"
        yield f"✅ 動画生成完了 → [{out_filename}]({link})"
    else:
        yield f"❌ 動画生成失敗: {result.get('error')}"
