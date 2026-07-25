"""HyperFrames renderer backend.

Stamps out an HTML composition from `RenderSpec` using a fixed Jinja2
template, then shells out to `npx hyperframes render`. The template owns
the look; the LLM never writes HTML.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ...text_break import insert_break_opportunities
from ..protocol import RenderResult, RenderSpec

TEMPLATE_DIR = Path(__file__).parent / "templates"

# Whiteboard rectangle as fractions of canvas width/height — MUST match
# `.whiteboard-image` in composition.html.j2 (kept as separate literals
# there since Jinja can't import Python constants; update both together).
#
# These constants exist because the LLM that writes edit_plan.json has no
# way to know the whiteboard's actual on-screen rectangle — it only sees
# the transcript and a text description of roughly where things go. Every
# x/y/size/caption value it emits is a guess, and guesses drift (an
# overlay centered at x:30%+size:35%=47.5% when the whiteboard's own
# center is ~32.5%; a caption pill with no width cap growing past the
# board edge; a sting placed wherever, colliding with whatever else is on
# screen at that timestamp). Treat every LLM-supplied position as
# untrusted input: clamp/derive it from these known-good constants rather
# than rendering it as given.
WHITEBOARD_LEFT_FRAC = 0.020833
WHITEBOARD_WIDTH_FRAC = 0.609375
WHITEBOARD_RIGHT_FRAC = WHITEBOARD_LEFT_FRAC + WHITEBOARD_WIDTH_FRAC
WHITEBOARD_TOP_FRAC = 0.060185
WHITEBOARD_HEIGHT_FRAC = 0.759259
WHITEBOARD_BOTTOM_FRAC = WHITEBOARD_TOP_FRAC + WHITEBOARD_HEIGHT_FRAC


def _color_to_class(color: str | None) -> str | None:
    if not color:
        return None
    return color  # caller maps to .emph-<color> class


# Shared helper — accepts "45%", "320px", "0.4" (relative), or a bare
# int/float treated as pixels. Module-level since captions/negations/
# overlays all need it before their respective view lists are built.
def _to_px(val: str, base: int, default_px: int) -> int:
    if val is None:
        return default_px
    v = str(val).strip()
    if v.endswith("%"):
        try:
            return int(base * float(v[:-1]) / 100.0)
        except ValueError:
            return default_px
    if v.endswith("px"):
        try:
            return int(float(v[:-2]))
        except ValueError:
            return default_px
    try:
        return int(float(v))
    except ValueError:
        return default_px


class HyperFramesRenderer:
    backend_name = "hyperframes"

    def __init__(self, template_name: str = "composition.html.j2") -> None:
        self._env = Environment(
            loader=FileSystemLoader(str(TEMPLATE_DIR)),
            autoescape=select_autoescape(["html", "j2"]),
            keep_trailing_newline=True,
        )
        self._template = self._env.get_template(template_name)

    def build_composition(
        self,
        spec: RenderSpec,
        work_dir: Path,
    ) -> Path:
        """Stage assets and write `index.html` (+ hyperframes.json /
        meta.json / package.json / edit_meta.json) into
        `work_dir/composition/`. Does NOT invoke `npx hyperframes
        render` — this is the reusable "build" half of `render()`,
        split out so the timeline editor can rebuild a live preview
        (fast, no video encode) without duplicating this logic. Safe
        to call repeatedly against the same `work_dir`: asset copies
        are idempotent (`_copy_asset` skips identical files), and the
        JSON/HTML files are unconditionally overwritten each call.

        Returns the composition directory.
        """
        work_dir.mkdir(parents=True, exist_ok=True)
        composition_dir = work_dir / "composition"
        composition_dir.mkdir(parents=True, exist_ok=True)

        # Copy audio + avatar + broll assets into the composition directory so
        # HyperFrames' headless Chrome can load them via relative paths.
        assets_dir = composition_dir / "assets"
        assets_dir.mkdir(exist_ok=True)
        audio_rel = self._copy_asset(spec.audio_path, assets_dir, "audio")

        avatar_events_view: list[dict[str, object]] = []
        avatar_image_cache: dict[str, str] = {}
        blink_head_src: str | None = None
        blink_body_src: str | None = None
        eyes_open_src: str | None = None
        eyes_closed_src: str | None = None
        mouth_open_src: str | None = None
        mouth_closed_src: str | None = None
        avatar_split_mode = False
        avatar_background_src: str | None = None
        if spec.avatar is not None:
            avatar_assets = assets_dir / "avatar"
            avatar_assets.mkdir(exist_ok=True)
            avatar_split_mode = _manifest_has_split(spec.avatar.manifest)

            # Optional global background image from the manifest.
            bg_file = spec.avatar.manifest.get("background_image")
            if bg_file:
                bg_src_path = spec.avatar.image_dir / bg_file
                if bg_src_path.exists():
                    bg_dst = avatar_assets / bg_file
                    if not bg_dst.exists():
                        shutil.copy2(bg_src_path, bg_dst)
                    avatar_background_src = f"assets/avatar/{bg_file}"
            # Optional standalone whiteboard asset — a transparent PNG
            # composited as its own layer at a fixed CSS rectangle
            # (see composition.html.j2 `.whiteboard-image`), shown only
            # for the layouts listed in `whiteboard_layouts` (default:
            # all). Kept as a separate layer rather than baked into the
            # room image so the board's on-screen position never drifts
            # between generations regardless of what the image model draws.
            whiteboard_file = spec.avatar.manifest.get("whiteboard_image")
            avatar_whiteboard_src: str | None = None
            if whiteboard_file:
                fp = spec.avatar.image_dir / whiteboard_file
                if fp.exists():
                    fp_dst = avatar_assets / whiteboard_file
                    if not fp_dst.exists():
                        shutil.copy2(fp, fp_dst)
                    avatar_whiteboard_src = f"assets/avatar/{whiteboard_file}"
            whiteboard_layouts = set(
                spec.avatar.manifest.get(
                    "whiteboard_layouts", ["A", "B", "C", "D"]
                )
            )

            def stage(file_name: str) -> str:
                if file_name not in avatar_image_cache:
                    src = spec.avatar.image_dir / file_name
                    dst = avatar_assets / file_name
                    if src.exists() and not dst.exists():
                        shutil.copy2(src, dst)
                    avatar_image_cache[file_name] = (
                        f"assets/avatar/{file_name}" if dst.exists() else ""
                    )
                return avatar_image_cache[file_name]

            # Stage the blink overlay assets once.
            blink_meta = spec.avatar.manifest["expressions"].get("blink")
            if blink_meta:
                if avatar_split_mode and blink_meta.get("head"):
                    blink_head_src = stage(blink_meta["head"])
                if avatar_split_mode and blink_meta.get("body"):
                    blink_body_src = stage(blink_meta["body"])
                if not avatar_split_mode and blink_meta.get("file"):
                    blink_head_src = stage(blink_meta["file"])

            # Eye-layer sprites (parts_v3 onward). The head images no
            # longer carry the eyes; `eyes_open` rides on top of the head
            # at full opacity and `eyes_closed` flashes during the blink
            # window. Both sprites share the head's transform.
            eyes_open_file = spec.avatar.manifest.get("eyes_open_file")
            eyes_closed_file = spec.avatar.manifest.get("eyes_closed_file")
            if eyes_open_file:
                eyes_open_src = stage(eyes_open_file)
            if eyes_closed_file:
                eyes_closed_src = stage(eyes_closed_file)
            # Mouth sprites (parts_v4). Same idea as eyes — mouth_closed
            # rides as a base overlay and mouth_open flashes during the
            # voice-active windows to fake a lip-sync.
            mouth_open_file = spec.avatar.manifest.get("mouth_open_file")
            mouth_closed_file = spec.avatar.manifest.get("mouth_closed_file")
            if mouth_open_file:
                mouth_open_src = stage(mouth_open_file)
            if mouth_closed_file:
                mouth_closed_src = stage(mouth_closed_file)

            # NOTE: avatar_events_view collects per-utterance expressions
            # for backwards compatibility (other templates / single-image
            # mode). In split mode the template instead consumes
            # `head_events_view` keyed to scene boundaries, so the head
            # only changes when a major heading swaps — not every line.
            for ev in spec.avatar_events:
                expr_meta = spec.avatar.manifest["expressions"].get(ev.expression)
                if not expr_meta:
                    continue
                event_view: dict[str, object] = {
                    "start": round(ev.start, 3),
                    "duration": round(max(0.05, ev.end - ev.start), 3),
                }
                if avatar_split_mode:
                    head_file = expr_meta.get("head")
                    body_file = expr_meta.get("body")
                    if not head_file or not body_file:
                        continue
                    event_view["head_src"] = stage(head_file)
                    event_view["body_src"] = stage(body_file)
                else:
                    file_name = expr_meta.get("file")
                    if not file_name:
                        continue
                    event_view["image_src"] = stage(file_name)
                avatar_events_view.append(event_view)

        # Static body (split mode only): the body is rendered once at the
        # default expression and never moves or swaps. Per the design,
        # only the head changes — and only at scene boundaries.
        default_body_src: str | None = None
        head_events_view: list[dict[str, object]] = []
        if spec.avatar is not None and avatar_split_mode:
            default_expr = spec.avatar.manifest.get("default_expression", "neutral")
            default_meta = spec.avatar.manifest["expressions"].get(default_expr) or {}
            body_file = default_meta.get("body")
            if body_file:
                default_body_src = stage(body_file)

            # Map each scene to ONE head expression: pick the avatar event
            # whose midpoint falls inside the scene; if none, fall back to
            # the default expression.
            for s in spec.scenes:
                mid = (s.start + s.end) / 2.0
                chosen_expr = default_expr
                for ev in spec.avatar_events:
                    if ev.start <= mid < ev.end:
                        chosen_expr = ev.expression
                        break
                expr_meta = spec.avatar.manifest["expressions"].get(chosen_expr) or {}
                head_file = expr_meta.get("head")
                if not head_file:
                    continue
                head_events_view.append(
                    {
                        "start": round(s.start, 3),
                        "duration": round(max(0.05, s.end - s.start), 3),
                        "head_src": stage(head_file),
                    }
                )

            # Close any gaps between consecutive scenes (e.g. an edit_plan
            # whose scene_track isn't perfectly contiguous — sections
            # rarely line up to the millisecond) by extending each event's
            # duration to meet the next one's start. The head is scene-
            # gated (`data-start`/`data-duration`), so an uncovered gap of
            # even a fraction of a second renders as the avatar going
            # headless — always a bug, never a deliberate effect, so we'd
            # rather bridge it than have this depend on the plan's own
            # timing being exact.
            for i in range(len(head_events_view) - 1):
                cur = head_events_view[i]
                nxt_start = head_events_view[i + 1]["start"]
                cur_end = cur["start"] + cur["duration"]
                if nxt_start > cur_end:
                    cur["duration"] = round(nxt_start - cur["start"], 3)

        # Default to empty when no avatar manifest provided whiteboard metadata.
        if "whiteboard_layouts" not in locals():
            whiteboard_layouts = set()
        if "avatar_whiteboard_src" not in locals():
            avatar_whiteboard_src = None

        # `.slide`'s own fixed rect (see composition.html.j2) — the drag
        # handle's starting anchor point in the editor. A human-dragged
        # `content_x`/`content_y` (absolute px, x_locked/y_locked) is
        # converted to a CSS-transform OFFSET from this point here,
        # since the template only knows how to apply a translate, not
        # an absolute position (the slide's layout keeps owning that).
        _slide_left = spec.height * 0.09
        _slide_top = spec.height * 0.12
        _slide_right_edge = spec.width - spec.height * 0.72
        _slide_bottom_edge = spec.height - spec.height * 0.18
        _slide_center_x = int((_slide_left + _slide_right_edge) / 2)
        _slide_center_y = int((_slide_top + _slide_bottom_edge) / 2)
        _slide_width = int(_slide_right_edge - _slide_left)
        _slide_height = int(_slide_bottom_edge - _slide_top)

        scenes_view: list[dict[str, object]] = []
        for i, s in enumerate(spec.scenes):
            broll_rel: str | None = None
            if s.broll is not None and s.broll.exists():
                broll_rel = self._copy_asset(s.broll, assets_dir / "broll", "broll")
                broll_rel = f"assets/broll/{Path(broll_rel).name}"
            slide_view = None
            if s.slide is not None:
                slide_view = {
                    "type": s.slide.type,
                    "data": _wbr_slide_data(s.slide.type, s.slide.data),
                }
            use_whiteboard = (
                avatar_whiteboard_src is not None
                and s.layout in whiteboard_layouts
                and broll_rel is None
            )
            content_dx = 0
            content_dy = 0
            if s.x_locked and s.content_x is not None:
                content_dx = _to_px(s.content_x, spec.width, _slide_center_x) - _slide_center_x
            if s.y_locked and s.content_y is not None:
                content_dy = _to_px(s.content_y, spec.height, _slide_center_y) - _slide_center_y
            scenes_view.append(
                {
                    # NOTE: must match `EditPlan.scene_track`'s actual
                    # attribute name — `_apply_edits` (webapp/
                    # editor_backend.py) splits this id on ":" and does
                    # `getattr(plan, list_name)` to find the list to
                    # patch. A prior "scene:{i}" id silently no-op'd
                    # every scene_track edit (timing included) since
                    # `plan.scene` doesn't exist.
                    "plan_id": f"scene_track:{i}",
                    "start": round(s.start, 3),
                    "duration": round(max(0.05, s.end - s.start), 3),
                    "layout": s.layout,
                    "slide": slide_view,
                    "broll_src": broll_rel,
                    "whiteboard_src": avatar_whiteboard_src if use_whiteboard else None,
                    "content_dx": content_dx, "content_dy": content_dy,
                }
            )

        # Captions default to the fixed bottom-center CSS position (see
        # `.caption-box` in composition.html.j2) — no inline x/y needed.
        # `x_locked`/`y_locked` (set only by the timeline editor, same
        # convention as overlays/stings) override that with an explicit
        # centered-anchor point instead, since a human drag is trusted
        # but an untouched caption should keep the original design.
        _caption_default_x_px = int(spec.width / 2)
        _caption_default_y_px = int(spec.height - spec.height * 0.06 - 45)
        captions_view: list[dict[str, object]] = []
        for i, c in enumerate(spec.captions):
            x_locked = bool(getattr(c, "x_locked", False))
            y_locked = bool(getattr(c, "y_locked", False))
            x_px = (
                _to_px(c.x, spec.width, _caption_default_x_px)
                if x_locked and c.x is not None
                else _caption_default_x_px
            )
            y_px = (
                _to_px(c.y, spec.height, _caption_default_y_px)
                if y_locked and c.y is not None
                else _caption_default_y_px
            )
            # Approximate the on-screen text box so the editor's drag
            # handle actually wraps the caption instead of showing an
            # arbitrary square (captions render center-anchored, so the
            # editor also needs width/height to offset the handle by
            # half in each direction — see editor.js `renderDragHandles`).
            # 62px/char and 75px/line roughly match `.caption-box .caption`
            # (font-size:60px, weight:900, line-height:1.25) for the
            # predominantly-CJK text these captions contain; it doesn't
            # need to be exact, just close enough that the handle reads
            # as "this box" rather than "some unrelated square".
            _lines: list[str] = []
            _cur: list[str] = []
            for r in c.runs:
                if r.text == "\n":
                    _lines.append("".join(_cur))
                    _cur = []
                else:
                    _cur.append(r.text)
            _lines.append("".join(_cur))
            _longest_line = max((len(ln) for ln in _lines), default=1) or 1
            cap_width_px = max(100, int(_longest_line * 62))
            cap_height_px = max(80, int(len(_lines) * 75))
            captions_view.append(
                {
                    "plan_id": f"captions:{i}",
                    "start": round(c.start, 3),
                    "duration": round(max(0.05, c.end - c.start), 3),
                    "runs": [
                        {"text": r.text, "color": _color_to_class(r.color)}
                        for r in c.runs
                    ],
                    "text": "".join(r.text for r in c.runs if r.text != "\n"),
                    "x_locked": x_locked,
                    "y_locked": y_locked,
                    "x_px": x_px,
                    "y_px": y_px,
                    "width_px": cap_width_px,
                    "height_px": cap_height_px,
                }
            )

        # Stings — negations (❌/🚫), affirmations (⭕), insights (💡).
        # All three share the same visual shape (mark + optional label +
        # audio track) but reference different SVGs and SEs.
        from pathlib import Path as _Path
        LIB_ROOT = _Path(__file__).resolve().parent.parent.parent.parent.parent / "assets" / "library"
        # Per-kind: (mark SVG, SE MP3, sticker border color)
        STING_ASSETS = {
            "cross":    (LIB_ROOT / "pictograms" / "cross-mark.svg",     LIB_ROOT / "se" / "buzzer_wrong.mp3",  "#c62828"),
            "prohibit": (LIB_ROOT / "pictograms" / "prohibit.svg",       LIB_ROOT / "se" / "buzzer_wrong.mp3",  "#c62828"),
            "circle":   (LIB_ROOT / "pictograms" / "circle-mark.svg",    LIB_ROOT / "se" / "bell_correct.mp3",  "#2e7d32"),
            "insight":  (LIB_ROOT / "pictograms" / "light-bulb.svg",     LIB_ROOT / "se" / "mystery_chime.mp3", "#f57c00"),
            "mystery":  (LIB_ROOT / "pictograms" / "question-mark.svg",  LIB_ROOT / "se" / "surprise_sting.mp3","#6a1b9a"),
        }
        neg_dir = assets_dir / "stings"
        neg_dir.mkdir(parents=True, exist_ok=True)
        # Copy every asset that exists so any sting kind can reference them
        mark_rels: dict[str, str] = {}
        sound_rels: dict[str, str] = {}
        border_of: dict[str, str] = {}
        for kind, (mark, se, border) in STING_ASSETS.items():
            if mark.exists():
                dst = neg_dir / mark.name
                if not dst.exists():
                    shutil.copy2(mark, dst)
                mark_rels[kind] = f"assets/stings/{mark.name}"
            if se.exists():
                dst = neg_dir / se.name
                if not dst.exists():
                    shutil.copy2(se, dst)
                sound_rels[kind] = f"assets/stings/{se.name}"
            border_of[kind] = border

        whiteboard_left_px = spec.width * WHITEBOARD_LEFT_FRAC
        whiteboard_right_px = spec.width * WHITEBOARD_RIGHT_FRAC
        whiteboard_top_px = spec.height * WHITEBOARD_TOP_FRAC
        whiteboard_bottom_px = spec.height * WHITEBOARD_BOTTOM_FRAC

        def _flatten_stings(events, default_kind, list_name):
            out = []
            for i, n in enumerate(events or []):
                kind = n.get("kind", default_kind)
                mark_url = mark_rels.get(kind)
                if mark_url is None:
                    continue
                at = float(n.get("at", 0.0))
                # Floor the duration — LLM-chosen values were observed as
                # short as ~0.5-0.8s in practice, which reads as a flicker
                # rather than a stamp the viewer can actually register.
                # SKILL.md's own guidance tops out at 1.5s recommended;
                # 1.8s errs slightly past that for legibility rather than
                # trust the plan's number as-is.
                #
                # EXCEPTION: `duration_locked` — set only by the timeline
                # editor (see webapp/static/editor.js `applyTimeEdit`) when
                # a human has deliberately dragged this element's clip
                # shorter. Same x_locked/y_locked trust model as position:
                # an LLM guess gets floored, a human's own choice doesn't
                # (this was silently overriding shortened durations on
                # every rebuild, making the edit look like it "didn't
                # take").
                if n.get("duration_locked"):
                    duration = max(0.05, float(n.get("duration", 1.2)))
                else:
                    duration = max(float(n.get("duration", 1.2)), 1.8)
                y_str = n.get("y", "35%")
                size_str = n.get("size", "18%")
                size_px = _to_px(size_str, spec.width, int(spec.width * 0.18))
                # Horizontal position is NOT taken from the plan's `x` —
                # same reasoning as overlays (see WHITEBOARD_* constants
                # above): the LLM has no way to know the whiteboard's
                # actual pixel rect, so its guesses land off-center.
                # Reported directly: negation/insight marks were showing
                # right-of-center instead of centered on the board.
                #
                # EXCEPTION: `x_locked` — set only by the timeline editor
                # (see webapp/editor_backend.py) when a human has dragged
                # this element to a specific spot. A human placement is
                # trusted; an LLM guess is not.
                if n.get("x_locked") and n.get("x") is not None:
                    x_px = _to_px(n.get("x"), spec.width, int(spec.width * 0.35))
                else:
                    x_px = int((whiteboard_left_px + whiteboard_right_px) / 2 - size_px / 2)
                y_px = _to_px(y_str, spec.height, int(spec.height * 0.35))
                # y still comes from the plan (vertical placement varies
                # meaningfully by context) but stays clamped into the
                # whiteboard rectangle so it can never render off the
                # board no matter what the plan asked for. `size_px *
                # 1.3` budgets extra height for the negation-label variant
                # (icon + word pill stacked below it), taller than the
                # icon alone. A locked y is trusted verbatim (still
                # clamped — a human drag should never be able to push an
                # element off the whiteboard either).
                y_px = int(max(whiteboard_top_px, min(y_px, whiteboard_bottom_px - size_px * 1.3)))
                out.append({
                    "plan_id": f"{list_name}:{i}",
                    "at": round(at, 3),
                    "duration": round(duration, 3),
                    "mark_src": mark_url,
                    "x_px": x_px,
                    "y_px": y_px,
                    "size_px": size_px,
                    "label": n.get("label"),
                    "border_color": border_of.get(kind, "#c62828"),
                    "sound": bool(n.get("sound", True)) and sound_rels.get(kind) is not None,
                    "sound_src": sound_rels.get(kind),
                })
            return out

        negations_view = (
            _flatten_stings(getattr(spec, "negations", []), "cross", "negations")
            + _flatten_stings(getattr(spec, "affirmations", []), "circle", "affirmations")
            + _flatten_stings(getattr(spec, "insights", []), "insight", "insights")
            + _flatten_stings(getattr(spec, "surprises", []), "mystery", "surprises")
        )

        # ── Persistent BGM ──────────────────────────────────────
        # Copy the ambient pad and expose it as `bgm_src` for the
        # template's <audio data-track-index=11> element. If bgm=False
        # the template block is skipped so there's no BGM track.
        bgm_src: str | None = None
        bgm_flag = getattr(spec, "bgm", True)
        if bgm_flag:
            # Allow bgm to be an explicit path override
            bgm_source_path = LIB_ROOT / "se" / "bgm_ambient.mp3"
            if isinstance(bgm_flag, str):
                override = _Path(bgm_flag)
                if override.exists():
                    bgm_source_path = override
            if bgm_source_path.exists():
                bgm_dst = neg_dir / bgm_source_path.name
                if not bgm_dst.exists():
                    shutil.copy2(bgm_source_path, bgm_dst)
                bgm_src = f"assets/stings/{bgm_source_path.name}"

        # Overlays: copy each bundled asset into assets/overlays/ and expose
        # a normalised view (start, end, url, position, animation).
        # Positions given as percentages are converted to pixels against
        # the composition width/height so #root's positioning quirks
        # can't shift them.  `_to_px` is shared with the negation block
        # above so we don't re-declare it here.
        overlays_dir = assets_dir / "overlays"
        overlays_dir.mkdir(parents=True, exist_ok=True)
        overlays_view: list[dict[str, object]] = []
        for i, o in enumerate(getattr(spec, "overlays", []) or []):
            src_path = Path(o.src)
            if not src_path.exists():
                continue
            rel = self._copy_asset(src_path, overlays_dir, "overlay")
            pos = dict(o.position or {})
            size_px = _to_px(pos.get("size"), spec.width, int(spec.width * 0.18))
            # Horizontal position is NOT taken from the plan's `x` — the
            # LLM has no way to know the whiteboard's actual pixel rect,
            # so its x guesses drift off-center (e.g. x:30% + size:35%
            # centers at 47.5%, well right of the whiteboard's true
            # center at ~32.5%), crowding the overlay against the avatar.
            # The whiteboard's rectangle IS known exactly on this side
            # (same constants as `.whiteboard-image`), so horizontal
            # centering is computed deterministically instead of trusted
            # to the plan — UNLESS a human placed it via the timeline
            # editor (`x_locked`, see webapp/editor_backend.py), in which
            # case that placement is trusted verbatim.
            if pos.get("x_locked") and pos.get("x") is not None:
                x_px = _to_px(pos.get("x"), spec.width, int(spec.width * 0.10))
            else:
                whiteboard_center_px = spec.width * (WHITEBOARD_LEFT_FRAC + WHITEBOARD_RIGHT_FRAC) / 2
                x_px = int(whiteboard_center_px - size_px / 2)
            # y was already plan-authoritative before the editor existed
            # (only x drifted enough to need centering) — no lock needed.
            y_px = _to_px(pos.get("y"), spec.height, int(spec.height * 0.22))
            # Optional text label rendered as a pill under the
            # illustration. Pulled from either `position.caption` (per
            # the OverlayEvent's freeform position dict) or `o.caption`
            # if the event's dataclass carries it directly.
            caption = None
            if isinstance(o.position, dict):
                caption = o.position.get("caption")
            if not caption:
                caption = getattr(o, "caption", None)
            # The caption pill centers on the overlay group's horizontal
            # midpoint and grows with text length — with no cap it can
            # overflow the whiteboard on whichever side has less room
            # (the LLM picks x/size per-overlay, so that margin varies
            # every time). Clamp its width so BOTH edges stay inside the
            # whiteboard rectangle regardless of where this overlay sits.
            group_center_px = x_px + size_px / 2
            whiteboard_left_px = spec.width * WHITEBOARD_LEFT_FRAC
            whiteboard_right_px = spec.width * WHITEBOARD_RIGHT_FRAC
            caption_max_px = int(2 * max(
                60,  # floor so a badly-placed overlay still shows *something*
                min(
                    group_center_px - whiteboard_left_px,
                    whiteboard_right_px - group_center_px,
                ),
            ))
            overlays_view.append(
                {
                    "plan_id": f"overlays:{i}",
                    "start": round(float(o.start), 3),
                    "end": round(float(o.end), 3),
                    "src": f"assets/overlays/{Path(rel).name}",
                    "x_px": x_px,
                    "y_px": y_px,
                    "caption_max_px": caption_max_px,
                    "size_px": size_px,
                    "animation": o.animation or "fade",
                    "caption": caption,
                }
            )

        # `.avatar-slot`'s own fixed rect (see composition.html.j2) — the
        # drag handle's starting anchor point in the editor, and the
        # basis for converting a human-dragged absolute position into
        # the CSS-transform offset `.avatar-anchor` actually applies.
        _avatar_width = int(spec.height * 0.948)
        _avatar_left = int(spec.width + spec.height * 0.18 - spec.height * 0.948)
        _avatar_top = int(spec.height + spec.height * 0.05 - spec.height * 0.948)
        _avatar_center_x = _avatar_left + _avatar_width // 2
        _avatar_center_y = _avatar_top + _avatar_width // 2
        avatar_dx = 0
        avatar_dy = 0
        if spec.avatar_x_locked and spec.avatar_x is not None:
            avatar_dx = _to_px(spec.avatar_x, spec.width, _avatar_center_x) - _avatar_center_x
        if spec.avatar_y_locked and spec.avatar_y is not None:
            avatar_dy = _to_px(spec.avatar_y, spec.height, _avatar_center_y) - _avatar_center_y

        html = self._template.render(
            duration=round(spec.duration_seconds, 3),
            width=spec.width,
            height=spec.height,
            background_color=spec.background_color,
            audio_src=f"assets/{Path(audio_rel).name}",
            scenes=scenes_view,
            avatar_events=avatar_events_view,
            avatar_split_mode=avatar_split_mode,
            avatar_dx=avatar_dx,
            avatar_dy=avatar_dy,
            avatar_background_src=avatar_background_src,
            blink_head_src=blink_head_src,
            blink_body_src=blink_body_src,
            default_body_src=default_body_src,
            head_events=head_events_view,
            eyes_open_src=eyes_open_src,
            eyes_closed_src=eyes_closed_src,
            mouth_open_src=mouth_open_src,
            mouth_closed_src=mouth_closed_src,
            avatar_canvas_mode=(
                spec.avatar.manifest.get("avatar_canvas_mode")
                if spec.avatar else None
            ),
            voice_active_ranges=[
                {"start": round(s, 3), "duration": round(max(0.05, e - s), 3)}
                for s, e in getattr(spec, "voice_active_ranges", [])
            ],
            # Complement of voice_active_ranges: the silence windows
            # where the closed mouth should show. Between and around
            # each voice range, up to `duration`. Prevents the closed
            # mouth from bleeding under the open mouth during talk.
            mouth_rest_ranges=_complement_ranges(
                getattr(spec, "voice_active_ranges", []),
                spec.duration_seconds,
            ),
            captions=captions_view,
            overlays=overlays_view,
            video_title=getattr(spec, "video_title", None),
            sections=_normalize_sections(getattr(spec, "sections", []) or []),
            negations=negations_view,
            bgm_src=bgm_src,
        )
        (composition_dir / "index.html").write_text(html, encoding="utf-8")

        # Minimal HyperFrames project manifest.
        (composition_dir / "hyperframes.json").write_text(
            json.dumps(
                {
                    "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
                    "paths": {
                        "blocks": ".",
                        "components": ".",
                        "assets": "assets",
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        (composition_dir / "meta.json").write_text(
            json.dumps({"width": spec.width, "height": spec.height, "fps": spec.fps}),
            encoding="utf-8",
        )
        (composition_dir / "package.json").write_text(
            json.dumps(
                {
                    "name": "video-style-kit-composition",
                    "private": True,
                    "type": "module",
                    "scripts": {
                        "render": "npx --yes hyperframes render",
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Sidecar for the timeline editor (webapp): every element it can
        # show/drag, keyed by the same `plan_id` values threaded into the
        # template above (`data-plan-id`). The editor reads this instead
        # of re-deriving pixel positions itself. `emphasis` isn't listed
        # here — it never reaches this backend (it's folded into caption
        # run colors upstream in `_captions_from_plan`) and has no pixel
        # position anyway; the editor reads it straight from
        # edit_plan.json's own `emphasis` list.
        edit_meta = {
            "duration_seconds": round(spec.duration_seconds, 3),
            "width": spec.width,
            "height": spec.height,
            "fps": spec.fps,
            "elements": (
                [
                    {
                        "id": s["plan_id"], "track": "scene_track",
                        "start": s["start"], "end": round(s["start"] + s["duration"], 3),
                        "label": f"layout {s['layout']}" + (f" · {s['slide']['type']}" if s["slide"] else ""),
                        **(
                            {
                                "x_px": _slide_center_x + int(s.get("content_dx", 0)),
                                "y_px": _slide_center_y + int(s.get("content_dy", 0)),
                                "width_px": _slide_width,
                                "height_px": _slide_height,
                                "anchor": "center",
                            }
                            if s["slide"] else {}
                        ),
                        "editable_fields": ["start", "end"] + (["x", "y"] if s["slide"] else []),
                    }
                    for s in scenes_view
                ] + [
                    {
                        "id": o["plan_id"], "track": "overlays",
                        "start": o["start"], "end": o["end"],
                        "x_px": o["x_px"], "y_px": o["y_px"], "size_px": o["size_px"],
                        "label": o["caption"] or o["src"].rsplit("/", 1)[-1],
                        "editable_fields": ["start", "end", "x", "y", "size"],
                    }
                    for o in overlays_view
                ] + [
                    {
                        "id": n["plan_id"], "track": n["plan_id"].split(":")[0],
                        "start": n["at"], "end": round(n["at"] + n["duration"], 3),
                        "x_px": n["x_px"], "y_px": n["y_px"], "size_px": n["size_px"],
                        "label": n["label"],
                        "editable_fields": ["at", "duration", "x", "y"],
                    }
                    for n in negations_view
                ] + [
                    {
                        "id": c["plan_id"], "track": "captions",
                        "start": c["start"], "end": round(c["start"] + c["duration"], 3),
                        "x_px": c["x_px"], "y_px": c["y_px"],
                        "width_px": c["width_px"], "height_px": c["height_px"],
                        "anchor": "center",
                        "label": c["text"], "text": c["text"],
                        "editable_fields": ["start", "end", "x", "y", "text"],
                    }
                    for c in captions_view
                ] + (
                    [
                        {
                            "id": "avatar", "track": "avatar",
                            "start": 0.0, "end": round(spec.duration_seconds, 3),
                            "x_px": _avatar_center_x + avatar_dx,
                            "y_px": _avatar_center_y + avatar_dy,
                            "width_px": _avatar_width, "height_px": _avatar_width,
                            "anchor": "center",
                            "label": "アバター",
                            "editable_fields": ["x", "y"],
                        }
                    ]
                    if spec.avatar is not None else []
                )
            ),
        }
        (composition_dir / "edit_meta.json").write_text(
            json.dumps(edit_meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        return composition_dir

    def render(
        self,
        spec: RenderSpec,
        out_path: Path,
        work_dir: Path,
    ) -> RenderResult:
        composition_dir = self.build_composition(spec, work_dir)

        renders_dir = composition_dir / "renders"
        renders_dir.mkdir(exist_ok=True)
        cmd = [
            "npx",
            "--yes",
            "hyperframes",
            "render",
            "--output",
            str(out_path),
            "--width",
            str(spec.width),
            "--height",
            str(spec.height),
            "--fps",
            str(spec.fps),
        ]
        result = subprocess.run(
            cmd, cwd=composition_dir, capture_output=True, text=True
        )
        if result.returncode != 0:
            # If --output isn't supported by this hyperframes version, retry
            # without it and grab whatever ended up in ./renders/.
            cmd_fallback = ["npx", "--yes", "hyperframes", "render"]
            result = subprocess.run(
                cmd_fallback, cwd=composition_dir, capture_output=True, text=True
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"hyperframes render failed:\n{result.stderr.strip()}"
                )
            mp4s = sorted((composition_dir / "renders").glob("*.mp4"))
            if not mp4s:
                raise RuntimeError("hyperframes render produced no output mp4")
            shutil.copy2(mp4s[-1], out_path)

        notes: list[str] = []
        if result.stderr.strip():
            notes.append(result.stderr.strip().splitlines()[-1])
        return RenderResult(
            output_path=out_path,
            duration_seconds=spec.duration_seconds,
            backend=self.backend_name,
            notes=notes,
        )

    @staticmethod
    def _copy_asset(src: Path, target_dir: Path, kind: str) -> str:
        """Copy an asset under target_dir and return its filename only.

        Staleness used to be judged purely by file SIZE — but a freshly
        regenerated file (e.g. `_mix_bgm`'s per-build audio_with_bgm.m4a)
        can easily land on the exact same byte size as a previous,
        possibly-corrupted build of the same duration/bitrate, in which
        case the size check falsely called them "identical" and kept
        serving the stale/broken cached copy forever, even though a
        good new source file was sitting right next to it. mtime is a
        cheap, reliable stand-in here: `shutil.copy2` preserves the
        source's mtime onto the copy, so a copy is only skipped when the
        destination is provably NOT older than the current source.
        """
        target_dir.mkdir(parents=True, exist_ok=True)
        dst = target_dir / src.name
        if not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime:
            shutil.copy2(src, dst)
        return str(dst.name)


def _complement_ranges(
    voice_ranges: list, total_duration: float
) -> list[dict]:
    """Return the silence windows between/around voice_active ranges.

    The mouth_closed sprite should only render inside these gaps —
    inside voice_active windows the mouth_open sprite flashes and
    any leftover closed-mouth pixels look like a doubled mouth.
    """
    out: list[dict] = []
    prev_end = 0.0
    ranges = sorted(voice_ranges)
    for s, e in ranges:
        s = float(s); e = float(e)
        if s > prev_end + 0.02:
            out.append({
                "start": round(prev_end, 3),
                "duration": round(s - prev_end, 3),
            })
        prev_end = max(prev_end, e)
    if prev_end < total_duration - 0.02:
        out.append({
            "start": round(prev_end, 3),
            "duration": round(total_duration - prev_end, 3),
        })
    return out


def _normalize_sections(sections: list[dict]) -> list[dict]:
    """Return a shallow copy of `sections` with a `tag` filled in when
    the plan didn't provide one. Sections without a `title` are dropped
    so the top-right banner never shows blanks. The tag defaults are
    the same visual language as the reference channel:
    「はじめに」 for the opening section, 「解説①/②/③...」 for the rest,
    and 「まとめ」 for the last."""
    circled = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"]
    kept = [s for s in sections if s.get("title")]
    n = len(kept)
    out: list[dict] = []
    for i, s in enumerate(kept):
        tag = s.get("tag")
        if not tag:
            if i == 0:
                tag = "はじめに"
            elif i == n - 1 and n > 2:
                tag = "まとめ"
            else:
                idx = i - 1  # ① for the first "解説"
                mark = circled[idx] if idx < len(circled) else f"({idx + 1})"
                tag = f"解説{mark}"
        out.append({
            "start": float(s["start"]),
            "end": float(s["end"]),
            "title": s["title"],
            "tag": tag,
        })
    return out


def _layout_at(spec: RenderSpec, t: float) -> str:
    """Find the scene's layout active at time `t`."""
    for s in spec.scenes:
        if s.start <= t < s.end:
            return s.layout
    return spec.scenes[-1].layout if spec.scenes else "B"


def _wbr_slide_data(slide_type: str, data: dict) -> dict:
    """Return a copy of `data` with text fields rewritten to include
    zero-width-space line-break opportunities after Japanese particles.
    See `text_break.insert_break_opportunities` for the rules."""
    out = dict(data)
    text_fields_by_type = {
        "title": ("main", "sub"),
        "number": ("caption",),
        "bullet": ("heading", "items"),
        "quote": ("text", "attribution"),
    }
    for field in text_fields_by_type.get(slide_type, ()):
        val = out.get(field)
        if isinstance(val, str):
            out[field] = insert_break_opportunities(val)
        elif isinstance(val, list):
            out[field] = [
                insert_break_opportunities(v) if isinstance(v, str) else v
                for v in val
            ]
    return out


def _manifest_has_split(manifest: dict) -> bool:
    """True when every expression in the manifest declares both `head` and
    `body` files. Falls back to the single-image / clip-path mode otherwise."""
    expressions = manifest.get("expressions", {})
    if not expressions:
        return False
    for _, meta in expressions.items():
        if not isinstance(meta, dict):
            return False
        if not meta.get("head") or not meta.get("body"):
            return False
    return True
