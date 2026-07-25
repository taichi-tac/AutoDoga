"""Editorial via Claude Code CLI (headless mode).

Uses the user's Claude subscription — no per-call API cost.
Requires `claude` CLI installed and `claude login` completed. The
video-create skill (SKILL.md) must be reachable from the working
directory (usually `~/.claude/skills/video-create/` symlinked by
`install.sh`).

Step 2 (typo correction) and Step 3 (edit_plan.json generation) run as
TWO separate `claude -p` calls, each pinned to its own model. They used
to be one call — splitting them let Step 2 (mechanical, checklist-driven)
run on a fast/cheap model while Step 3 (word-timing sync, schema
judgment, avoiding element overlap) stays on a more capable one. Timed
on a real run: Step 2 alone dropped from ~6 min (inherited default) to
~14s on a fast model, while Step 3's quality risk is exactly what this
split avoids paying — a fast model was observed misusing the `number`
slide type for non-numeric text, causing an off-screen overflow. See
`generate_edit_plan_via_claude`'s docstring for the measured trade-off.
"""

from __future__ import annotations

import json
import os as _os
import subprocess
import time as _time
from pathlib import Path


def _summarize_event(ev: dict) -> str | None:
    """Turn one stream-json event into a short human line.

    The stream includes assistant text, tool_use, tool_result, and
    system messages. We only surface progress-worthy items so the UI
    log stays readable.
    """
    t = ev.get("type")
    if t == "assistant":
        # Text chunks — join and trim.
        content = ev.get("message", {}).get("content", [])
        for block in content:
            if block.get("type") == "text":
                text = block.get("text", "").strip()
                if text:
                    return text.splitlines()[0][:200]
            elif block.get("type") == "tool_use":
                name = block.get("name", "?")
                inp = block.get("input", {})
                # Common Skill tools
                if name == "Read":
                    return f"Read {inp.get('file_path', '?')}"
                if name == "Write":
                    return f"Write {inp.get('file_path', '?')}"
                if name == "Edit":
                    return f"Edit {inp.get('file_path', '?')}"
                if name == "Bash":
                    return f"Bash: {inp.get('command', '?')[:120]}"
                return f"tool: {name}"
    if t == "user":
        # tool_result — usually just "..."
        return None
    if t == "system":
        subtype = ev.get("subtype", "")
        if subtype in ("init", ""):
            return None
        return f"system: {subtype}"
    if t == "result":
        return f"完了 (合計 {ev.get('duration_ms', 0)/1000:.1f}s)"
    return None


def check_claude_cli_available() -> tuple[bool, str]:
    """Verify `claude` CLI is installed and logged in.

    Returns (ok, message). `message` is human-readable and safe to
    surface directly in the UI status area.
    """
    try:
        r = subprocess.run(
            ["claude", "--version"],
            capture_output=True, text=True, timeout=10,
        )
    except FileNotFoundError:
        return False, (
            "❌ `claude` CLI が見つかりません。"
            "https://docs.claude.com/en/docs/claude-code からインストールしてください。"
        )
    except subprocess.TimeoutExpired:
        return False, "❌ `claude --version` がタイムアウトしました"

    if r.returncode != 0:
        return False, f"❌ `claude` の起動に失敗: {r.stderr[-200:]}"

    return True, f"✅ {r.stdout.strip()}"


