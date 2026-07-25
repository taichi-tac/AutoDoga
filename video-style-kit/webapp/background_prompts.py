"""Background + whiteboard prompt generator for the explainer-video room.

The composition uses two independent assets:
  - `background.png`  — room only (opaque), avatar stands here
  - `whiteboard.png`  — the whiteboard graphic ALONE on a transparent
                         background, no room around it

The whiteboard is no longer baked into the room image. An image model
asked to draw "a room, and also a board at exactly x=40..1210" only
ever gets *close* — good enough to look plausible, never pixel-exact,
which is why the board kept drifting a few percent left/right/up/down
between generations. Placement now happens in CSS instead: the
renderer composites `whiteboard.png` as its own layer at a fixed
position/size, so drift is impossible regardless of what the model
draws inside the PNG. Generating it as its own transparent asset also
frees the model from having to reproduce the room around it, which
makes the board itself sharper and more consistent.
"""

from __future__ import annotations

from dataclasses import dataclass


DEFAULT_STYLE = (
    "flat vector illustration, warm pastel palette, soft ambient light, "
    "detailed but uncluttered, no text, no watermark, no people, "
    "no signage, no logos"
)

DEFAULT_WHITEBOARD_STYLE = (
    "Rounded corners (~3% of the canvas radius). Thick lavender/mauve "
    "border (RGB near 195,195,220). Soft drop shadow beneath and to the "
    "right, as if leaning slightly off the wall. Board face: off-white "
    "(RGB near 253,253,250) with a very subtle paper grain — NO text, "
    "NO drawings, NO writing, just a large empty writing surface."
)


@dataclass(frozen=True)
class BackgroundPrompts:
    room: str
    whiteboard: str

    def as_dict(self) -> dict[str, str]:
        return {
            "background.png": self.room,
            "whiteboard.png": self.whiteboard,
        }


def make_background_prompts(
    scene_description: str,
    style: str | None = None,
    whiteboard_style: str | None = None,
) -> BackgroundPrompts:
    """Build the room prompt and the standalone whiteboard prompt.

    scene_description
        Free-form room description, e.g. "cozy Japanese café with
        wooden shelves and hanging plants". Include the mood and 2-3
        key props.
    style
        Optional style override. Defaults to a flat pastel look tuned
        for the explainer format.
    whiteboard_style
        Optional look for the whiteboard itself — defaults to a
        rounded-corner lavender-framed board so it reads as a slide
        surface rather than a plain rectangle.
    """
    desc = scene_description.strip()
    style_str = (style or DEFAULT_STYLE).strip()
    whiteboard_style_str = (whiteboard_style or DEFAULT_WHITEBOARD_STYLE).strip()

    room_prompt = f"""\
ROOM ONLY — the base background layer. No whiteboard in this image;
that is a separate asset composited on top later by the video tool.

SCENE:
{desc}

STYLE:
{style_str}

COMPOSITION:
Leave the LEFT ~60% of the canvas visually calm (soft wall / uncluttered
decor) — a whiteboard graphic will be overlaid there later by the video
tool, so avoid props that would visually clash if partially covered.
The RIGHT ~35% (x ≈ 1250-1920) is where an avatar will stand later —
one or two calm props (a plant, a shelf, a window) are fine there, but
keep the area readable.

CANVAS: EXACTLY 1920×1080 pixels landscape (16:9).
CAMERA: eye level, straight-on horizontal.
DO NOT include: people, animals, text, letters, numbers, signage,
brand logos, watermarks, borders, UI elements, or any whiteboard/frame.
"""

    whiteboard_prompt = f"""\
A SINGLE WHITEBOARD GRAPHIC — the whiteboard ALONE, nothing else.
This is a standalone UI asset, not a room scene. Do NOT draw a wall,
floor, furniture, or any room context — only the whiteboard shape.

TRANSPARENT BACKGROUND. Every pixel outside the whiteboard's own
silhouette (and its drop shadow) must be fully transparent alpha, so
the video tool can lay this PNG on top of any room image.

THE WHITEBOARD FILLS THE CANVAS EDGE-TO-EDGE:
Draw the whiteboard as large as possible, centered, touching (or
nearly touching) all four canvas edges — leave only the small margin
needed for its own drop shadow to render fully. Do not draw it small
and floating in empty space; the video tool crops/scales this asset
to an exact rectangle, so whitespace around the board wastes canvas
and shrinks the visible board.

WHITEBOARD STYLE:
{whiteboard_style_str}

DO NOT include: people, animals, text, letters, numbers, signage,
brand logos, watermarks, room background, walls, floors, or furniture.
"""

    return BackgroundPrompts(
        room=room_prompt.strip(),
        whiteboard=whiteboard_prompt.strip(),
    )
