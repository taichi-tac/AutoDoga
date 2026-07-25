"""Character prompt generator for GPT-Image / DALL-E / etc.

Users who fork this Skill for internal distribution need a character on
the right side of the composition (see SKILL.md「配布時の準備」 for the
6-image layout the renderer expects). This module produces a set of
carefully-worded prompts the user can paste into an image generator so
the 6 assets stay visually consistent.

The 6 output layers (all 1024×1024, transparent PNG):
  1. `head_base.png`   — full head with NO eyes, NO mouth
  2. `eyes_open.png`   — ONLY the eyes sprite (transparent bg, no head)
  3. `eyes_closed.png` — ONLY the closed-eye sprite
  4. `mouth_open.png`  — ONLY the open-mouth sprite
  5. `mouth_closed.png`— ONLY the closed-mouth sprite (subtle smile)
  6. `body.png`        — body only (from neck down)

The pipeline composites these as layers:
  head_base + (eyes_open OR eyes_closed) + (mouth_open OR mouth_closed)
so the eye/mouth sprites MUST be positioned pixel-perfectly to land on
the empty eye/mouth areas of head_base.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


DEFAULT_STYLE = (
    "chibi/kawaii character illustration, "
    "flat vector art with thick clean outlines, "
    "pastel color palette, subtle soft shadows, "
    "friendly expression, cute anime mascot style"
)

# Shared boilerplate every prompt gets — locks the invariants that must
# not drift between images (canvas size, orientation, transparent bg,
# framing, character identity).
_SHARED_LOCK = """
IMPORTANT — every image in this set MUST look like the SAME character
(identical proportions, colors, outfit, and accessories). Draw:

