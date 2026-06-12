"""video-style-kit CLI entrypoint.

Subcommands:
  run      — full pipeline: transcribe → cut → editorial → caption → compose → shorts
  shorts   — only extract short candidates from an input
  presets  — list available presets
  render   — re-render from an existing edit_plan.json (human-edited)
  doctor   — check ffmpeg / auto-editor / faster-whisper availability
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from .config import Preset, list_presets, load_preset
from . import __version__

app = typer.Typer(
    name="video-style-kit",
    help="Transparent, reproducible Japanese video editing.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _log(msg: str, *, style: str = "cyan") -> None:
    console.print(f"[{style}][video-style-kit][/] {msg}")


def _ensure_input(path: Path) -> None:
    if not path.exists():
        console.print(f"[red]error[/]: input not found: {path}")
        raise typer.Exit(code=2)


@app.command()
def presets() -> None:
    """List available presets."""
    table = Table(title="Available presets")
    table.add_column("Name")
    table.add_column("Source")
    for name, src in list_presets():
        table.add_row(name, src)
    console.print(table)


@app.command()
def doctor() -> None:
    """Check that runtime dependencies are available."""
    import shutil

    checks = [
        ("ffmpeg", shutil.which("ffmpeg") is not None),
        ("ffprobe", shutil.which("ffprobe") is not None),
        ("auto-editor", shutil.which("auto-editor") is not None),
    ]
    try:
        import faster_whisper  # noqa: F401

        checks.append(("faster-whisper (python)", True))
    except ImportError:
        checks.append(("faster-whisper (python)", False))
    try:
        import anthropic  # noqa: F401

        checks.append(("anthropic (python)", True))
    except ImportError:
        checks.append(("anthropic (python)", False))
    checks.append(
        ("ANTHROPIC_API_KEY", bool(os.environ.get("ANTHROPIC_API_KEY")))
    )

    table = Table(title=f"video-style-kit v{__version__} doctor")
    table.add_column("Component")
    table.add_column("Status")
    ok = True
    for name, status in checks:
        if status:
            table.add_row(name, "[green]OK[/]")
        else:
            optional = name == "ANTHROPIC_API_KEY"
            label = "[yellow]missing (optional)[/]" if optional else "[red]missing[/]"
            table.add_row(name, label)
            if not optional:
                ok = False
    console.print(table)
    if not ok:
        raise typer.Exit(code=1)


@app.command()
def run(
    input_path: Path = typer.Argument(..., help="Input video file (mp4/mov)"),
    preset_name: str = typer.Option(
        "business-explainer", "--preset", "-p", help="Preset name"
    ),
    output_dir: Path = typer.Option(
        Path("./out"), "--output", "-o", help="Output directory"
    ),
    skip_shorts: bool = typer.Option(False, "--skip-shorts", help="Skip shorts rendering"),
    keep_intermediate: bool = typer.Option(
        True, "--keep-intermediate/--clean", help="Keep work/ files for debugging"
    ),
    audio_only: bool = typer.Option(
        False,
        "--audio-only",
        help="Force audio-only mode (synthesize black-bg video). "
        "Auto-detected for .mp3/.wav/.m4a inputs.",
    ),
    bg_resolution: str = typer.Option(
        "1920x1080",
        "--bg-resolution",
        help="Background resolution for audio-only mode (e.g. 1080x1920 for vertical)",
    ),
    quiet_keyless: bool = typer.Option(
        False,
        "--quiet-keyless",
        help="Suppress the ANTHROPIC_API_KEY setup notice when running without a key",
    ),
) -> None:
    """Run the full editing pipeline on one video or audio file."""
    _ensure_input(input_path)
    preset = load_preset(preset_name)
    _log(f"preset: {preset.display_name} ({preset.name})")
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 0) Audio-only: wrap in synthetic black-bg video
    from .audio_only import is_audio_only, make_black_bg_video

    if audio_only or is_audio_only(input_path):
        wrapped = work_dir / "audio_wrapped.mp4"
        if not wrapped.exists():
            try:
                w, h = (int(x) for x in bg_resolution.lower().split("x"))
            except ValueError:
                console.print(f"[red]invalid --bg-resolution: {bg_resolution}[/]")
                raise typer.Exit(code=2)
            _log(f"audio-only: wrapping in black {w}x{h} background…")
            make_black_bg_video(input_path, wrapped, width=w, height=h)
        input_path = wrapped

    # 1) Transcribe
    from .transcribe import transcribe, write_transcript

    transcript_path = work_dir / "transcript.json"
    if transcript_path.exists() and keep_intermediate:
        _log(f"reusing transcript: {transcript_path}", style="yellow")
        from .transcribe import read_transcript

        segments = read_transcript(transcript_path)
    else:
        _log("transcribing (this can take a few minutes)…")
        segments = transcribe(input_path)
        write_transcript(segments, transcript_path)

    # 2) Silence cut
    from .cut import run_silence_cut, write_keep_ranges

    _log("running silence cut…")
    keep_ranges = run_silence_cut(input_path, preset.cut, work_dir)
    write_keep_ranges(keep_ranges, work_dir / "keep_ranges.json")

    # 3) Editorial pass
    from .editorial import make_edit_plan, write_plan
    from .probe import media_duration_seconds, media_resolution

    duration = media_duration_seconds(input_path)
    _log(f"duration: {duration:.1f}s")
    _log("generating edit plan…")
    plan = make_edit_plan(segments, preset, duration, quiet_keyless=quiet_keyless)
    plan_path = output_dir / "edit_plan.json"
    write_plan(plan, plan_path)
    _log(f"edit_plan.json saved: {plan_path}", style="green")

    # 4) ASS subtitles
    from .caption import render_ass

    ass_path = work_dir / "captions.ass"
    width, height = media_resolution(input_path)
    render_ass(segments, plan, preset.caption, ass_path, resolution=(width, height))
    _log(f"captions: {ass_path}")

    # 5) Compose final video
    from .compose import render_main, render_shorts

    out_video = output_dir / "output.mp4"
    _log("rendering main video (ffmpeg)…")
    render_main(input_path, keep_ranges, ass_path, plan, preset, out_video)
    _log(f"main video: {out_video}", style="green")

    # 6) Shorts
    if not skip_shorts and plan.shorts:
        _log(f"rendering {len(plan.shorts)} short candidates…")
        shorts_dir = output_dir / "shorts"
        rendered = render_shorts(input_path, plan, preset, shorts_dir)
        for p, meta in zip(rendered, plan.shorts):
            console.print(
                f"  • {p.name} — score={meta.get('score')}  "
                f"hook={meta.get('hook_text','')[:30]!r}"
            )

    console.print()
    console.print("[bold green]done.[/]")


@app.command()
def shorts(
    input_path: Path = typer.Argument(..., help="Input video file"),
    preset_name: str = typer.Option(
        "business-explainer", "--preset", "-p", help="Preset name"
    ),
    output_dir: Path = typer.Option(
        Path("./out"), "--output", "-o", help="Output directory"
    ),
    count: int = typer.Option(3, "--count", "-n", help="Number of short candidates"),
) -> None:
    """Generate short-form candidate clips from a long video."""
    _ensure_input(input_path)
    preset = load_preset(preset_name)
    preset = preset.model_copy(update={"shorts": preset.shorts.model_copy(update={"count": count})})
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    from .transcribe import transcribe, write_transcript
    from .editorial import make_edit_plan, write_plan
    from .compose import render_shorts
    from .probe import media_duration_seconds

    _log("transcribing…")
    segments = transcribe(input_path)
    write_transcript(segments, work_dir / "transcript.json")
    duration = media_duration_seconds(input_path)
    plan = make_edit_plan(segments, preset, duration)
    write_plan(plan, output_dir / "edit_plan.json")
    rendered = render_shorts(input_path, plan, preset, output_dir / "shorts")
    for p, meta in zip(rendered, plan.shorts):
        console.print(
            f"  • {p.name} — score={meta.get('score')}  "
            f"hook={meta.get('hook_text','')[:30]!r}"
        )


@app.command()
def render(
    input_path: Path = typer.Argument(..., help="Source video"),
    plan_path: Path = typer.Option(..., "--plan", help="edit_plan.json"),
    preset_name: str = typer.Option(
        "business-explainer", "--preset", "-p"
    ),
    output: Path = typer.Option(Path("./out/output.mp4"), "--output", "-o"),
) -> None:
    """Re-render from a (possibly human-edited) edit_plan.json."""
    _ensure_input(input_path)
    _ensure_input(plan_path)
    preset = load_preset(preset_name)

    from .editorial import read_plan
    from .transcribe import read_transcript
    from .caption import render_ass
    from .compose import render_main
    from .cut import run_silence_cut
    from .probe import media_resolution

    work_dir = output.parent / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    plan = read_plan(plan_path)
    transcript_path = work_dir / "transcript.json"
    if not transcript_path.exists():
        console.print(
            "[red]error[/]: transcript.json missing in work/ — "
            "re-run `run` first or place transcript.json beside the plan."
        )
        raise typer.Exit(code=2)
    segments = read_transcript(transcript_path)
    keep_ranges = run_silence_cut(input_path, preset.cut, work_dir)
    ass_path = work_dir / "captions.ass"
    width, height = media_resolution(input_path)
    render_ass(segments, plan, preset.caption, ass_path, resolution=(width, height))
    render_main(input_path, keep_ranges, ass_path, plan, preset, output)
    _log(f"rendered: {output}", style="green")


@app.command()
def setup() -> None:
    """Interactive setup for ANTHROPIC_API_KEY (optional).

    Without an API key the pipeline still works (rule-based heuristic).
    With a key, Claude (Opus 4.7) takes over the editorial pass for
    higher-quality emphasis selection, section splitting, and shorts picks.
    """
    if os.environ.get("ANTHROPIC_API_KEY"):
        console.print(
            "[green]ANTHROPIC_API_KEY is already set.[/]  "
            "Run [bold]video-style-kit doctor[/] to confirm."
        )
        raise typer.Exit(0)

    console.print(
        "\n[bold cyan]video-style-kit setup — ANTHROPIC_API_KEY[/]\n"
    )
    console.print(
        "Without a key, the pipeline uses a rule-based heuristic for editorial decisions.\n"
        "Setting a key enables Claude (Opus 4.7) for higher-quality emphasis, section\n"
        "splitting, and shorts picks. Cost is typically <\\$0.05 per 10-minute video.\n"
    )
    console.print("[bold]1.[/] Get a key:  https://console.anthropic.com/settings/keys")
    console.print(
        "[bold]2.[/] Paste it below (input is hidden). "
        "Press Enter without input to skip."
    )

    import getpass

    try:
        key = getpass.getpass("   ANTHROPIC_API_KEY: ").strip()
    except (KeyboardInterrupt, EOFError):
        console.print("\n[yellow]cancelled[/]")
        raise typer.Exit(1)

    if not key:
        console.print("[yellow]skipped[/]")
        raise typer.Exit(0)
    if not key.startswith("sk-ant-"):
        console.print(
            "[red]warning[/]: keys usually start with 'sk-ant-'. Saving anyway."
        )

    shell_file = _detect_shell_rc()
    line = f'export ANTHROPIC_API_KEY="{key}"'
    marker = "# video-style-kit: ANTHROPIC_API_KEY"

    existing = shell_file.read_text() if shell_file.exists() else ""
    if marker in existing:
        console.print(
            f"[yellow]{shell_file}[/] already has a video-style-kit key entry. "
            "Edit it manually."
        )
        raise typer.Exit(1)

    with shell_file.open("a") as f:
        f.write(f"\n{marker}\n{line}\n")
    try:
        shell_file.chmod(0o600)
    except OSError:
        pass
    console.print(f"[green]wrote[/] {shell_file}")
    console.print(
        f"\n[bold]3.[/] Reload your shell or open a new terminal:\n"
        f"      [cyan]source {shell_file}[/]\n"
        f"[bold]4.[/] Verify:  [cyan]video-style-kit doctor[/]"
    )


def _detect_shell_rc() -> Path:
    home = Path.home()
    shell = os.environ.get("SHELL", "")
    if "zsh" in shell:
        return home / ".zshrc"
    if "bash" in shell:
        return home / ".bashrc"
    return home / ".profile"


@app.command()
def version() -> None:
    """Print version."""
    console.print(f"video-style-kit {__version__}")


if __name__ == "__main__":  # pragma: no cover
    app()
