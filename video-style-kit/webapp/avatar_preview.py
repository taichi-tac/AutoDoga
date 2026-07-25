"""Local compositing preview for the 6-layer avatar.

Renders the same 4 states the video pipeline animates through — idle,
blink, talk, talk_blink — so the user can spot proportion mismatches
(giant head + tiny body, ears drawn on head_base AND on sprites, …)
BEFORE burning render time on a video.

Uses PIL only; no browser / HyperFrames dependency.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image


STATES = [
    ("idle",       "eyes_open.png",   "mouth_closed.png"),
    ("blink",      "eyes_closed.png", "mouth_closed.png"),
    ("talk",       "eyes_open.png",   "mouth_open.png"),
    ("talk_blink", "eyes_closed.png", "mouth_open.png"),
]


def _open_rgba(path: Path) -> Image.Image:
    img = Image.open(path)
    return img.convert("RGBA") if img.mode != "RGBA" else img


def render_state(
    parts_dir: Path,
    eyes_file: str,
    mouth_file: str,
    canvas_size: int = 1024,
) -> Image.Image:
    """Composite one state: body → head_base → eyes → mouth.

    Every layer is expected to be a 1024×1024 transparent PNG whose
    content is already positioned at the intended pixel location (this
    is the parts_v4 convention — see character_prompts.py). If a layer
    is a different size we scale it to fit the canvas.
    """
    def load(name: str) -> Image.Image:
        p = parts_dir / name
        if not p.exists():
            raise FileNotFoundError(p)
        img = _open_rgba(p)
        if img.size != (canvas_size, canvas_size):
            img = img.resize((canvas_size, canvas_size), Image.LANCZOS)
        return img

    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    for layer in ("body.png", "head_base.png", eyes_file, mouth_file):
        canvas.alpha_composite(load(layer))
    return canvas


def render_all_states(parts_dir: Path, out_dir: Path) -> dict[str, Path]:
    """Write the 4 state previews as PNGs and return their paths.

    Files land in `out_dir` as `preview_<state>.png`. If any source
    layer is missing the function raises FileNotFoundError — callers
    should catch and surface a helpful message in the UI.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for state, eyes_file, mouth_file in STATES:
        img = render_state(parts_dir, eyes_file, mouth_file)
        p = out_dir / f"preview_{state}.png"
        img.save(p, "PNG")
        written[state] = p
    return written


def render_composite_strip(parts_dir: Path, out_path: Path) -> Path:
    """One PNG showing all 4 states side by side, for a quick glance
    at animation consistency. Useful when the user is scanning for
    misaligned eyes/mouth across states.
    """
    tiles = [render_state(parts_dir, e, m) for _, e, m in STATES]
    w = tiles[0].width
    h = tiles[0].height
    strip = Image.new("RGBA", (w * 4, h), (255, 255, 255, 255))
    for i, tile in enumerate(tiles):
        strip.alpha_composite(tile, dest=(w * i, 0))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    strip.save(out_path, "PNG")
    return out_path
