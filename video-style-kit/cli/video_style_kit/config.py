from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

PKG_ROOT = Path(__file__).resolve().parent.parent.parent
PRESETS_DIR = PKG_ROOT / "presets"
PROMPTS_DIR = PKG_ROOT / "prompts"
ASSETS_DIR = PKG_ROOT / "assets"

USER_PRESETS_DIR = Path.home() / ".config" / "video-style-kit" / "presets"


class CaptionStyle(BaseModel):
    font_family: str
    font_weight: str = "Bold"
    font_size_px: int
    base_color: str
    stroke_color: str
    stroke_width_px: int
    emphasis_colors: dict[str, str]
    position: str = "bottom-third"
    max_chars_per_line: int = 16
    max_lines: int = 2
    fade_in_ms: int = 120
    fade_out_ms: int = 120
    target_density_per_minute: int = 35


class CutSettings(BaseModel):
    silence_db: float = -32.0
    min_silence_ms: int = 350
    min_clip_ms: int = 200
    trim_padding_ms: int = 80
    target_avg_shot_seconds: float = 2.4


class ZoomPunch(BaseModel):
    enabled: bool = True
    max_per_minute: int = 3
    scale: float = 1.06
    duration_ms: int = 350
    trigger: str = "emphasis_keyword"


class SECandidate(BaseModel):
    id: str
    trigger: str


class SESettings(BaseModel):
    enabled: bool = True
    max_per_minute: int = 4
    library: str = "otologic_basic"
    candidates: list[SECandidate] = Field(default_factory=list)


class EffectsSettings(BaseModel):
    zoom_punch: ZoomPunch = Field(default_factory=ZoomPunch)
    freeze_frame: dict = Field(default_factory=lambda: {"enabled": False})
    se: SESettings = Field(default_factory=SESettings)


class SidechainCompress(BaseModel):
    threshold_db: float = -28.0
    ratio: float = 6.0
    attack_ms: int = 30
    release_ms: int = 450


class AudioSettings(BaseModel):
    bgm_track: str | None = None
    bgm_gain_db: float = -24.0
    sidechain_compress: SidechainCompress = Field(default_factory=SidechainCompress)
    loudnorm_target_lufs: float = -14.0
    loudnorm_target_tp_db: float = -1.5


class ShortsSettings(BaseModel):
    duration_seconds: int = 60
    count: int = 3
    min_hook_score: float = 0.55
    selection_criteria: list[str] = Field(default_factory=list)


class RenderSettings(BaseModel):
    video_codec: str = "libx264"
    video_crf: int = 19
    preset: str = "medium"
    pix_fmt: str = "yuv420p"
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    fps_lock: int = 30
    resolution: str = "source"


class Preset(BaseModel):
    name: str
    display_name: str
    description: str
    version: str = "0.1.0"
    caption: CaptionStyle
    cut: CutSettings
    effects: EffectsSettings
    audio: AudioSettings
    shorts: ShortsSettings
    render: RenderSettings


def load_preset(name: str) -> Preset:
    """Load a preset by name. User presets override bundled ones."""
    for base in (USER_PRESETS_DIR, PRESETS_DIR):
        path = base / f"{name}.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            return Preset.model_validate(data)
    raise FileNotFoundError(
        f"Preset '{name}' not found in {USER_PRESETS_DIR} or {PRESETS_DIR}"
    )


def list_presets() -> list[tuple[str, str]]:
    """Return [(name, source_dir), ...] for all available presets."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for label, base in (("user", USER_PRESETS_DIR), ("bundled", PRESETS_DIR)):
        if not base.exists():
            continue
        for p in sorted(base.glob("*.json")):
            if p.stem in seen:
                continue
            seen.add(p.stem)
            found.append((p.stem, label))
    return found
