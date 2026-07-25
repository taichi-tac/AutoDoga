"""OpenAI-driven editorial-plan generator.

Mirrors the Skill-in-Claude-Code editorial step: reads a transcript,
prompts GPT-4o with the schema + rules from SKILL.md, and produces a
JSON edit_plan the renderer accepts as-is.

Keeps the same shape as `editorial.py` output so the rest of the
pipeline (`video_pipeline.py`) does not need to know which model
wrote the plan.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from openai import OpenAI


# ── System prompt — condensed from SKILL.md ────────────────────────
# The full SKILL.md is 400+ lines; here we distill the schema + the
# hard rules the plan MUST follow. Word-level timestamps are the
# single largest failure mode, so they're called out first.
SYSTEM_PROMPT = """\
You are the editorial layer for a Japanese YouTube-style explainer
video generator. Given a transcript (segments + word-level timings)
you produce an `edit_plan` JSON that the renderer converts into a
1920×1080 avatar-explainer video.

# HARD RULES (violating these makes the video unusable)

1. TIMING: every `at` / `start` / `end` / `reveal_ats` / `highlight_ats`
   MUST come from a `word.start` in the transcript, not a segment
   start. Segment starts are off by 2-5 seconds and break the sync.
2. Overlapping elements MUST be staggered by ≥1.5s. Never fire a
   sting (❌/⭕/💡/❓) at the same instant a pill scene starts.
3. `title.main` uses `\\n` to split into 2 lines, ≤6 CJK characters
   per line. Never one long line.
4. `bullet` items: 3-5 short items. `heading` ≤10 CJK chars.
5. Negation stings must include `label` (the WORD being negated, not
   just ❌). `label` is 5-8 CJK chars. Position at whiteboard center:
   x≈28-32%, y≈30%, size≈14-18%.
6. Every element that has empty space around it must be centered in
   the whiteboard (x=30-35%).

# OUTPUT SCHEMA (return ONLY this JSON, no prose)

{
  "sections": [{"start": 0.0, "end": ?, "title": "6-10 CJK章タイトル"}],
  "emphasis": [{"start": ?, "end": ?, "word": "強調語", "color": "keyword|number|callout"}],
  "se_cues": [],
  "zoom_punches": [],
  "shorts": [],
  "video_title": "動画全体のタイトル (12-24 CJK)",
  "scene_track": [
    {"start": 0.0, "end": ?, "layout": "A|B|C|D",
     "slide": {"type": "title|number|bullet|diagram",
               "data": {"main": "見出し", "sub": "任意", "reveal_ats": [?]}}}
  ],
  "avatar_hints": [],
  "broll_keywords": [],
  "overlays": [
    {"start": ?, "end": ?, "asset": "illustration:success",
     "position": {"x": "18%", "y": "22%", "size": "32%", "caption": "13文字以内"},
     "animation": "fade|slide-left|slide-right|slide-up|pop"}
  ],
  "negations": [
    {"at": ?, "kind": "cross|prohibit", "duration": 1.0,
     "x": "28%", "y": "30%", "size": "16%", "label": "5-8字"}
  ],
  "affirmations": [
    {"at": ?, "duration": 1.0, "x": "28%", "y": "30%", "size": "16%",
     "label": "5-8字"}
  ],
  "insights": [
    {"at": ?, "duration": 1.3, "x": "28%", "y": "30%", "size": "15%",
     "label": "5-8字"}
  ],
  "surprises": [
    {"at": ?, "duration": 1.2, "x": "32%", "y": "30%", "size": "16%",
     "label": "5-8字"}
  ],
  "bgm": true
}

# LAYOUT KEYS
- A: avatar only, no slide (opening / narration passages)
- B: title hero pill, avatar right (opening card)
- C: single title/number/diagram center-left, avatar right
- D: bullet list left, avatar right

# STING KIND DECISION TREE
- ❌ cross: 「〜ではありません」「NG」「間違い」→ use negation with kind=cross
- 🚫 prohibit: 「不要」「禁止」「〜しなくていい」→ use negation with kind=prohibit
- ⭕ circle: 「〜だからです」「大事なのは〜」→ use affirmation (kind auto)
- 💡 insight: 「なるほど」「そこで」→ use insight (kind auto)
- ❓ mystery: 「なぜ?」「実は」「意外」→ use surprise (kind auto)

# STING TIMING RULE (repeat: 1.5s AFTER underlying element starts)
- If pill scene starts at t=T, sting `at` MUST be ≥ T + 1.5s
- Otherwise the sting occludes the pill during its entry animation
"""


USER_PROMPT_TEMPLATE = """\
Transcript ({n} segments, {duration:.1f}s total):

{transcript_json}

Produce the edit_plan JSON. Return ONLY the JSON (no ```json fence, no prose).
"""


def make_edit_plan_openai(
    segments: list,
    duration: float,
    *,
    api_key: str,
    model: str = "gpt-4o",
) -> dict:
    """Call GPT-4o with the transcript and return an edit_plan dict.

    The returned dict has the same shape as `editorial.EditPlan.as_dict()`
    so `video_pipeline.run_video_pipeline` can consume it via
    `write_plan` → `--plan` handoff.
    """
    client = OpenAI(api_key=api_key)

    # Trim transcript to what the model actually needs — segment
    # text + word list (with start/end). Whisper's confidence scores
    # only bloat the prompt.
    trimmed = []
    for i, seg in enumerate(segments):
        words = []
        for w in (getattr(seg, "words", None) or []):
            words.append({
                "w": w.get("word") if isinstance(w, dict) else getattr(w, "word", ""),
                "s": round(float(w.get("start") if isinstance(w, dict) else getattr(w, "start", 0)), 2),
                "e": round(float(w.get("end") if isinstance(w, dict) else getattr(w, "end", 0)), 2),
            })
        trimmed.append({
            "i": i,
            "s": round(float(seg.start), 2),
            "e": round(float(seg.end), 2),
            "t": seg.text,
            "words": words,
        })
    transcript_json = json.dumps(trimmed, ensure_ascii=False)

    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT_TEMPLATE.format(
                n=len(segments),
                duration=duration,
                transcript_json=transcript_json,
            )},
        ],
        response_format={"type": "json_object"},
        temperature=0.4,
    )
    text = resp.choices[0].message.content
    # Some models occasionally wrap output in ```json — strip it.
    text = re.sub(r"^```(?:json)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


def write_plan_json(plan_dict: dict, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(plan_dict, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
