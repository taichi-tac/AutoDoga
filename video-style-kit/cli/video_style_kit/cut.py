"""Silence / filler cut using auto-editor.

We invoke auto-editor as a subprocess and ingest its JSON timeline ('v1' format).
The timeline is converted to a simple list of [start, end] keep-ranges in seconds
that the rest of the pipeline uses.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import CutSettings


@dataclass
class KeepRange:
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


def _auto_editor_available() -> bool:
    try:
        subprocess.run(
            ["auto-editor", "--version"],
            check=True,
            capture_output=True,
            timeout=10,
        )
        return True
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def run_silence_cut(
    input_path: Path,
    settings: CutSettings,
    work_dir: Path,
) -> list[KeepRange]:
    """Run auto-editor in 'export v1 json timeline' mode and return keep ranges."""
    if not _auto_editor_available():
        raise RuntimeError(
            "auto-editor is not installed. Run: pip install auto-editor"
        )
    work_dir.mkdir(parents=True, exist_ok=True)
    timeline_path = work_dir / "timeline.v1.json"

    cmd = [
        "auto-editor",
        str(input_path),
        "--edit",
        f"audio:threshold={_db_to_ratio(settings.silence_db)}",
        "--margin",
        f"{settings.trim_padding_ms}ms,{settings.trim_padding_ms}ms",
        "--min-clip-length",
        f"{settings.min_clip_ms}ms",
        "--min-cut-length",
        f"{settings.min_silence_ms}ms",
        "--export",
        f"v1:{timeline_path}",
        "--no-open",
    ]
    subprocess.run(cmd, check=True)

    return _parse_v1_timeline(timeline_path)


def _db_to_ratio(db: float) -> float:
    """auto-editor's audio threshold is 0..1, not dB. Convert."""
    return max(0.0, min(1.0, 10 ** (db / 20)))


def _parse_v1_timeline(path: Path) -> list[KeepRange]:
    data = json.loads(path.read_text(encoding="utf-8"))
    timeline = data.get("timeline") or data
    fps = float(timeline.get("timebase", 30))
    chunks = timeline.get("chunks") or timeline.get("v") or []
    keep: list[KeepRange] = []
    for c in chunks:
        # v1 format: [start_frame, end_frame, speed]
        if isinstance(c, list) and len(c) >= 3 and c[2] in (1, 1.0):
            keep.append(KeepRange(start=c[0] / fps, end=c[1] / fps))
    return keep


def write_keep_ranges(ranges: list[KeepRange], out_path: Path) -> None:
    out_path.write_text(
        json.dumps(
            [{"start": r.start, "end": r.end} for r in ranges],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
