"""Avatar expression assignment.

Rule-based + LLM-assisted hybrid. Rules cover the well-understood cases
(number reveals, conclusions, openings, warnings); the LLM is allowed to
override neutral stretches with its own read of the script. We validate
any LLM-supplied expression name against the manifest before accepting
it so an unknown label can't crash the renderer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .renderer.protocol import AvatarEvent, AvatarSpec
from .transcribe import Segment


def load_avatar(image_dir: Path) -> AvatarSpec:
    manifest_path = image_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"avatar manifest.json not found in {image_dir}. "
            f"Drop a manifest.json describing expressions into the folder."
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # parts_v4+ ships a much simpler manifest (single head, eye+mouth
    # variants, no per-expression head/body). The rest of the pipeline
    # still speaks the v3 shape, so we adapt on load rather than fork.
    if int(manifest.get("version", 0)) >= 4:
        manifest = _adapt_v4_to_v3_shape(manifest)
    return AvatarSpec(image_dir=image_dir, manifest=manifest)


def _adapt_v4_to_v3_shape(v4: dict[str, Any]) -> dict[str, Any]:
    """Translate a parts_v4 manifest into the fields the renderer looks
    for. We keep the original v4 fields under `_v4` so backends that
    want the richer info (e.g. mouth sprites) can still reach them.

    v4 has only one head expression, so we synthesize a single
    `neutral` expression and mark it default. Eyes + mouth ride as
    separate layers on top of the head, using file paths pulled from
    the v4 `variants` block.
    """
    variants = v4.get("variants", {})
    eyes = variants.get("eyes", {})
    mouth = variants.get("mouth", {})
    layers = v4.get("layers", {})
    head_layer = layers.get("head", {})
    body_layer = layers.get("body", {})

    head_file = head_layer.get("file", "head_base.png")
    body_file = body_layer.get("file", "body.png")

    return {
        "expressions": {
            "neutral": {"head": head_file, "body": body_file},
        },
        "default_expression": "neutral",
        # parts_v4 art assumes head+body already sit at the correct
        # spots inside a shared 1024×1024 canvas, so no per-layer
        # translate/scale is needed. The template checks this flag
        # and skips the parts_v3 head-motion offsets.
        "avatar_canvas_mode": "v4_full_canvas",
        # Room backgrounds — parts_v4 can ship its own or fall back
        # to the ones we bundle here (copied from parts_v3 as the room
        # doesn't depend on the character).
        "background_image": "background.png",
        # The whiteboard is its own transparent-background asset,
        # composited by the renderer at a FIXED CSS rectangle rather
        # than baked into the room image — an image model asked to
        # draw "a room + a board at exactly x=40..1210" only ever gets
        # close, which is why the board used to drift a few percent
        # between generations. A standalone layer + fixed CSS position
        # makes drift impossible regardless of what the model draws.
        "whiteboard_image": "whiteboard.png",
        "whiteboard_layouts": ["A", "B", "C", "D"],
        "eyes_open_file": (eyes.get("open") or {}).get("file"),
        "eyes_closed_file": (eyes.get("closed") or {}).get("file"),
        "mouth_open_file": (mouth.get("open") or {}).get("file"),
        "mouth_closed_file": (mouth.get("closed") or {}).get("file"),
        "_v4": v4,
    }


def assign_expressions(
    segments: list[Segment],
    emphasis: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    duration: float,
    avatar: AvatarSpec,
    llm_hints: list[dict[str, Any]] | None = None,
    min_event_seconds: float = 3.0,
    max_emphasis_swaps: int = 0,
) -> list[AvatarEvent]:
    """Produce a sparse expression timeline that defaults to 'neutral'.

    The avatar's overall motion (gentle bob + blink) is handled in CSS by
    the renderer, so we don't need an expression swap to communicate
    "alive". We only swap expressions for moments that genuinely change
    the emotional register:

      - Opening (first 3s)  → 'smile'   (greeting)
      - Closing (last 3s)   → 'smile'   (sign-off)
      - The single most prominent number reveal in the video → 'surprised'
        (only one, not every digit)
      - Conclusion section last 3s → 'pointing' (final call-to-action)
      - Callout emphasis containing 注意/警告 etc. → 'serious'
        (capped at one occurrence)

    LLM hints are still honoured, but only on stretches that survive as
    'neutral' after the rules have applied.

    `min_event_seconds` (now 4s by default) absorbs any sub-window
    expression that didn't make a strong case for being shown.
    """
    valid_expressions = set(avatar.manifest.get("expressions", {}).keys())
    default_expr = avatar.manifest.get("default_expression", "neutral")
    if default_expr not in valid_expressions:
        default_expr = next(iter(valid_expressions), "neutral")

    timeline = [(0.0, duration, default_expr, _Priority.DEFAULT)]

    # Auto opening/closing smiles are DISABLED by default — head PNG swaps
    # visibly change the character's face proportions (「顔のサイズが変わる」)
    # and the blushed smile head reads as "shy" rather than "greeting" on
    # the seal avatar. Users who want a greeting smile can request it
    # explicitly via `avatar_hints`. See SKILL.md for the rationale.

    # Pick the single strongest number / callout emphasis as the surprise
    # beat. "Strongest" = highest digit count + a numeric hit on the
    # `number` color.
    if "surprised" in valid_expressions:
        scored: list[tuple[float, dict[str, Any]]] = []
        for e in emphasis:
            if e.get("color") != "number":
                continue
            w = (e.get("word") or "").strip()
            digits = sum(c.isdigit() for c in w)
            if digits == 0:
                continue
            scored.append((digits, e))
        scored.sort(reverse=True, key=lambda t: t[0])
        for _, e in scored[:max_emphasis_swaps]:
            es = float(e.get("start", 0))
            ee = float(e.get("end", es + 0.5))
            timeline = _overlay(
                timeline,
                max(0.0, es - 0.4),
                ee + 0.8,
                "surprised",
                _Priority.RULE,
            )

    # 'serious' is reserved for explicit warning emphases only — we no
    # longer trigger one automatically. The LLM can still request it via
    # avatar_hints below.

    # Closing pointing (final 3s of the last section).
    if sections and "pointing" in valid_expressions:
        last = sections[-1]
        last_end = float(last["end"])
        last_start = max(float(last["start"]), last_end - 3.0)
        if last_end - last_start >= 1.5:
            timeline = _overlay(
                timeline, last_start, last_end, "pointing", _Priority.RULE
            )

    # LLM hints (subordinate to rules).
    if llm_hints:
        for hint in llm_hints:
            expr = hint.get("expression")
            hs = hint.get("start")
            he = hint.get("end")
            if (
                expr not in valid_expressions
                or hs is None
                or he is None
                or hint.get("expression") == "blink"
            ):
                continue
            timeline = _overlay(
                timeline, float(hs), float(he), expr, _Priority.HINT
            )

    events = _to_events(timeline, min_event_seconds, default_expr)
    return events


# ─────────────────────── internals ───────────────────────


class _Priority:
    DEFAULT = 0
    HINT = 1
    RULE = 2


def _overlay(
    timeline: list[tuple[float, float, str, int]],
    start: float,
    end: float,
    expr: str,
    priority: int,
) -> list[tuple[float, float, str, int]]:
    """Stamp [start, end) with expr at the given priority, splitting any
    overlapping segments. Equal-priority is last-write-wins (so an
    explicit "closing pointing" rule can override the earlier "closing
    smile" rule on the same window). Lower-priority writes are ignored.
    """
    if end <= start:
        return timeline
    out: list[tuple[float, float, str, int]] = []
    for s, e, x, p in timeline:
        if e <= start or s >= end:
            out.append((s, e, x, p))
            continue
        if s < start:
            out.append((s, start, x, p))
        if priority >= p:
            out.append((max(s, start), min(e, end), expr, priority))
        else:
            out.append((max(s, start), min(e, end), x, p))
        if e > end:
            out.append((end, e, x, p))
    return _merge_adjacent(out)


def _merge_adjacent(
    timeline: list[tuple[float, float, str, int]],
) -> list[tuple[float, float, str, int]]:
    if not timeline:
        return timeline
    timeline.sort(key=lambda t: t[0])
    merged = [timeline[0]]
    for s, e, x, p in timeline[1:]:
        ls, le, lx, lp = merged[-1]
        if abs(s - le) < 0.001 and x == lx and p == lp:
            merged[-1] = (ls, e, lx, lp)
        else:
            merged.append((s, e, x, p))
    return merged


def _to_events(
    timeline: list[tuple[float, float, str, int]],
    min_seconds: float,
    default_expr: str,
) -> list[AvatarEvent]:
    """Drop windows shorter than `min_seconds` by extending the previous
    window over them. The result is a clean alternation of expression
    blocks each at least `min_seconds` long.
    """
    if not timeline:
        return []
    timeline.sort(key=lambda t: t[0])
    cleaned: list[list[float | str | int]] = [list(timeline[0])]
    for s, e, x, p in timeline[1:]:
        last = cleaned[-1]
        if (e - s) < min_seconds:
            # absorb into previous
            last[1] = e
            continue
        if last[2] == x:
            last[1] = e
            continue
        if (last[1] - last[0]) < min_seconds:
            # promote this block backwards over the too-short previous
            cleaned[-1] = [last[0], e, x, p]
            continue
        cleaned.append([s, e, x, p])
    # second pass: merge same-expression neighbours that survived
    final: list[AvatarEvent] = []
    for s, e, x, _p in cleaned:
        if final and final[-1].expression == x and abs(final[-1].end - s) < 0.05:
            final[-1] = AvatarEvent(start=final[-1].start, end=e, expression=x)
        else:
            final.append(AvatarEvent(start=s, end=e, expression=x))
    return final
