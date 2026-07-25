"""Normalize uploaded avatar layers to the parts_v4 canvas convention.

The renderer's CSS assumes every layer is a 1024×1024 transparent PNG
where the CONTENT sits at a canonical position:

    head_base : alpha spans y≈9–459   (top half),  centered at x=512
    body      : alpha spans y≈408–990 (bottom half), centered at x=512
    eyes_*    : alpha centred around  (512, 244) — the head's eye slot
    mouth_*   : alpha centred around  (512, 380) — the head's mouth slot

Codex, Sora, or a hand-drawn image can easily violate this by drawing
the character at some other position on the 1024 canvas (or on a
different canvas size entirely). Rather than force the user to
re-generate, we detect the content's bbox and TRANSLATE it into the
canonical zone. Scale is left alone — that's a stylistic choice.

Every function is a pure PIL transform. Save the result and the
renderer picks it up as if the image had always been at the right
position.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PIL import Image


CANVAS = 1024

# Canonical registration points (parts_v4 seal + ferret align to these).
NECK_TOP_Y      = 410   # body's top edge (neck stump) sits here
CHIN_BOTTOM_Y   = 459   # head's alpha bottom sits here
EYE_CENTER_Y    = 244
MOUTH_CENTER_Y  = 380
HORIZONTAL_MID  = 512

# Target content zones — after alignment the layer's alpha bbox
# should fit inside these rectangles. If the source is bigger we
# scale it down; if smaller we leave it. Sized to match parts_v4
# ferret (head ~450px tall, body ~590px tall) so the avatar slot
# doesn't clip the top of the head or bottom of the feet.
HEAD_TARGET_HEIGHT = 450   # max head content height
HEAD_TARGET_TOP    = 40    # keep at least 40px margin above the head
BODY_TARGET_HEIGHT = 590   # max body content height (from neck stump down)
BODY_TARGET_WIDTH  = 600   # max body content width so shoulders fit the slot


def _open_1024(path: Path) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    if img.size != (CANVAS, CANVAS):
        # Preserve aspect: fit into 1024×1024 with transparent padding.
        img.thumbnail((CANVAS, CANVAS), Image.LANCZOS)
        canvas = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
        canvas.alpha_composite(img, dest=(
            (CANVAS - img.width) // 2, (CANVAS - img.height) // 2,
        ))
        img = canvas
    return img


def _translate(img: Image.Image, dx: int, dy: int) -> Image.Image:
    """Non-destructive translate on a 1024 canvas — content outside
    the canvas is clipped, everything else stays transparent."""
    out = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    out.alpha_composite(img, dest=(dx, dy))
    return out


def _scale_content_to_fit(
    img: Image.Image, max_h: int, max_w: int | None = None
) -> Image.Image:
    """If the alpha content is bigger than the target box, resize the
    WHOLE canvas so that the content shrinks to fit. Preserves aspect
    ratio. If already small enough, returns the image unchanged.
    """
    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        return img
    left, top, right, bottom = bbox
    content_h = bottom - top
    content_w = right - left
    scale_h = max_h / content_h if content_h > max_h else 1.0
    scale_w = (max_w / content_w) if (max_w and content_w > max_w) else 1.0
    scale = min(scale_h, scale_w)
    if scale >= 0.999:
        return img
    new_size = (max(1, int(CANVAS * scale)), max(1, int(CANVAS * scale)))
    small = img.resize(new_size, Image.LANCZOS)
    # Re-embed into a fresh 1024 canvas so downstream translate maths
    # keeps working — content position within the canvas shifts, but
    # align_head_base / align_body will re-anchor it below.
    canvas = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    canvas.alpha_composite(small, dest=(
        (CANVAS - new_size[0]) // 2, (CANVAS - new_size[1]) // 2,
    ))
    return canvas


def align_head_base(src: Path, dst: Path) -> tuple[int, int]:
    """Move head content so chin (alpha bottom) lands at y=CHIN_BOTTOM_Y
    and horizontal centre at x=HORIZONTAL_MID. If the head is taller
    than HEAD_TARGET_HEIGHT it gets scaled down first so the top of
    the head doesn't touch the canvas edge (which would look like a
    cropped avatar in the video).
    """
    img = _open_1024(src)
    img = _scale_content_to_fit(img, max_h=HEAD_TARGET_HEIGHT)
    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        img.save(dst); return (0, 0)
    left, top, right, bottom = bbox
    content_cx = (left + right) // 2
    dx = HORIZONTAL_MID - content_cx
    dy = CHIN_BOTTOM_Y - bottom
    aligned = _translate(img, dx, dy)
    aligned.save(dst, "PNG")
    return (dx, dy)


def align_body(src: Path, dst: Path) -> tuple[int, int]:
    """Scale + translate the body so its alpha bbox fills exactly
    y=NECK_TOP_Y to CANVAS-24 (feet touching / extending past the
    canvas bottom). The video's `.avatar-slot` extends past the
    frame bottom, so a body that stops short leaves the feet
    hovering with visible skin behind it.
    """
    img = _open_1024(src)
    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        img.save(dst); return (0, 0)

    left, top, right, bottom = bbox
    content_h = bottom - top
    content_w = right - left
    if content_h < 1 or content_w < 1:
        img.save(dst); return (0, 0)

    # Target: fill y = NECK_TOP_Y to CANVAS - 24 (little bleed past
    # bottom is fine — the avatar-slot extends off-screen anyway).
    target_h = (CANVAS - 24) - NECK_TOP_Y
    scale = target_h / content_h
    # Also respect a max width so torso doesn't fill the whole canvas
    # width if the source drew a very stocky body.
    if content_w * scale > BODY_TARGET_WIDTH:
        scale = BODY_TARGET_WIDTH / content_w

    # Crop content, scale, and re-embed with anchored positions.
    content = img.crop(bbox)
    new_w = max(1, int(content.width * scale))
    new_h = max(1, int(content.height * scale))
    scaled = content.resize((new_w, new_h), Image.LANCZOS)

    canvas = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    # Center horizontally, anchor top at NECK_TOP_Y.
    dst_x = (CANVAS - new_w) // 2
    dst_y = NECK_TOP_Y
    canvas.alpha_composite(scaled, dest=(dst_x, dst_y))
    canvas.save(dst, "PNG")
    return (dst_x - left, dst_y - top)


def align_eye_sprite(src: Path, dst: Path) -> tuple[int, int]:
    """Move eye sprite so its content centre lands at (HORIZONTAL_MID,
    EYE_CENTER_Y). Sprites already lack a head silhouette so the alpha
    bbox IS the eye region.
    """
    img = _open_1024(src)
    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        img.save(dst); return (0, 0)
    left, top, right, bottom = bbox
    dx = HORIZONTAL_MID - (left + right) // 2
    dy = EYE_CENTER_Y - (top + bottom) // 2
    aligned = _translate(img, dx, dy)
    aligned.save(dst, "PNG")
    return (dx, dy)


def align_mouth_sprite(src: Path, dst: Path) -> tuple[int, int]:
    img = _open_1024(src)
    bbox = img.getchannel("A").getbbox()
    if bbox is None:
        img.save(dst); return (0, 0)
    left, top, right, bottom = bbox
    dx = HORIZONTAL_MID - (left + right) // 2
    dy = MOUTH_CENTER_Y - (top + bottom) // 2
    aligned = _translate(img, dx, dy)
    aligned.save(dst, "PNG")
    return (dx, dy)


def align_all(
    sources: dict[str, str],
    target_dir: Path,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, tuple[int, int]]:
    """Run every alignment. `sources` maps canonical filename → source path.

    Returns a mapping filename → (dx, dy) so callers can surface how
    much each layer moved (0,0 means the source was already aligned).
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    dispatch = {
        "head_base.png":    align_head_base,
        "body.png":         align_body,
        "eyes_open.png":    align_eye_sprite,
        "eyes_closed.png":  align_eye_sprite,
        "mouth_open.png":   align_mouth_sprite,
        "mouth_closed.png": align_mouth_sprite,
    }
    moves: dict[str, tuple[int, int]] = {}
    for fname, fn in dispatch.items():
        src = sources.get(fname)
        if not src:
            continue
        dx, dy = fn(Path(src), target_dir / fname)
        moves[fname] = (dx, dy)
        if on_log:
            if dx == 0 and dy == 0:
                on_log(f"  {fname}: already aligned")
            else:
                on_log(f"  {fname}: translated (dx={dx:+d}, dy={dy:+d})")
    return moves
