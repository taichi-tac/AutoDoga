"""OpenAI gpt-image-1 wrapper for character + background generation.

The pipeline needs 6 sprite PNGs for a character (see
`character_prompts.py`) and 2 background-layer PNGs
(`background.png` — the opaque room, `whiteboard.png` — the
whiteboard graphic alone on a transparent background, composited by
the renderer at a fixed position/size). This module handles the API
call and file write; the caller supplies prompts.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Callable

from openai import OpenAI


def generate_image(
    prompt: str,
    out_path: Path,
    *,
    api_key: str,
    size: str = "1024x1024",
    background: str = "transparent",
    quality: str = "high",
    model: str = "gpt-image-1",
) -> Path:
    """Call gpt-image-1 with a single prompt and save the result.

    `background="transparent"` produces PNGs with a real alpha channel,
    which is what the composition renderer expects for character parts.
    Set `background="opaque"` for room backgrounds where transparency
    would be wrong.
    """
    client = OpenAI(api_key=api_key)
    kwargs = {
        "model": model,
        "prompt": prompt,
        "size": size,
        "quality": quality,
    }
    # gpt-image-1 only accepts `background` when the output format is
    # PNG (default). DALL-E 3 rejects it entirely.
    if model == "gpt-image-1":
        kwargs["background"] = background

    resp = client.images.generate(**kwargs)
    b64 = resp.data[0].b64_json
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(base64.b64decode(b64))
    return out_path


def generate_character_set(
    prompts: dict[str, str],
    out_dir: Path,
    *,
    api_key: str,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> dict[str, Path]:
    """Generate all 6 character sprites in the order returned by
    `character_prompts.make_prompts().as_dict()`.

    `progress_cb(current_layer, done, total)` fires between layers so a
    UI can render a progress bar.
    """
    written: dict[str, Path] = {}
    items = list(prompts.items())
    for i, (filename, prompt) in enumerate(items):
        if progress_cb:
            progress_cb(filename, i, len(items))
        target = out_dir / filename
        # The sprite layers (eyes/mouth) need transparent bg; the
        # head_base and body should also stay transparent so they can
        # sit on any room. So all 6 use background=transparent.
        generate_image(prompt, target, api_key=api_key, background="transparent")
        written[filename] = target
    if progress_cb:
        progress_cb("done", len(items), len(items))
    return written


def generate_background_pair(
    room_prompt: str,
    whiteboard_prompt: str,
    out_dir: Path,
    *,
    api_key: str,
    room_size: str = "1792x1024",
    whiteboard_size: str = "1536x1024",
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> dict[str, Path]:
    """Generate the room background and the standalone whiteboard asset.

    Both files land in `out_dir` at the exact filenames the renderer
    expects (`background.png`, `whiteboard.png`). The room is opaque
    (it's the base layer); the whiteboard is generated with a
    transparent background since the renderer composites it as its
    own layer, positioned by CSS at a fixed rectangle rather than
    relying on the model to draw it at an exact pixel offset. Room
    size defaults to 1792x1024 (closest gpt-image-1 aspect ratio to
    the 1920×1080 composition); whiteboard size defaults to
    1536x1024, close to the ~1170×820 target box the renderer scales
    it into.
    """
    written: dict[str, Path] = {}
    steps = [
        ("background.png", room_prompt, room_size, "opaque"),
        ("whiteboard.png", whiteboard_prompt, whiteboard_size, "transparent"),
    ]
    for i, (filename, prompt, size, background) in enumerate(steps):
        if progress_cb:
            progress_cb(filename, i, len(steps))
        target = out_dir / filename
        generate_image(
            prompt, target,
            api_key=api_key,
            size=size,
            background=background,
        )
        written[filename] = target
    if progress_cb:
        progress_cb("done", len(steps), len(steps))
    return written
