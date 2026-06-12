"""Audio-only mode: wrap an audio file in a synthetic black-background video.

For "faceless" YouTube videos where the user only has narration (TTS, voice
recording) and wants the kit to produce a captioned video with no on-camera
talent.

We synthesize a black-background MP4 of the same duration as the audio, then
the rest of the pipeline (caption burn, SE, BGM ducking, loudnorm) treats it
like any other input.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .probe import media_duration_seconds


def make_black_bg_video(
    audio_path: Path,
    out_path: Path,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
) -> Path:
    """Combine the audio with a generated black-background video track."""
    duration = media_duration_seconds(audio_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s={width}x{height}:r={fps}:d={duration:.3f}",
        "-i",
        str(audio_path),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)
    return out_path


AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}


def is_audio_only(path: Path) -> bool:
    return path.suffix.lower() in AUDIO_EXTS
