"""ASS subtitle generation with Japanese-aware semantic breaking.

Breaks captions at natural Japanese boundaries (sentence-end punctuation,
clause comma, particle end of 文節) instead of arbitrary character counts.

Strategy:
  1. Walk through word-level Whisper output, tagging each word's
     "break_after" strength (3=sentence, 2=clause, 1=particle, 0=none).
  2. Pack words into chunks under (max_chars_per_line × max_lines), forcing
     a commit at strength-3 boundaries and choosing the rightmost meaningful
     break inside the chunk when overflow would happen.
  3. Within each chunk that exceeds one line, insert `\\N` at the break
     closest to the midpoint with the highest strength.
  4. Emphasis words from edit_plan are color-tagged inline via `{\\1c&H..&}`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import CaptionStyle
from .editorial import EditPlan
from .transcribe import Segment


# Japanese punctuation that ends a sentence (strongest break)
STRONG_BREAK_CHARS = "。！？!?…"
# Japanese punctuation that ends a clause (medium break)
MEDIUM_BREAK_CHARS = "、，,・"
# Particles that commonly end a 文節 (weak break — acceptable line break).
# Deliberately excludes の and や: they bind tightly to the following word
# (genitive / attributive / coordinate) and breaking after them looks awkward
# in subtitles (e.g. "5つの" alone on a line). Order matters: longest first
# so `endswith` matches "ので" before "で", etc.
PARTICLE_BREAK = (
    "から", "まで", "より", "ので", "のに", "でも", "ても",
    "けど", "けれど", "なら", "ばかり",
    "は", "が", "を", "に", "へ", "で", "と", "も",
    "か", "ね", "よ", "ぞ", "わ", "ば",
)
# Sentinel "run" inserted in chunk.runs to mark a hard line break.
LINE_BREAK_MARKER = "\x00BR\x00"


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
    runs: list[tuple[str, str | None]]  # (text, emphasis_color_name | None | LINE_BREAK_MARKER)


@dataclass
class _Word:
    text: str
    start: float
    end: float
    color: str | None
    break_after: int = 0  # 0..3

    @property
    def length(self) -> int:
        return len(self.text)


def _break_strength_after(word_text: str) -> int:
    """How strong a line/chunk break opportunity comes AFTER this word.

    3 = sentence-final punctuation
    2 = clause-comma
    1 = ends with a sentence-particle
    0 = none / mid-phrase
    """
    stripped = word_text.rstrip()
    if not stripped:
        return 0
    last = stripped[-1]
    if last in STRONG_BREAK_CHARS:
        return 3
    if last in MEDIUM_BREAK_CHARS:
        return 2
    # Check trailing particle but only if word is more than just the particle alone,
    # to avoid e.g. treating "は" by itself (the topic marker said alone) as breakable.
    for p in PARTICLE_BREAK:
        if stripped.endswith(p) and len(stripped) > len(p):
            return 1
    return 0


TRAILING_PUNCT = set("、。！？!?,.…・，")


def _find_all_text_matches(
    raw: list[dict[str, Any]], target: str, max_words: int = 30
) -> list[tuple[int, int]]:
    """Find every (start_idx, end_idx_exclusive) span whose concatenated text
    equals `target`. Whisper for Japanese fragments words into sub-mora
    tokens, so we sweep every possible starting position rather than guess
    from a time anchor — Claude's emphasis time can be off by seconds.

    We also accept overshoot by trailing CJK punctuation, since Whisper often
    glues e.g. "回、" together while Claude emits the bare "週3回".
    """
    matches: list[tuple[int, int]] = []
    n = len(raw)
    if not target:
        return matches
    for start in range(n):
        # Only start a candidate match where the first character could match
        # (cheap reject — keeps the worst case bounded for long transcripts).
        first_tok = raw[start]["text"].replace(" ", "")
        if not first_tok:
            continue
        if not target.startswith(first_tok[0]):
            continue
        accumulated = ""
        for end in range(start, min(n, start + max_words)):
            accumulated += raw[end]["text"].replace(" ", "")
            if accumulated == target:
                matches.append((start, end + 1))
                break
            # Accept overshoot if the extra chars are only trailing punctuation.
            if len(accumulated) > len(target) and accumulated.startswith(target):
                extra = accumulated[len(target):]
                if all(c in TRAILING_PUNCT for c in extra):
                    matches.append((start, end + 1))
                break
            if not target.startswith(accumulated):
                break
    return matches


def _assign_emphasis_colors(
    raw: list[dict[str, Any]],
    plan: EditPlan,
    *,
    segment_start: float | None = None,
    segment_end: float | None = None,
) -> list[str | None]:
    """Compute the emphasis color (or None) for each Whisper token.

    Claude emits whole semantic units like "80%" or "視聴者の心" while
    Whisper hands us sub-mora fragments — and Claude's emphasis time can
    drift seconds from the actual utterance. So we drive coloring off the
    `word` text: search every starting position for a contiguous run of
    Whisper tokens that concatenate to the target text. Among multiple
    matches (e.g. "5秒" appears twice), prefer the one closest in time
    to the emphasis anchor.

    If text matching fails entirely we fall back to time-range overlap so
    a slightly-paraphrased annotation isn't silently dropped. To avoid the
    fallback from bleeding across segments — e.g. Claude says "20%" with
    time t1..t2 but the word is in a different segment, and t1..t2 happens
    to cover unrelated words in this one — we skip the time fallback unless
    Claude's time anchor overlaps the segment time bounds (when provided).
    """
    n = len(raw)
    colors: list[str | None] = [None] * n
    if not n:
        return colors

    for e in plan.emphasis:
        target = (e.get("word") or "").strip().replace(" ", "")
        color = e.get("color")
        if not color:
            continue
        es = e.get("start")
        ee = e.get("end")

        matched: tuple[int, int] | None = None
        if target:
            candidates = _find_all_text_matches(raw, target)
            if candidates:
                if es is not None:
                    candidates.sort(key=lambda m: abs(raw[m[0]]["start"] - es))
                matched = candidates[0]

        if matched is not None:
            for i in range(matched[0], matched[1]):
                if colors[i] is None:
                    colors[i] = color
            continue

        if es is None or ee is None:
            continue
        # Skip time fallback if Claude's anchor is clearly outside this
        # segment — it indicates the target lives in a neighbouring segment
        # and the time-only overlap here would only mis-colour bystanders.
        if segment_start is not None and segment_end is not None:
            if ee < segment_start or es > segment_end:
                continue
        for i, w in enumerate(raw):
            if colors[i] is not None:
                continue
            if not (w["end"] < es or w["start"] > ee):
                colors[i] = color
    return colors


def _segment_raw_words(segment: Segment) -> list[dict[str, Any]]:
    """Trim and normalise a segment's word list into plain dicts. Whisper
    occasionally prefixes a token with whitespace; strip it so captions
    don't render with stray leading spaces.
    """
    raw: list[dict[str, Any]] = []
    if segment.words:
        for w in segment.words:
            txt = (w.get("word") or "").strip()
            if not txt:
                continue
            raw.append(
                {
                    "text": txt,
                    "start": float(w.get("start", segment.start)),
                    "end": float(w.get("end", segment.end)),
                }
            )
    else:
        raw.append(
            {
                "text": segment.text.strip(),
                "start": segment.start,
                "end": segment.end,
            }
        )
    return raw


def _build_words(segment: Segment, plan: EditPlan) -> list[_Word]:
    """Build a per-segment `_Word` list with locally-assigned emphasis colors.

    Used by tests and any caller that processes a single segment in
    isolation. Production rendering should prefer the global colouring path
    in `render_ass` so that emphasis bleed-over across segment boundaries
    is impossible.
    """
    raw = _segment_raw_words(segment)
    colors = _assign_emphasis_colors(
        raw, plan, segment_start=segment.start, segment_end=segment.end
    )
    return [
        _Word(
            text=rw["text"],
            start=rw["start"],
            end=rw["end"],
            color=colors[i],
            break_after=_break_strength_after(rw["text"]),
        )
        for i, rw in enumerate(raw)
    ]


def _words_from_raw(
    raw: list[dict[str, Any]], colors: list[str | None]
) -> list[_Word]:
    return [
        _Word(
            text=rw["text"],
            start=rw["start"],
            end=rw["end"],
            color=colors[i] if i < len(colors) else None,
            break_after=_break_strength_after(rw["text"]),
        )
        for i, rw in enumerate(raw)
    ]


# Hiragana that often appears as a standalone particle when Whisper emits a
# single-character word; we'd rather not break right BEFORE them so they stay
# attached to the preceding noun.
SINGLE_CHAR_PARTICLES = set("はがをにへでとものやかねよぞわばも")


def _char_class(c: str) -> str:
    """Group Unicode codepoints into rough script classes used for safe-break
    detection. Whisper for Japanese often slices words into sub-mora fragments,
    so we use script continuity to avoid breaking inside e.g. a katakana word.
    """
    if not c:
        return "other"
    cp = ord(c)
    if (
        0x30A0 <= cp <= 0x30FF
        or 0x31F0 <= cp <= 0x31FF
        or 0xFF65 <= cp <= 0xFF9F
    ):
        return "katakana"
    if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
        return "kanji"
    if 0x3040 <= cp <= 0x309F:
        return "hiragana"
    if c.isascii() and (c.isalnum() or c in "._-"):
        return "ascii"
    return "other"


# Small kana / sokuon that must stay attached to the preceding character.
NO_BREAK_BEFORE = set("ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮーゝゞ々")


def _is_safe_break_between(
    left: str,
    right: str,
    left_break_strength: int = 0,
) -> bool:
    """False if a line break between these two adjacent words would split a
    visual word.

    Rules:
      1. Small kana / 長音 / 踊り字 must stay attached to the previous mora.
      2. A break inside a same-script run (katakana / ascii / hiragana / kanji
         that flow as one visual word) is unsafe — unless the left token
         explicitly ended with a particle or punctuation (i.e.
         left_break_strength ≥ 1). This protects against Whisper-style
         sub-mora fragmentation, e.g. "ポイ" / "ント" or "どう" / "か".
      3. Cross-script transitions are always safe to break across.
    """
    if not left or not right:
        return True
    last = left[-1]
    nxt = right[0]
    if nxt in NO_BREAK_BEFORE:
        return False
    lc = _char_class(last)
    nc = _char_class(nxt)
    if lc == nc and lc in ("katakana", "ascii", "hiragana", "kanji"):
        # Same-script run: only break if the left token gave us a real cue.
        return left_break_strength >= 1
    return True


def _find_best_split(words: list[_Word]) -> int | None:
    """Find the rightmost safe index `k` (1..len-1) such that splitting
    words[:k] and words[k:] uses the strongest available natural break,
    preferring later positions on ties. Returns None if there is no internal
    safe break point at all.
    """
    best_idx: int | None = None
    best_strength = 0
    for i, w in enumerate(words[:-1]):
        if not _is_safe_break_between(words[i].text, words[i + 1].text, w.break_after):
            continue
        s = w.break_after
        if s == 0:
            continue
        if s > best_strength or (
            s == best_strength and (best_idx is None or i + 1 > best_idx)
        ):
            best_strength = s
            best_idx = i + 1
    return best_idx


def _layout_lines(
    words: list[_Word], style: CaptionStyle
) -> list[tuple[str, str | None]]:
    """Place a single chunk's words on up to `max_lines` lines, inserting the
    LINE_BREAK_MARKER at the strongest natural break that keeps both lines
    under `max_chars_per_line` (with a safe-break / no-mid-word guarantee).
    """
    total = sum(w.length for w in words)
    runs: list[tuple[str, str | None]] = []

    if total <= style.max_chars_per_line or style.max_lines < 2 or len(words) <= 1:
        return [(w.text, w.color) for w in words]

    max_line = style.max_chars_per_line
    # Enumerate every safe break position with its resulting line lengths.
    # Entry: (split_index, strength, -split_quality_penalty, -abs_imbalance)
    # split_quality_penalty: 1 if the break would orphan a particle to the
    # next line (e.g. break right BEFORE "で"); 0 otherwise.
    valid: list[tuple[int, int, int, int]] = []
    fallback: list[tuple[int, int, int, int]] = []
    running = 0
    for i, w in enumerate(words[:-1]):
        running += w.length
        nxt = words[i + 1]
        if not _is_safe_break_between(w.text, nxt.text, w.break_after):
            continue
        line1, line2 = running, total - running
        # Penalise breaks that orphan a leading particle to the next line.
        orphan_penalty = 1 if nxt.text and nxt.text[0] in SINGLE_CHAR_PARTICLES else 0
        entry = (i + 1, w.break_after, -orphan_penalty, abs(line1 - line2))
        if line1 <= max_line and line2 <= max_line:
            valid.append(entry)
        else:
            fallback.append(entry)

    pick_pool = valid or fallback
    if not pick_pool:
        return [(w.text, w.color) for w in words]

    # Pick: strength desc, then non-orphan, then balance.
    best_idx, *_ = max(pick_pool, key=lambda e: (e[1], e[2], -e[3]))

    for i, w in enumerate(words):
        runs.append((w.text, w.color))
        if i == best_idx - 1:
            runs.append((LINE_BREAK_MARKER, None))
    return runs


def _segment_to_chunks(
    segment: Segment,
    plan: EditPlan,
    style: CaptionStyle,
    *,
    pre_built_words: list[_Word] | None = None,
) -> list[_TelopChunk]:
    """Break a segment at Japanese semantic boundaries, then size-pack chunks.

    If `pre_built_words` is provided, use it instead of rebuilding from the
    segment + plan — this is how the global emphasis-colouring path passes
    its pre-assigned colours through.
    """
    words = pre_built_words if pre_built_words is not None else _build_words(segment, plan)
    if not words:
        return []
    max_total = style.max_chars_per_line * style.max_lines

    chunks: list[_TelopChunk] = []
    buf: list[_Word] = []
    buf_len = 0

    def commit(buf_words: list[_Word]) -> None:
        if not buf_words:
            return
        chunks.append(
            _TelopChunk(
                start=buf_words[0].start,
                end=buf_words[-1].end,
                runs=_layout_lines(buf_words, style),
            )
        )

    for w in words:
        # If adding this word would overflow, try to commit at best break.
        if buf and buf_len + w.length > max_total:
            split = _find_best_split(buf)
            if split is not None and split < len(buf):
                commit(buf[:split])
                buf = buf[split:]
                buf_len = sum(x.length for x in buf)
            else:
                # No good break inside buf — emit as-is.
                commit(buf)
                buf = []
                buf_len = 0
        buf.append(w)
        buf_len += w.length
        # Force commit on strong sentence-end so each sentence gets its own chunk.
        if w.break_after >= 3:
            commit(buf)
            buf = []
            buf_len = 0

    if buf:
        commit(buf)

    return chunks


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

    # Global emphasis colouring: assign colours over ALL segments' words at
    # once so that an entry like "20%" found in segment A can't time-overlap
    # into bystander words in segment B. We then slice the colour list back
    # into per-segment chunks.
    per_seg_raw = [_segment_raw_words(seg) for seg in segments]
    flat_raw = [w for s in per_seg_raw for w in s]
    flat_colors = _assign_emphasis_colors(flat_raw, plan)
    colour_slices: list[list[str | None]] = []
    cursor = 0
    for s_raw in per_seg_raw:
        colour_slices.append(flat_colors[cursor : cursor + len(s_raw)])
        cursor += len(s_raw)

    lines: list[str] = [header]
    for seg_idx, seg in enumerate(segments):
        seg_raw = per_seg_raw[seg_idx]
        seg_colors = colour_slices[seg_idx]
        pre_built = _words_from_raw(seg_raw, seg_colors)
        for chunk in _segment_to_chunks(seg, plan, style, pre_built_words=pre_built):
            text_parts: list[str] = []
            for word, color_name in chunk.runs:
                if word == LINE_BREAK_MARKER:
                    text_parts.append("\\N")
                    continue
                if color_name and color_name in style.emphasis_colors:
                    c = hex_to_ass_color(style.emphasis_colors[color_name])
                    text_parts.append(f"{{\\1c{c}}}{word}{{\\1c{primary}}}")
                else:
                    text_parts.append(word)
            text = "".join(text_parts)
            line = (
                "Dialogue: 0,"
                f"{_format_time(chunk.start)},"
                f"{_format_time(chunk.end)},"
                "Default,,0,0,0,,"
                f"{{\\fad({style.fade_in_ms},{style.fade_out_ms})}}{text}"
            )
            lines.append(line)
    out_path.write_text("\n".join(lines), encoding="utf-8")