- Square 1024×1024 canvas
- Transparent PNG background (no scene, no floor, no shadow ground)
- Character centered, facing the viewer straight-on (no 3/4 angle)
- Consistent lighting (soft top-front, no harsh shadows)
- Consistent line weight and rendering style across all 6 images
- No text, no watermark, no UI, no border
"""


@dataclass(frozen=True)
class CharacterPrompts:
    """The 6 prompts, ordered to match the file names above.

    This is the ferret-generation-era shape: no master prompt, no
    reference-first workflow — just 6 self-contained prompts the user
    pastes into Codex sequentially in a single session. That single-
    session context is what keeps the style consistent across all
    layers; the master-prompt approach we tried later actually made
    drift worse because Codex read it as an instruction to spawn
    fresh independent generations.
    """
    head_base: str
    eyes_open: str
    eyes_closed: str
    mouth_open: str
    mouth_closed: str
    body: str

    def as_dict(self) -> dict[str, str]:
        return {
            "head_base.png":    self.head_base,
            "eyes_open.png":    self.eyes_open,
            "eyes_closed.png":  self.eyes_closed,
            "mouth_open.png":   self.mouth_open,
            "mouth_closed.png": self.mouth_closed,
            "body.png":         self.body,
        }

    def as_markdown(self) -> str:
        """`.md` document that is meant to be pasted WHOLE into Codex
        (or Cursor Agent, Sora Agent, etc). The header explicitly asks
        the agent to iterate through the 6 sections in the same
        session so it maintains visual identity across generations —
        this is the flow that produced the working ferret set.
        """
        parts: list[str] = [
            "# キャラクター作成 — Codex / Sora Agent 一括生成用プロンプト\n",
            "**エージェントへの指示**: この Markdown を丸ごと 1 メッセージで受け取り、",
            "以下 6 セクション (`## head_base.png` 〜 `## body.png`) を **同じセッション内で** ",
            "順に画像生成し、それぞれを指定のファイル名で保存してください。",
            "同じセッションで連続生成することで、モデルが前の画像を参照し",
            "**6 枚のスタイル・比率・パレットが揃います**。",
            "セッションを分けて 1 枚ずつ生成しないでください (別キャラになります)。\n",
            "生成後は `avatar/parts_<キャラ名>/` にこの 6 つのファイル名で保存すれば、",
            "webapp のアップロード欄から `manifest.json` が自動生成されます。\n",
            "---\n",
        ]
        for filename, prompt in self.as_dict().items():
            parts.append(f"## {filename}\n")
            parts.append("```")
            parts.append(prompt.strip())
            parts.append("```\n")
        return "\n".join(parts)


def make_prompts(
    description: str,
    style: str | None = None,
    extra_notes: str | None = None,
) -> CharacterPrompts:
    """Generate the 6 prompts.

    Parameters
    ----------
    description
        Free-form character description ("a chubby seal wearing a white
        beret and bow tie", "friendly small dog with red bandana", …).
        Include species/type, notable clothing, colors, accessories.
    style
        Optional style override. Defaults to a kawaii/chibi flat vector
        style tuned for the explainer-video composition.
    extra_notes
        Optional additional constraints ("keep the beret always visible",
        "no visible feet", …) appended to every prompt.

    Returns
    -------
    CharacterPrompts
        Six prompt strings ready to paste one-by-one into an image
        generator.
    """
    desc = description.strip()
    style_str = (style or DEFAULT_STYLE).strip()
    extras = ("\n" + extra_notes.strip()) if extra_notes else ""

    def build(header: str, focus: str) -> str:
        return f"""{header}

CHARACTER (must be identical to the other images in this set):
{desc}

STYLE:
{style_str}

FOCUS FOR THIS IMAGE:
{focus}
{_SHARED_LOCK}{extras}
""".strip()

    # Extra warning appended to sprite-only prompts (images 2–5). Image
    # models default to "complete the character" so we have to hammer
    # the point that everything except the sprite is transparent.
    sprite_warning = (
        "\n\nCRITICAL — this is NOT a portrait. Do NOT draw the head, "
        "face outline, ears, hair, hat, cheeks, or any other body part. "
        "The rest of the canvas is FULLY TRANSPARENT. The image is a "
        "compositing sprite that will be layered on top of head_base.png. "
        "If you draw anything besides the specified feature, the layer "
        "will occlude the base head and the character will break."
    )

    # Warning for head_base — the character description says "standing
    # upright" so the model wants to draw the full body. We have to say
    # explicitly "cut off at the neck, no body below".
    head_only_warning = (
        "\n\nCRITICAL — draw ONLY the head. Do NOT draw the neck stump, "
        "shoulders, chest, arms, legs, tail, or any body part below the "
        "chin/jaw. The image ends at the bottom of the chin. The rest "
        "of the canvas below is FULLY TRANSPARENT. Ignore any part of "
        "the character description that mentions posture, body shape, "
        "or clothing below the neck — that goes in a separate image."
    )

    # Warning for body — the character description mentions the face so
    # the model wants to draw a whole character. We tell it: crop the
    # head off cleanly, but leave a natural rounded neck. Arms MAY be
    # raised for gesturing poses (presenter, waving, etc.) — just keep
    # them off the vertical strip where the head sits.
    body_only_warning = (
        "\n\nCRITICAL — draw ONLY the body from the neck-and-below. Do NOT "
        "draw the head, face, ears, hair, hat, eyes, mouth, or any part "
        "of the head. The neck itself IS part of this image — a short "
        "rounded stub sticking up from the shoulders so the head sits "
        "on it naturally (NOT a flat cut). Above the neck-top is FULLY "
        "TRANSPARENT. Follow the arm pose from the character description; "
        "just keep hands OUT of the vertical strip where the head sits "
        "(canvas x ≈ 350–650, y ≈ 0–450). Palms out to the sides at "
        "shoulder / chest level is a great presenter pose."
    )

    return CharacterPrompts(
        head_base=build(
            "FULL head ONLY, fully featured (nose included) — blank ONLY "
            "in the eye/mouth regions (no eyes, no eyebrows, no mouth).",
            "Draw the character's head from the top of the head down to "
            "the bottom of the chin/jaw only. Include face outline, "
            "cheeks, ears, hair, hat, head-level accessories rendered "
            "normally.\n\n"
            "**CRITICAL — the face MUST be completely blank ONLY in the "
            "eye and mouth regions** (those two regions get swapped by "
            "separate sprite layers later — everything else on the face "
            "is static and MUST be drawn normally here). DO NOT draw:\n"
            "  • Eye dots, eye markers, eye position hints, small "
            "circles where eyes should go\n"
            "  • Eyebrows or eyebrow arcs\n"
            "  • Mouth line, smile line, lip line\n"
            "  • Freckles or dots on the cheeks (some hippos have these — omit them here)\n\n"
            "The eye area and the mouth area MUST be perfectly smooth, "
            "unmarked skin/fur, in the same base color as the surrounding "
            "face. The eye/mouth sprites in the following images will "
            "fill those two regions only; if you pre-draw anything there "
            "it stacks on top and looks doubled.\n\n"
            "**DO draw the nose normally** — a nose is NOT a swapped "
            "sprite, it never animates, so it belongs here just like any "
            "other static feature (whiskers, snout, freckles elsewhere on "
            "the face, etc. — draw whatever the character normally has "
            "EXCEPT inside the eye/mouth regions). A head with no nose at "
            "all looks flat and wrong — this is a blank EYE/MOUTH zone on "
            "an otherwise fully-featured head, not a featureless mannequin.\n\n"
            "Cut cleanly at the neck — NO neck stump visible, NO "
            "shoulders, NO body, NO arms, NO clothing below the neck. "
            "Keep the head centered horizontally in the canvas."
            + head_only_warning,
        ),
        eyes_open=build(
            "OPEN-EYES sprite ONLY — 2 eyeballs. NO EYEBROWS.",
            "Draw ONLY the OPEN eyes as a floating sprite on a fully "
            "TRANSPARENT background. Both eyes (left + right) at the "
            "EXACT SAME pixel spot where the eyes belong on head_base.png. "
            "**NO EYEBROWS**, no eyebrow arcs, no strokes above the "
            "eyes — head_base already has any eyebrow lines needed. If "
            "you add eyebrows here they will double up with head_base's "
            "and look monstrous. Just the 2 eyeballs, nothing else."
            + sprite_warning,
        ),
        eyes_closed=build(
            "CLOSED-EYES sprite ONLY (blink arcs). NO EYEBROWS.",
            "Draw ONLY the CLOSED eyes as a floating sprite on a fully "
            "TRANSPARENT background. Both closed eyes rendered as soft "
            "gentle arcs (happy blink, not sad, not sleeping), at the "
            "EXACT SAME pixel spot, spacing, and size as eyes_open so "
            "cross-fading between them reads as a natural blink. "
            "**NO EYEBROWS**, no strokes above the arcs — otherwise the "
            "blink pose gets doubled eyebrows when stacked on head_base."
            + sprite_warning,
        ),
        mouth_open=build(
            "OPEN-MOUTH sprite ONLY — nothing else on the canvas.",
            "Draw ONLY the OPEN mouth as a floating sprite on a fully "
            "TRANSPARENT background. The mouth should be in a natural "
            "mid-word talking shape (not surprised, not shouting). Show "
            "the inside of the mouth minimally (tongue/teeth OK if the "
            "style calls for it). Position at the EXACT SAME pixel spot "
            "where the mouth belongs on head_base.png. No head, no face, "
            "no cheeks, no chin, no anything else — just the mouth "
            "sprite alone."
            + sprite_warning,
        ),
        mouth_closed=build(
            "CLOSED-MOUTH sprite ONLY (subtle smile) — nothing else.",
            "Draw ONLY the CLOSED mouth as a floating sprite on a fully "
            "TRANSPARENT background. A subtle friendly smile — a gentle "
            "curve, not a wide grin. Positioned at the EXACT SAME pixel "
            "location, size, and style as image 4 (mouth_open) so the "
            "two cross-fade as one mouth opening and closing. No head, "
            "no face outline, no chin, no cheeks — sprite only."
            + sprite_warning,
        ),
        body=build(
            "Body ONLY — short rounded neck (NOT flat), pose per character description.",
            "Show ONLY the body from the neck down. Two things matter:\n\n"
            "**(A) Neck shape**: Draw the character's natural neck as a "
            "**short cylindrical / rounded dome sticking up** from the "
            "shoulders (roughly 30–60 pixels tall). It tapers slightly "
            "wider at the base and rounds off at the top — NOT a flat "
            "horizontal cut, NOT a sharp V, just a small natural neck. "
            "The head image will sit on top of this rounded neck so the "
            "join looks organic; a flat cut makes the head look like it's "
            "floating.\n\n"
            "**(B) Arm pose**: Follow the pose described in the CHARACTER "
            "section above (e.g. 'presenting with palms up', 'arms bent "
            "at the elbows', 'hands on hips', etc.). If no pose is "
            "specified, default to arms relaxed at the sides. Whatever "
            "the pose, **hands and forearms MUST stay in the horizontal "
            "space to the LEFT and RIGHT of where the head sits** — do "
            "NOT let hands overlap the head zone (the vertical strip of "
            "canvas roughly 350–650px wide at the top). A gesturing "
            "presenter pose with palms spread out to the sides at "
            "shoulder / chest height is fine. Hands raised UP so they "
            "cover where the face is is NOT fine.\n\n"
            "Include outfit, accessories, hands, feet, tail — everything "
            "below the neck. Standing front-facing, feet planted. Same "
            "character identity, same proportions, same style, same "
            "palette as the head images. If a neckerchief / bandana / "
            "collar is part of the character, draw it around the neck to "
            "anchor the head-body join."
            + body_only_warning,
        ),
    )
