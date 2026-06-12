"""Editorial decision pass via Claude API.

Sends transcript + preset to Claude and receives an edit_plan JSON with:
- sections
- emphasis (word-level color highlights)
- se_cues
- zoom_punches
- shorts (60s candidates)

Falls back to a rule-based generator if ANTHROPIC_API_KEY is not set, so the
pipeline always produces a valid edit_plan even offline.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import PROMPTS_DIR, Preset
from .transcribe import Segment


@dataclass
class EditPlan:
    sections: list[dict[str, Any]]
    emphasis: list[dict[str, Any]]
    se_cues: list[dict[str, Any]]
    zoom_punches: list[dict[str, Any]]
    shorts: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sections": self.sections,
            "emphasis": self.emphasis,
            "se_cues": self.se_cues,
            "zoom_punches": self.zoom_punches,
            "shorts": self.shorts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EditPlan":
        return cls(
            sections=data.get("sections", []),
            emphasis=data.get("emphasis", []),
            se_cues=data.get("se_cues", []),
            zoom_punches=data.get("zoom_punches", []),
            shorts=data.get("shorts", []),
        )


def make_edit_plan(
    segments: list[Segment],
    preset: Preset,
    duration_seconds: float,
    model: str = "claude-opus-4-7",
    quiet_keyless: bool = False,
) -> EditPlan:
    """Try Claude API; fall back to rule-based on any failure."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        if not quiet_keyless:
            _print_keyless_notice()
        return _fallback_plan(segments, preset, duration_seconds)
    try:
        return _claude_plan(segments, preset, duration_seconds, model)
    except Exception as e:  # noqa: BLE001 — fail open to rule-based
        print(f"[editorial] Claude call failed ({e}); falling back to heuristic.")
        return _fallback_plan(segments, preset, duration_seconds)


def _print_keyless_notice() -> None:
    """User-facing setup hint when ANTHROPIC_API_KEY is missing."""
    print(
        "\n"
        "[editorial] \033[33mANTHROPIC_API_KEY is not set\033[0m\n"
        "  → Using rule-based heuristic (full pipeline still works).\n"
        "  → For Claude (Opus 4.7) editorial decisions, set your key:\n"
        "      1. Get a key:  https://console.anthropic.com/settings/keys\n"
        "      2. Save it:    video-style-kit setup\n"
        "      3. Verify:     video-style-kit doctor\n"
        "  → Suppress this notice with: --quiet-keyless\n"
    )


def _claude_plan(
    segments: list[Segment],
    preset: Preset,
    duration_seconds: float,
    model: str,
) -> EditPlan:
    import anthropic

    prompt_template = (PROMPTS_DIR / "editorial.md").read_text(encoding="utf-8")
    payload = {
        "preset_name": preset.name,
        "preset": json.loads(preset.model_dump_json()),
        "duration_seconds": duration_seconds,
        "transcript": [
            {"start": s.start, "end": s.end, "text": s.text} for s in segments
        ],
    }
    user_msg = (
        prompt_template
        + "\n\n## INPUT\n\n```json\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n```\n\nReturn only the edit_plan JSON."
    )
    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=model,
        max_tokens=16000,
        messages=[{"role": "user", "content": user_msg}],
    )
    text = "".join(
        block.text for block in resp.content if getattr(block, "type", "") == "text"
    )
    return EditPlan.from_dict(_extract_json(text))


def _extract_json(text: str) -> dict[str, Any]:
    """Tolerantly extract the first JSON object from the model's reply."""
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        return json.loads(fence.group(1))
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return json.loads(text[start : end + 1])
    raise ValueError("No JSON object found in editorial reply")


