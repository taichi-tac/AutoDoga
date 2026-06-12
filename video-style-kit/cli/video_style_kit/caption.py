"""ASS subtitle generation with per-word color highlights via libass \\k tags.

We split the transcript into telop chunks (≤ max_chars_per_line × max_lines),
emit them as Dialogue events, and inline the emphasis JSON as karaoke-style
inline-overrides ({\\1c&H...&}) on the matched words.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .config import CaptionStyle
from .editorial import EditPlan
from .transcribe import Segment


def hex_to_ass_color(hex_color: str) -> str:
    """ASS uses &H00BBGGRR& (alpha=00, then BGR)."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return "&H00FFFFFF&"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}&".upper()


def _format_time(t: float) -> str:
    """ASS time format: H:MM:SS.cs (centiseconds)."""
    if t < 0:
        t = 0
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    cs = int(round((s - int(s)) * 100))
    if cs == 100:
        cs = 0
        s = int(s) + 1
    return f"{h}:{m:02d}:{int(s):02d}.{cs:02d}"


@dataclass
class _TelopChunk:
    start: float
    end: float
    runs: list[tuple[str, str | None]]  # (text, emphasis_color_name_or_None)


def _segment_to_chunks(
    segment: Segment,
    plan: EditPlan,
    style: CaptionStyle,
) -> list[_TelopChunk]:
    """Break a segment into ≤ max_chars × max_lines chunks, marking emphasis words."""
    text = segment.text
    if not text:
        return []
    max_len = style.max_chars_per_line * style.max_lines

    # Build (word, color) runs for the entire segment first.
    runs: list[tuple[str, str | None]] = []
    if segment.words:
        for w in segment.words:
            word = w.get("word") or ""
            if not word:
                continue
            color = _emphasis_color_for(w.get("start"), w.get("end"), plan)
            runs.append((word, color))
    else:
        runs.append((text, None))

    # Pack runs into chunks under the char cap.
    chunks: list[_TelopChunk] = []
    cur_runs: list[tuple[str, str | None]] = []
    cur_len = 0
    cur_start = segment.start
    for word, color in runs:
        if cur_len + len(word) > max_len and cur_runs:
            # Estimate end time proportionally
            ratio = sum(len(t) for t, _ in cur_runs) / max(len(text), 1)
            end_t = segment.start + (segment.end - segment.start) * ratio
            chunks.append(_TelopChunk(start=cur_start, end=end_t, runs=cur_runs))
            cur_runs = []
            cur_len = 0
            cur_start = end_t
        cur_runs.append((word, color))
        cur_len += len(word)
    if cur_runs:
        chunks.append(_TelopChunk(start=cur_start, end=segment.end, runs=cur_runs))
    return chunks


def _emphasis_color_for(
    word_start: float | None,
    word_end: float | None,
    plan: EditPlan,
) -> str | None:
    if word_start is None or word_end is None:
        return None
    for e in plan.emphasis:
        es, ee = e.get("start"), e.get("end")
        if es is None or ee is None:
            continue
        # any overlap
        if not (word_end < es or word_start > ee):
            return e.get("color")
    return None


def render_ass(
    segments: list[Segment],
    plan: EditPlan,
    style: CaptionStyle,
    out_path: Path,
    resolution: tuple[int, int] = (1920, 1080),
) -> None:
    primary = hex_to_ass_color(style.base_color)
    outline = hex_to_ass_color(style.stroke_color)
    width, height = resolution

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{style.font_family},{style.font_size_px},{primary},&H000000FF&,{outline},&H64000000&,{1 if style.font_weight.lower() in ("bold", "700") else 0},0,0,0,100,100,0,0,1,{style.stroke_width_px},2,2,40,40,80,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    lines: list[str] = [header]
    for seg in segments:
        for chunk in _segment_to_chunks(seg, plan, style):
            text_parts: list[str] = []
            for word, color_name in chunk.runs:
                if color_name and color_name in style.emphasis_colors:
                    c = hex_to_ass_color(style.emphasis_colors[color_name])
                    text_parts.append(f"{{\\1c{c}}}{word}{{\\1c{primary}}}")
                else:
                    text_parts.append(word)
            text = "".join(text_parts).replace("\n", "\\N")
            line = (
                "Dialogue: 0,"
                f"{_format_time(chunk.start)},"
                f"{_format_time(chunk.end)},"
                "Default,,0,0,0,,"
                f"{{\\fad({style.fade_in_ms},{style.fade_out_ms})}}{text}"
            )
            lines.append(line)
    out_path.write_text("\n".join(lines), encoding="utf-8")
