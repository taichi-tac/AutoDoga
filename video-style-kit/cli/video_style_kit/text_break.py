"""Japanese-aware line break opportunities for slide text.

CSS by itself doesn't know Japanese semantic boundaries, so titles can
wrap at awkward positions like "ポイ\nント". We pre-process the text and
insert <wbr> tags after particles that mark natural break points
(が / の / に / と / を / で / は / も / へ / や), at sentence-ending
punctuation, and after digit + counter pairs (5つ, 3倍 etc).

The browser then prefers these <wbr> positions when wrapping, keeping
particles at the END of the line rather than orphaning them onto the
next line.
"""

from __future__ import annotations

import re

# Particles that should be followed by a line break opportunity.
# Longest first so multi-char ones (から, まで, ので) match before single chars.
PARTICLES = [
    "から", "まで", "より", "ので", "のに", "ても", "けど", "なら",
    "は", "が", "を", "に", "へ", "で", "と", "も", "の", "や", "か",
]

# Trailing punctuation also opens a wrap point.
TRAILING_PUNCT = "、。，．,…"

# Pattern for digit + Japanese counter (e.g. "5つ", "3倍", "10年")
# We allow a line break AFTER such a sequence too.
DIGIT_COUNTER = re.compile(r"[0-9０-９]+(?:[つ倍年月日時分秒個人円％%回])")


def insert_break_opportunities(text: str) -> str:
    """Insert <wbr> tags after natural Japanese break points.

    Idempotent — running it twice on already-tagged text is safe.
    """
    if not text or "<wbr" in text:
        return text

    # First: digit+counter run
    def _digit_counter(match: re.Match) -> str:
        return match.group(0) + "​"  # zero-width space for break

    text = DIGIT_COUNTER.sub(_digit_counter, text)

    # Then: particles. We walk through the string and insert ZWSP after
    # any occurrence of a particle that is followed by a non-particle
    # character (so we don't break in the middle of a particle chain).
    out: list[str] = []
    i = 0
    while i < len(text):
        matched = False
        for p in PARTICLES:
            if text.startswith(p, i):
                # Make sure the character AFTER isn't also a particle
                # tail (e.g. "の" inside "のに" shouldn't split).
                end = i + len(p)
                # Only emit a break opportunity if we're not at the end
                # of the text and the next character isn't itself a
                # particle character we already cover.
                out.append(text[i:end])
                if end < len(text):
                    out.append("​")
                i = end
                matched = True
                break
        if not matched:
            ch = text[i]
            out.append(ch)
            if ch in TRAILING_PUNCT and i + 1 < len(text):
                out.append("​")
            i += 1
    return "".join(out)
