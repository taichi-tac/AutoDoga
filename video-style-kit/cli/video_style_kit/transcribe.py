"""Speech-to-text with per-word timestamps using faster-whisper.

Default model: kotoba-tech/kotoba-whisper-v2.0 — best Japanese accuracy/speed
balance on Apple Silicon. Falls back to large-v3 if unavailable.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start,
            "end": self.end,
            "text": self.text,
            "words": self.words,
        }


def transcribe(
    input_path: Path,
    model_name: str = "small",
    device: str = "auto",
    compute_type: str = "int8",
    language: str = "ja",
    initial_prompt: str | None = None,
    fallback_model: str = "base",
) -> list[Segment]:
    """Transcribe a media file and return word-timestamped segments.

    Tries the preferred Japanese-tuned CT2 model first; falls back to upstream
    Whisper large-v3 if the model is unavailable (typically when the HF repo
    name passed in is the unconverted transformers format).

    Suppresses common Japanese Whisper hallucinations via initial_prompt and
    a VAD prefilter.
    """
    from faster_whisper import WhisperModel  # imported lazily to keep CLI fast

    if initial_prompt is None:
        # Discourage the common "ご視聴ありがとうございました" hallucination
        # by anchoring the model on neutral context.
        initial_prompt = "これは日本語の解説動画です。話者は丁寧語で説明しています。"

    try:
        model = WhisperModel(model_name, device=device, compute_type=compute_type)
    except (RuntimeError, ValueError) as e:
        # Common cause: the HF repo is in transformers format, not CT2.
        print(
            f"[transcribe] failed to load '{model_name}' ({e.__class__.__name__});"
            f" falling back to '{fallback_model}'"
        )
        model = WhisperModel(fallback_model, device=device, compute_type=compute_type)
    segments_iter, _info = model.transcribe(
        str(input_path),
        language=language,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        initial_prompt=initial_prompt,
        condition_on_previous_text=False,  # reduces drift on long videos
    )

    result: list[Segment] = []
    for seg in segments_iter:
        words = [
            {
                "start": float(w.start) if w.start is not None else None,
                "end": float(w.end) if w.end is not None else None,
                "word": w.word,
                "probability": float(w.probability) if w.probability is not None else None,
            }
            for w in (seg.words or [])
        ]
        result.append(
            Segment(
                start=float(seg.start),
                end=float(seg.end),
                text=seg.text.strip(),
                words=words,
            )
        )
    return result


def write_transcript(segments: list[Segment], out_path: Path) -> None:
    out_path.write_text(
        json.dumps([s.to_dict() for s in segments], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def read_transcript(path: Path) -> list[Segment]:
    data = json.loads(path.read_text(encoding="utf-8"))
    segments = [
        Segment(
            start=d["start"],
            end=d["end"],
            text=d["text"],
            words=d.get("words", []),
        )
        for d in data
    ]
    # Repair drift between `text` and `words[].word` — happens when a user
    # or Claude Code manually corrects transcript.json typos (the fix
    # lands on `text` but the word-level tokens keep the raw Whisper
    # output). The chunker builds captions from `words`, so uncorrected
    # tokens would leak the typo back into the rendered subtitle. When
    # we detect the mismatch we rebuild `words` from `text` by evenly
    # redistributing the timestamps across the corrected characters —
    # emphasis word-matching still works since it operates on the
    # concatenated form.
    for seg in segments:
        if not seg.words:
            continue
        joined = "".join((w.get("word") or "") for w in seg.words)
        if joined == seg.text:
            continue
        _rebuild_words_from_text(seg)
    return segments


def _rebuild_words_from_text(seg: Segment) -> None:
    """Redistribute `seg.text` across the existing word timestamps.

    Used when downstream code (or a human) has corrected `seg.text` but
    left `seg.words` untouched. We keep the first/last timestamps intact
    and split the corrected text into N substrings of proportional
    length so the chunker still sees per-word timing. Colours picked by
    text-match will land correctly since matching happens on the
    concatenated form.
    """
    text = seg.text
    if not text:
        seg.words = []
        return
    words = seg.words or []
    n_slots = max(1, len(words))

    # Distribute characters across n_slots pieces as evenly as possible.
    n_chars = len(text)
    piece_lens: list[int] = []
    base, rem = divmod(n_chars, n_slots)
    for i in range(n_slots):
        piece_lens.append(base + (1 if i < rem else 0))

    # Preserve original per-slot timestamps if they exist, otherwise
    # linear-interpolate between seg.start / seg.end.
    def _slot_time(i: int) -> tuple[float, float]:
        if i < len(words) and words[i].get("start") is not None:
            start = float(words[i]["start"])
        else:
            start = seg.start + (i / n_slots) * (seg.end - seg.start)
        if i < len(words) and words[i].get("end") is not None:
            end = float(words[i]["end"])
        else:
            end = seg.start + ((i + 1) / n_slots) * (seg.end - seg.start)
        return start, end

    new_words: list[dict] = []
    cursor = 0
    for i, pl in enumerate(piece_lens):
        if pl == 0:
            continue
        chunk = text[cursor : cursor + pl]
        cursor += pl
        s, e = _slot_time(i)
        new_words.append(
            {
                "start": s,
                "end": e,
                "word": chunk,
                "probability": 1.0,
            }
        )
    seg.words = new_words
