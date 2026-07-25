"""Renderer protocol — the contract every backend must satisfy.

Upstream (Whisper → editorial JSON → layout planner) emits a `RenderSpec`.
Downstream backends (HyperFrames now, Remotion later) consume it and
produce an MP4.

Design notes:
- `RenderSpec` is intentionally backend-agnostic. It does NOT describe
  HTML or React — only the editorial intent (which layout for which time
  range, which slide with which fields, where the avatar is, what the
  caption chunks say, where the audio file is).
- We never let the LLM emit HTML directly. The renderer is responsible
  for stamping out HTML/JSX from this spec using fixed templates. That's
  Codex's R3 recommendation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class AvatarSpec:
    """Pre-rendered avatar character.

    `image_dir` holds the expression PNGs and a manifest.json. The
    renderer is responsible for laying out the avatar layer per the
    current layout's position/size rules.
    """

    image_dir: Path
    manifest: dict[str, Any]


@dataclass
class AvatarEvent:
    """A single avatar expression-switch event."""

    start: float
    end: float
    expression: str  # one of manifest["expressions"] keys


@dataclass
class SlidePayload:
    """A typed slide event placed on the timeline.

    `data` schema depends on `type`. Known types:
      - "title":   {"main": str, "sub": str | None}
      - "number":  {"number": str, "caption": str | None}
      - "bullet":  {"heading": str | None, "items": list[str]}
      - "quote":   {"text": str, "attribution": str | None}
      - "diagram": {"schema": "3step"|"compare"|"pyramid"|"pie",
                    "labels": list[str], "values": list[Any] | None}
    """

    type: str
    data: dict[str, Any]


@dataclass
class SceneEvent:
    """One contiguous time range with a single layout selection."""

    start: float
    end: float
    layout: str  # "A" | "B" | "C" | "D"
    slide: SlidePayload | None = None
    broll: Path | None = None  # local file path; renderer just embeds it
    # Absolute pixel position for the whole slide-content block, same
    # x_locked/y_locked trust model as overlays/stings (an LLM never
    # sets this — only the timeline editor does, on drag). `None`/
    # unlocked means "use the layout's own default centring".
    content_x: str | None = None
    content_y: str | None = None
    x_locked: bool = False
    y_locked: bool = False


@dataclass
class CaptionRun:
    """An emphasis-tagged inline span inside a caption chunk."""

    text: str
    color: str | None = None  # preset color key ("keyword" / "number" / "callout")


@dataclass
class CaptionChunk:
    """One sentence/clause-sized caption that flashes on screen."""

    start: float
    end: float
    runs: list[CaptionRun]
    # Absolute pixel position override, same x_locked/y_locked trust
    # model as overlays/stings/scene content. `None`/unlocked means
    # "use the caption's own default bottom-center CSS position".
    x: str | None = None
    y: str | None = None
    x_locked: bool = False
    y_locked: bool = False


@dataclass
class OverlayEvent:
    """A free-floating asset overlay placed on top of the composition.

    Renderer contract:
      - `src` is the resolved asset URL (relative to the composition
        HTML, or absolute file path). Editorial-level keys like
        "pictogram:thinking-face" are resolved to a real file by the
        pipeline before reaching the renderer.
      - `position` is a mapping of CSS-percentage values, keys x/y
        naming the top-left corner and `size` giving width. Missing
        keys default to sensible values (top-third of the screen,
        18% width).
      - `animation` picks the entry style ("fade" | "slide-left" |
        "slide-right" | "slide-up" | "pop"). Exits always fade.
    """

    start: float
    end: float
    src: str
    position: dict[str, str] = field(default_factory=dict)
    animation: str = "fade"


@dataclass
class RenderSpec:
    """Everything a renderer needs to build a single video.

    Fields are intentionally a thin projection of the upstream `EditPlan`
    + preset, not the raw plan itself, so backends don't have to know
    about Whisper / editorial internals.
    """

    duration_seconds: float
    width: int
    height: int
    fps: int

    audio_path: Path
    background_color: str

    avatar: AvatarSpec | None
    avatar_events: list[AvatarEvent]
    scenes: list[SceneEvent]
    captions: list[CaptionChunk]

    se_events: list[dict[str, Any]] = field(default_factory=list)
    bgm_path: Path | None = None

    overlays: list[OverlayEvent] = field(default_factory=list)
    # Persistent top-right banner: video title (fixed) + current chapter
    # tag (changes per section). `sections` is a list of
    # {start, end, title} in absolute video seconds.
    video_title: str | None = None
    sections: list[dict[str, Any]] = field(default_factory=list)
    # Negation stings: [{at, kind, duration, x, y, size, sound, label}]
    negations: list[dict[str, Any]] = field(default_factory=list)
    # Affirmation stings (⭕ + ピンポン): same schema
    affirmations: list[dict[str, Any]] = field(default_factory=list)
    # Insight stings (💡 + inspiration chime): same schema
    insights: list[dict[str, Any]] = field(default_factory=list)
    # Surprise / mystery stings (❓ + surprise SE): same schema
    surprises: list[dict[str, Any]] = field(default_factory=list)
    # Enable persistent background music. True or path override.
    bgm: Any = True
    # Voice-active windows derived from the transcript, used to drive the
    # avatar's mouth flap. Each entry is (start_seconds, end_seconds).
    voice_active_ranges: list[tuple[float, float]] = field(default_factory=list)

    preset_meta: dict[str, Any] = field(default_factory=dict)

    # Absolute pixel position for the whole avatar (pedestal shadow +
    # body + head), same x_locked/y_locked trust model as overlays/
    # stings/scene content. `None`/unlocked means "use the avatar's own
    # fixed layout position" — the backend converts this into a CSS
    # transform offset (see `.avatar-anchor` in composition.html.j2);
    # an LLM never sets this, only the timeline editor does, on drag.
    avatar_x: str | None = None
    avatar_y: str | None = None
    avatar_x_locked: bool = False
    avatar_y_locked: bool = False


@dataclass
class RenderResult:
    """Outcome handed back to the caller after a render finishes."""

    output_path: Path
    duration_seconds: float
    backend: str
    notes: list[str] = field(default_factory=list)


class Renderer(Protocol):
    """The contract.

    A backend implements `render(spec, out_path, work_dir)` and returns
    the resulting file path inside a `RenderResult`. `work_dir` is a
    scratch directory the backend can use for intermediate composition
    files; the caller does not inspect its contents.
    """

    backend_name: str

    def render(
        self,
        spec: RenderSpec,
        out_path: Path,
        work_dir: Path,
    ) -> RenderResult: ...