def _run_claude_headless(
    prompt: str,
    *,
    model: str | None,
    timeout: int,
    on_log: callable,
    clock_start: float,
) -> None:
    """Run one `claude -p` headless call, streaming stream-json events
    through `on_log`. Raises RuntimeError on non-zero exit or timeout.

    `clock_start` is a shared `time.time()` reference so elapsed-time
    log prefixes keep counting up across multiple calls (Step 2 then
    Step 3) instead of each one resetting to `[   0s]`.
    """
    cmd = [
        "claude", "-p", prompt,
        "--allowed-tools", "Read,Write,Edit,Bash",
        "--output-format", "stream-json",
        "--verbose",
    ]
    if model:
        cmd += ["--model", model]

    # `ANTHROPIC_API_KEY` set in the parent env can interfere with the
    # CLI's subscription login. Drop it for the subprocess so the CLI
    # uses the logged-in session.
    env = _os.environ.copy()
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(k, None)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, env=env,
    )
    assert proc.stdout is not None
    try:
        for raw in proc.stdout:
            raw = raw.rstrip()
            if not raw:
                continue
            # stream-json emits one JSON object per line — surface a
            # human summary rather than raw JSON so the log stays
            # readable in the UI.
            try:
                ev = json.loads(raw)
                summary = _summarize_event(ev)
                if summary and on_log:
                    elapsed = int(_time.time() - clock_start)
                    on_log(f"[{elapsed:>4}s] {summary}")
            except json.JSONDecodeError:
                if on_log:
                    on_log(raw[:200])
            if _time.time() - clock_start > timeout:
                proc.kill()
                raise RuntimeError(
                    f"claude CLI がタイムアウトしました ({timeout}s)"
                )
        proc.wait()
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError(f"claude CLI がタイムアウトしました ({timeout}s)")

    if proc.returncode != 0:
        raise RuntimeError(f"claude CLI が exit {proc.returncode} で終了しました")


def generate_edit_plan_via_claude(
    audio_path: Path,
    transcript_path: Path,
    out_dir: Path,
    *,
    timeout: int = 1800,  # 30 min per step — generous safety ceiling
    on_log: callable = None,
    step2_model: str | None = "haiku",
    step3_model: str | None = "sonnet",
) -> Path:
    """Ask Claude Code to build `edit_plan.json` for the given audio.

    Runs as two separate `claude -p` calls:
      - Step 2 (誤字訂正): reads transcript.json, writes
        transcript.corrected.json. Mechanical checklist work — a fast
        model handles it reliably. Measured: ~14s vs ~6min on the
        previously-inherited default model, for a 39s test clip.
      - Step 3 (edit_plan.json 生成): reads transcript.corrected.json,
        writes edit_plan.json against SKILL.md's schema/rules
        (word-level timing sync, avoiding element overlap, choosing
        slide types/content). This step requires judgment, not just
        pattern-matching — a fast model was observed misusing the
        `number` slide type for a non-numeric phrase, causing text to
        render off-screen. Defaults to a stronger model.

    `on_log(str)` fires with each stdout/stderr line so a UI can stream
    progress across BOTH steps (the elapsed-time prefix keeps counting
    up rather than resetting between them). Returns the path to the
    produced plan file.

    Pass `step2_model=None` / `step3_model=None` to inherit the CLI's
    own default (whatever the interactive session has configured)
    instead of pinning a specific model for that step.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    corrected_path = out_dir / "transcript.corrected.json"
    plan_path = out_dir / "edit_plan.json"

    # `claude -p` headless mode does NOT auto-activate the /video-create
    # skill — the SKILL.md content isn't loaded unless we pass it in
    # the prompt. Without it Claude falls back to whatever defaults it
    # invents, which produces the "elements overlap / order chaos"
    # class of plans the user complained about. So embed the full
    # SKILL.md as system context inline, in BOTH calls — each `claude
    # -p` invocation is a fresh, stateless session with no memory of
    # the other.
    skill_md_path = Path(__file__).resolve().parent.parent / "SKILL.md"
    try:
        skill_md = skill_md_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        skill_md = ""

    skill_block = f"""\
以下に Skill 本体 (SKILL.md) の全文を貼ります。これを **忠実に** 守ってください。

=== SKILL.md ここから ===
{skill_md}
=== SKILL.md ここまで ===
"""

    clock_start = _time.time()

    # ── Step 2: 誤字訂正 ──────────────────────────────────────────
    step2_prompt = f"""\
あなたは Claude Code の video-create Skill を実行するエージェントです。
Skill の Step 2 (誤字訂正) だけを実行してください。

{skill_block}

# 実行タスク

- 生 transcript: {transcript_path.resolve()}
- 出力先ディレクトリ: {out_dir.resolve()}

