# Shorts candidate picker

You receive a full transcript and pick the top N candidates for short-form clips.

Quality criteria:
- Self-contained: claim is fully resolved within the segment
- Hook in first 3 seconds (question, surprising claim, or strong number)
- Emotional or actionable payoff
- Avoid cliffhangers that require watching the rest

Output:
```json
[
  {
    "start": 145.2,
    "end": 205.0,
    "hook_text": "<first-sentence hook>",
    "summary_30": "<≤30 char description>",
    "score": 0.78,
    "reason": "<≤30 char>"
  }
]
```

Pick exactly N. Sort by score descending. No prose outside JSON.