def _fallback_plan(
    segments: list[Segment],
    preset: Preset,
    duration_seconds: float,
) -> EditPlan:
    """Rule-based plan generator. Always works offline; predictable defaults."""
    minutes = max(duration_seconds / 60.0, 1.0 / 60.0)
    target_emphases = int(preset.caption.target_density_per_minute * minutes)
    max_se = int(preset.effects.se.max_per_minute * minutes)
    max_zoom = int(preset.effects.zoom_punch.max_per_minute * minutes)

    # Sections: even-split into 5 buckets of ~similar duration, snapped to segment boundaries.
    num_sections = min(5, max(3, len(segments) // 8))
    if not segments:
        sections = []
    else:
        step = max(1, len(segments) // num_sections)
        sections = []
        for i in range(0, len(segments), step):
            chunk = segments[i : i + step]
            if not chunk:
                continue
            sections.append(
                {
                    "start": chunk[0].start,
                    "end": chunk[-1].end,
                    "title": f"パート{len(sections) + 1}",
                    "summary": chunk[0].text[:40],
                }
            )

    # Emphasis: pick words that look like emphasis candidates (numbers, key terms).
    keyword_pat = re.compile(
        r"(\d+(?:\.\d+)?[％%倍年月日時分秒円]?|"
        r"重要|ポイント|結論|大事|最初に|つまり|なぜなら|理由|"
        r"絶対|必須|無料|簡単|最強|最速|最大|最小)"
    )
    emphasis: list[dict[str, Any]] = []
    for seg in segments:
        for w in seg.words:
            word = (w.get("word") or "").strip()
            if not word:
                continue
            m = keyword_pat.search(word)
            if not m:
                continue
            color = "number" if re.search(r"\d", word) else "keyword"
            emphasis.append(
                {
                    "start": w.get("start", seg.start),
                    "end": w.get("end", seg.end),
                    "word": word,
                    "color": color,
                    "reason": "heuristic match",
                }
            )
            if len(emphasis) >= target_emphases:
                break
        if len(emphasis) >= target_emphases:
            break

    # SE cues at section boundaries (one whoosh per section change).
    se_cues: list[dict[str, Any]] = []
    for s in sections[1:]:
        if len(se_cues) >= max_se:
            break
        se_cues.append(
            {
                "t": s["start"],
                "trigger": "section_change",
                "se_id": "whoosh",
                "reason": "セクション開始",
            }
        )

    # Zoom punches on number-emphases.
    zoom_punches: list[dict[str, Any]] = []
    for e in emphasis:
        if e["color"] != "number":
            continue
        if len(zoom_punches) >= max_zoom:
            break
        zoom_punches.append(
            {
                "t": e["start"],
                "duration_ms": preset.effects.zoom_punch.duration_ms,
                "scale": preset.effects.zoom_punch.scale,
                "reason": "数字強調",
            }
        )

    # Shorts: split video into N equal candidate windows around emphasis density.
    shorts = _pick_shorts(segments, preset, duration_seconds)

    return EditPlan(
        sections=sections,
        emphasis=emphasis,
        se_cues=se_cues,
        zoom_punches=zoom_punches,
        shorts=shorts,
    )


def _pick_shorts(
    segments: list[Segment],
    preset: Preset,
    duration_seconds: float,
) -> list[dict[str, Any]]:
    """Slide a window of preset.shorts.duration_seconds; score by emphasis density."""
    win = preset.shorts.duration_seconds
    count = preset.shorts.count
    if duration_seconds <= win or not segments:
        return []

    # Pre-aggregate text per second bucket for crude scoring.
    starts = [s.start for s in segments]
    candidates: list[dict[str, Any]] = []
    step = max(15, win // 4)  # slide by 15s minimum
    t = 0.0
    while t + win <= duration_seconds:
        # Score: emphasis-word count + number-word bonus
        score = 0.0
        hook_seg = None
        for seg in segments:
            if seg.end < t:
                continue
            if seg.start > t + win:
                break
            if hook_seg is None and seg.start >= t:
                hook_seg = seg
            for w in seg.words:
                word = w.get("word", "")
                if re.search(r"[％%倍円]|\d", word):
                    score += 0.3
                if any(k in word for k in ("重要", "結論", "ポイント")):
                    score += 0.4
        hook = hook_seg.text[:30] if hook_seg else ""
        candidates.append(
            {
                "start": t,
                "end": t + win,
                "hook_text": hook,
                "score": round(min(1.0, 0.4 + score / 6.0), 2),
                "reason": "ヒューリスティック選定",
            }
        )
        t += step
    # Sort by score, dedupe by overlap, take top N
    candidates.sort(key=lambda c: c["score"], reverse=True)
    picked: list[dict[str, Any]] = []
    for c in candidates:
        if any(_overlaps(c, p) for p in picked):
            continue
        picked.append(c)
        if len(picked) >= count:
            break
    return picked


def _overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return not (a["end"] <= b["start"] or b["end"] <= a["start"])


def write_plan(plan: EditPlan, out_path: Path) -> None:
    out_path.write_text(
        json.dumps(plan.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def read_plan(path: Path) -> EditPlan:
    return EditPlan.from_dict(json.loads(path.read_text(encoding="utf-8")))
