"""ffmpeg compose stage: cut → caption burn → SE → BGM ducking → loudnorm.

We build a single ffmpeg command per video output. Two passes:
  pass 1 — analyze loudness for accurate loudnorm
  pass 2 — apply measured loudnorm + render

For MVP simplicity, we use the simpler single-pass loudnorm with sensible defaults.
"""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

from .config import ASSETS_DIR, Preset
from .cut import KeepRange
from .editorial import EditPlan


def _ffmpeg_available() -> bool:
    try:
        subprocess.run(
            ["ffmpeg", "-version"],
            check=True,
            capture_output=True,
            timeout=10,
        )
        return True
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return False


def _build_select_expr(ranges: list[KeepRange]) -> str:
    if not ranges:
        return "1"
    parts = [f"between(t,{r.start:.3f},{r.end:.3f})" for r in ranges]
    return "+".join(parts)


def _resolve_se_path(se_id: str) -> Path | None:
    candidate = ASSETS_DIR / "se" / f"{se_id}.wav"
    if candidate.exists():
        return candidate
    candidate_mp3 = ASSETS_DIR / "se" / f"{se_id}.mp3"
    if candidate_mp3.exists():
        return candidate_mp3
    return None


def _resolve_bgm_path(bgm_track: str | None) -> Path | None:
    if not bgm_track:
        return None
    p = ASSETS_DIR / "bgm" / bgm_track
    if p.exists():
        return p
    return None


def render_main(
    input_path: Path,
    keep_ranges: list[KeepRange],
    ass_subtitle_path: Path,
    plan: EditPlan,
    preset: Preset,
    out_path: Path,
) -> None:
    """Render the full edited video.

    Filter graph layout:
      [0:v] select=KEEP, subtitles=ASS, optional zoom_punch → [vout]
      [0:a] select=KEEP → speech
      speech + SE mixed
      BGM sidechain-compressed against speech
      final mix → loudnorm
    """
    if not _ffmpeg_available():
        raise RuntimeError("ffmpeg is not installed. Try: brew install ffmpeg")

    select_v = _build_select_expr(keep_ranges)
    select_a = select_v

    inputs: list[str] = ["-i", str(input_path)]
    se_paths: list[tuple[float, Path]] = []
    for cue in plan.se_cues:
        path = _resolve_se_path(cue.get("se_id", ""))
        if path is None:
            continue
        se_paths.append((float(cue["t"]), path))

    bgm_path = _resolve_bgm_path(preset.audio.bgm_track)
    bgm_input_index: int | None = None
    se_input_start = 1

    for _, p in se_paths:
        inputs += ["-i", str(p)]
    if bgm_path is not None:
        bgm_input_index = 1 + len(se_paths)
        inputs += ["-stream_loop", "-1", "-i", str(bgm_path)]

    ass_escaped = str(ass_subtitle_path).replace(":", "\\:").replace("'", "\\'")
    vfilter = (
        f"[0:v]select='{select_v}',setpts=N/FRAME_RATE/TB,"
        f"subtitles='{ass_escaped}'[vout]"
    )

    speech = f"[0:a]aselect='{select_a}',asetpts=N/SR/TB[speech]"

    afilters = [speech]
    se_mixed_label = "speech"
    if se_paths:
        se_labels = []
        for idx, (t, _p) in enumerate(se_paths):
            in_label = f"{se_input_start + idx}:a"
            out_label = f"se{idx}"
            delay_ms = max(0, int(t * 1000))
            afilters.append(
                f"[{in_label}]adelay={delay_ms}|{delay_ms},volume=0.7[{out_label}]"
            )
            se_labels.append(f"[{out_label}]")
        merge = "".join(se_labels) + f"[speech]amix=inputs={len(se_paths) + 1}:normalize=0[mixed]"
        afilters.append(merge)
        se_mixed_label = "mixed"

    final_label = se_mixed_label
    if bgm_input_index is not None:
        sc = preset.audio.sidechain_compress
        bgm_gain = preset.audio.bgm_gain_db
        afilters.append(
            f"[{bgm_input_index}:a]volume={bgm_gain}dB[bgm_raw]"
        )
        # The speech/mixed label feeds BOTH the sidechain key and the final
        # mix, so it must be duplicated with asplit — an ffmpeg label can only
        # be consumed as an input once.
        afilters.append(
            f"[{se_mixed_label}]asplit=2[duck_key][duck_main]"
        )
        afilters.append(
            f"[bgm_raw][duck_key]sidechaincompress="
            f"threshold={10 ** (sc.threshold_db / 20):.4f}:ratio={sc.ratio}:"
            f"attack={sc.attack_ms}:release={sc.release_ms}[bgm_ducked]"
        )
        afilters.append(
            f"[bgm_ducked][duck_main]amix=inputs=2:normalize=0[premix]"
        )
        final_label = "premix"

    afilters.append(
        f"[{final_label}]loudnorm=I={preset.audio.loudnorm_target_lufs}:"
        f"TP={preset.audio.loudnorm_target_tp_db}:LRA=11[aout]"
    )

    filter_complex = vfilter + ";" + ";".join(afilters)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd: list[str] = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-stats",
        *inputs,
        "-filter_complex",
        filter_complex,
        "-map",
        "[vout]",
        "-map",
        "[aout]",
        "-shortest",
        "-c:v",
        preset.render.video_codec,
        "-crf",
        str(preset.render.video_crf),
        "-preset",
        preset.render.preset,
        "-pix_fmt",
        preset.render.pix_fmt,
        "-r",
        str(preset.render.fps_lock),
        "-c:a",
        preset.render.audio_codec,
        "-b:a",
        preset.render.audio_bitrate,
        str(out_path),
    ]
    print("[compose] " + " ".join(shlex.quote(c) for c in cmd))
    subprocess.run(cmd, check=True)


def render_shorts(
    input_path: Path,
    plan: EditPlan,
    preset: Preset,
    out_dir: Path,
) -> list[Path]:
    """Render each short candidate as a separate vertical-safe 60s clip.

    MVP: we DO NOT auto-reframe to vertical. We export at source aspect ratio.
    Reframing/face-tracking arrives in a later milestone.
    """
    if not _ffmpeg_available():
        raise RuntimeError("ffmpeg is not installed.")
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i, short in enumerate(plan.shorts, start=1):
        out = out_dir / f"short_{i:02d}.mp4"
        start = float(short["start"])
        end = float(short["end"])
        duration = max(1.0, end - start)
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start:.3f}",
            "-i",
            str(input_path),
            "-t",
            f"{duration:.3f}",
            "-c:v",
            preset.render.video_codec,
            "-crf",
            str(preset.render.video_crf),
            "-preset",
            preset.render.preset,
            "-pix_fmt",
            preset.render.pix_fmt,
            "-c:a",
            preset.render.audio_codec,
            "-b:a",
            preset.render.audio_bitrate,
            str(out),
        ]
        subprocess.run(cmd, check=True)
        paths.append(out)
    return paths