**Step 2** (誤字訂正) のみ実行:
transcript.json を Read で読み、SKILL.md の Step 2 の判断基準
(カタカナ専門用語の誤り、訓読み漢字の同音誤り、意味不明な熟語、
文法的におかしい活用 等) に該当するもののみ訂正し、
`{corrected_path.resolve()}` として Write してください。
訂正がない場合はそのままコピーで構いません。
訂正した箇所を stdout に短く箇条書きで報告 (3〜5 例程度)。

Step 3 以降は実行しないでください。Step 2 の完了までで終わりです。
"""
    _run_claude_headless(
        step2_prompt, model=step2_model, timeout=timeout,
        on_log=on_log, clock_start=clock_start,
    )
    if not corrected_path.exists():
        raise RuntimeError(
            f"claude CLI (Step 2) は完了しましたが {corrected_path} が"
            "作成されませんでした。"
        )

    # ── Step 3: edit_plan.json 生成 ──────────────────────────────
    step3_prompt = f"""\
あなたは Claude Code の video-create Skill を実行するエージェントです。
Skill の Step 3 (edit_plan.json 生成) だけを実行してください。
ルールを勝手に緩めない、要素を勝手に足さない、時間差 1.5s ルール・
中央配置・word-level timestamp 等の「絶対ルール」は必ず守ってください。

{skill_block}

# 実行タスク

- 訂正済み transcript: {corrected_path.resolve()}
- 出力先ディレクトリ: {out_dir.resolve()}

**Step 3** (edit_plan.json 生成) のみ実行:
transcript.corrected.json を Read し、SKILL.md の Step 3 の schema
(sections / emphasis / scene_track / video_title / overlays / negations /
affirmations / insights / surprises / bgm) に厳密に従って
`{plan_path.resolve()}` を Write してください。

**特に守ってほしい「絶対ルール」**:
1. 時刻は必ず transcript の word.start から取る (segment.start は使わない)
2. 重なる要素 (pill と sting) は 1.5s 以上の時間差
3. 空白ができる場面では要素を中央 (x=30-35%) に
4. sting には必ず label を付ける
5. 「A ではなく B」構造では、A 発話中は layout A、B 発話開始で B を初表示
6. title.main は \\n で 2 行、各行 ≤6 CJK 字
7. bullet は heading + 3-5 items
8. `number` スライドの `data.number` は実際の**数値・統計**専用
   (例: "3倍", "80%", "1億円")。数値でない文言・フレーズは
   絶対に入れない — 巨大フォントで画面外にはみ出します。
   数値でない見出しは `title` か `bullet` を使うこと。
9. negation/affirmation sting (❌/⭕) の `label` が指す語句は、
   その sting が発火する瞬間に**画面上のスライドに同じ文字列が
   実際に表示されている**こと。例えば label が "答え" なら、
   その瞬間の slide (title/bullet/diagram 等) にも "答え" という
   文字が見えていなければならない。何も書かれていない場所に
   ❌ だけ重ねても、視聴者には何を否定しているか伝わらない。
   「A ではなく B」構造では: ① A を slide に表示 → ② A 発話完了
   と同時に ❌ を A の上に重ねる → ③ B 発話開始で slide を B に
   切り替える、の順序を厳守すること。❌ が B (肯定される側) の
   上に乗ってしまうのは意味が逆転するので絶対NG。
10. 画面の変化は動画全体を通して**2〜4秒間隔**を目安に絶やさない
    こと(SKILL.mdの「オープニングは2-3秒間隔」ルールは冒頭だけの
    話ではなく全編に適用する)。overlay の reveal_ats、scene_track
    の切り替え、sting を使って、同じ静止画面が5秒以上続く区間を
    作らない。動きが少ないと視聴者離脱の原因になる。

Step 4 (動画レンダリング) は不要です。plan の作成までで完了してください。
"""
    _run_claude_headless(
        step3_prompt, model=step3_model, timeout=timeout,
        on_log=on_log, clock_start=clock_start,
    )

    if not plan_path.exists():
        raise RuntimeError(
            f"claude CLI (Step 3) は完了しましたが {plan_path} が作成されませんでした。"
            "Skill の指示に従って plan.json を出力するようプロンプトを見直してください。"
        )

    # Sanity-check the JSON is well-formed
    try:
        json.loads(plan_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"claude CLI が壊れた JSON を出力しました: {e}")

    return plan_path
