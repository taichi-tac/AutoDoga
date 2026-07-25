"""End-to-end video pipeline (avatar + slides + B-roll + captions).

This pipeline is the new flagship path. The legacy `run` command keeps
emitting ASS captions on a black background; this `video` command goes
all the way to an avatar-centric explainer composition.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .audio_only import is_audio_only, make_black_bg_video
from .avatar import assign_expressions, load_avatar
from .config import Preset, load_preset
from .editorial import EditPlan, make_edit_plan, write_plan
from .pexels import BrollAsset, PexelsClient, PexelsUnavailable
from .probe import media_duration_seconds
from .renderer.hyperframes import HyperFramesRenderer
from .renderer.protocol import (
    AvatarSpec,
    CaptionChunk,
    CaptionRun,
    RenderResult,
    RenderSpec,
    SceneEvent,
    SlidePayload,
)
from .transcribe import transcribe, write_transcript


def run_video_pipeline(
    input_path: Path,
    output_dir: Path,
    preset_name: str = "business-explainer",
    avatar_dir: Path | None = None,
    fetch_broll: bool = True,
    bg_resolution: tuple[int, int] = (1920, 1080),
    quiet_keyless: bool = False,
    precomputed_plan: Path | None = None,
    precomputed_transcript: Path | None = None,
    output_filename: str = "output.mp4",
) -> RenderResult:
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    preset = load_preset(preset_name)

    # 1) Materialise the source as a videoable input — the renderer takes
    # the original audio anyway; this step is here to keep parity with the
    # legacy pipeline and to extract duration / sample rate.
    audio_path = input_path
    if is_audio_only(input_path):
        wrapped = work_dir / "audio_wrapped.mp4"
        if not wrapped.exists():
            make_black_bg_video(input_path, wrapped, *bg_resolution)
        audio_path = input_path  # keep original audio for muxing
    duration = media_duration_seconds(input_path)

    # 1b) If the plan asks for BGM, pre-mix it into the audio so the
    # renderer receives a single track. HyperFrames' multi-audio support
    # for long tracks is unreliable, so we bake here instead. The BGM
    # is looped to cover the full narration, then attenuated ~24 dB
    # below the original speech level. Skip when bgm is falsy.
    audio_for_render = audio_path

    # 2) Transcribe (skip if a transcript is supplied or already cached).
    transcript_path = work_dir / "transcript.json"
    from .transcribe import read_transcript
    if precomputed_transcript is not None and precomputed_transcript.exists():
        segments = read_transcript(precomputed_transcript)
        # Persist a copy under work/ so re-runs find it without the flag.
        if precomputed_transcript.resolve() != transcript_path.resolve():
            write_transcript(segments, transcript_path)
    elif transcript_path.exists():
        segments = read_transcript(transcript_path)
    else:
        segments = transcribe(input_path)
        write_transcript(segments, transcript_path)

    # 3) Editorial plan. With a pre-computed plan, no Anthropic API call
    # is made — the Skill-running agent supplied the plan inline, so the
    # renderer can run on machines without ANTHROPIC_API_KEY.
    if precomputed_plan is not None and precomputed_plan.exists():
        with precomputed_plan.open(encoding="utf-8") as fh:
            plan = EditPlan.from_dict(json.load(fh))
        write_plan(plan, output_dir / "edit_plan.json")
    else:
        plan = make_edit_plan(segments, preset, duration, quiet_keyless=quiet_keyless)
        write_plan(plan, output_dir / "edit_plan.json")

    # 3) Avatar — load once, then resolve expression events.
    avatar_spec: AvatarSpec | None = None
    avatar_events_view = []
    if avatar_dir is not None:
        avatar_spec = load_avatar(avatar_dir)
        avatar_events_view = assign_expressions(
            segments=segments,
            emphasis=plan.emphasis,
            sections=plan.sections,
            duration=duration,
            avatar=avatar_spec,
            llm_hints=plan.avatar_hints,
        )

    # 4) Resolve B-roll per section. Failure or low quality → None;
    # the renderer falls back to the solid background defined in CSS.
    section_broll: dict[int, BrollAsset] = {}
    if fetch_broll:
        try:
            client = PexelsClient()
        except PexelsUnavailable:
            client = None
        if client is not None:
            for entry in plan.broll_keywords:
                sid = entry.get("section_id")
                queries = entry.get("queries", [])
                if sid is None or not queries:
                    continue
                asset = client.fetch_for_keywords(queries, prefer="video")
                if asset is not None:
                    section_broll[int(sid)] = asset

    # 5) Assemble the RenderSpec (pure — no more network calls past
    # this point; B-roll was already resolved in step 4 above).
    spec = build_render_spec(
        plan, segments, preset, duration, avatar_spec, avatar_events_view,
        audio_path, work_dir,
        bg_resolution=bg_resolution, section_broll=section_broll,
    )
    renderer = HyperFramesRenderer()
    out_mp4 = output_dir / output_filename
    result = renderer.render(spec, out_mp4, work_dir / "renderer")
    return result


def build_render_spec(
    plan: EditPlan,
    segments: list,
    preset: Preset,
    duration: float,
    avatar_spec: AvatarSpec | None,
    avatar_events_view: list,
    audio_path: Path,
    work_dir: Path,
    *,
    bg_resolution: tuple[int, int] = (1920, 1080),
    section_broll: dict[int, BrollAsset] | None = None,
) -> RenderSpec:
    """Assemble a `RenderSpec` from an already-loaded `EditPlan` +
    transcript segments + avatar.

    Split out of `run_video_pipeline` so the timeline editor (see
    `webapp/editor_backend.py`) can rebuild a `RenderSpec` — and from
    there a fast preview via `HyperFramesRenderer.build_composition`
    — from an in-memory-patched plan without duplicating this
    assembly logic or going through the CLI subprocess.

    Does no network I/O: B-roll must already be resolved into
    `section_broll` by the caller (a Pexels call) — pass `None`/`{}`
    for editor preview rebuilds so repeated edits never hit the
    network. The only I/O here is `_mix_bgm`'s local ffmpeg call.
    """
    section_broll = section_broll or {}

    # Build RenderSpec scenes — fall back to one scene per section if
    # the LLM/heuristic didn't fill scene_track.
    scenes = _scenes_from_plan(plan, duration, section_broll)
    captions = _captions_from_plan(plan, segments, preset)
    overlays = _overlays_from_plan(plan)
    overlays = _extend_overlays_past_nearby_stings(
        overlays,
        plan.negations, plan.affirmations, plan.insights, plan.surprises,
        duration=duration,
    )

    # Bake BGM into the audio track if the plan requests it. The BGM
    # file is looped to cover the full narration and attenuated so it
    # sits ~24 dB below the speech. See _mix_bgm() for the ffmpeg amix
    # command that produces `audio_with_bgm.m4a`.
    audio_for_render = audio_path
    if plan.bgm:
        mixed_audio = _mix_bgm(
            audio_path, plan.bgm, duration, work_dir,
            bgm_volume=float(getattr(plan, "bgm_volume", 0.08) or 0.08),
        )
        if mixed_audio is not None:
            audio_for_render = mixed_audio

    # Voice-active windows drive the avatar mouth flap. Merge adjacent
    # segments separated by < 0.25s so the mouth doesn't flicker
    # closed during natural inter-word gaps.
    voice_active_ranges = _voice_active_from_segments(segments, merge_gap=0.25)

    return RenderSpec(
        duration_seconds=duration,
        width=bg_resolution[0],
        height=bg_resolution[1],
        fps=preset.render.fps_lock,
        audio_path=audio_for_render,
        background_color="#0a0a14",
        avatar=avatar_spec,
        avatar_events=avatar_events_view,
        scenes=scenes,
        captions=captions,
        se_events=plan.se_cues,
        overlays=overlays,
        video_title=plan.video_title,
        sections=plan.sections,
        negations=plan.negations or [],
        affirmations=plan.affirmations or [],
        insights=plan.insights or [],
        surprises=plan.surprises or [],
        bgm=False,  # already pre-mixed into audio_for_render
        voice_active_ranges=voice_active_ranges,
        preset_meta={"name": preset.name, "display_name": preset.display_name},
        avatar_x=plan.avatar_x,
        avatar_y=plan.avatar_y,
        avatar_x_locked=bool(plan.avatar_x_locked),
        avatar_y_locked=bool(plan.avatar_y_locked),
    )


def _scenes_from_plan(
    plan: EditPlan, duration: float, section_broll: dict[int, BrollAsset]
) -> list[SceneEvent]:
    if not plan.scene_track:
        # absolute fallback
        return [
            SceneEvent(
                start=0.0,
                end=duration,
                layout="B",
                slide=SlidePayload(
                    type="title", data={"main": "video-style-kit", "sub": None}
                ),
                broll=None,
            )
        ]
    out: list[SceneEvent] = []
    for s in plan.scene_track:
        slide_data = s.get("slide")
        slide_obj = None
        if isinstance(slide_data, dict):
            slide_obj = SlidePayload(
                type=str(slide_data.get("type", "title")),
                data=slide_data.get("data", {}),
            )
        sid = _section_id_for(s, plan.sections)
        broll = section_broll.get(sid) if sid is not None else None
        out.append(
            SceneEvent(
                start=float(s["start"]),
                end=float(s["end"]),
                layout=str(s.get("layout", "B")),
                slide=slide_obj,
                broll=broll.path if broll else None,
                content_x=s.get("content_x"),
                content_y=s.get("content_y"),
                x_locked=bool(s.get("x_locked", False)),
                y_locked=bool(s.get("y_locked", False)),
            )
        )
    # Trailing coverage: if the last scene ends before the audio does,
    # the head_events / background wrapper stop covering that stretch
    # and the avatar's head PNG (which is scene-gated) disappears while
    # the body keeps rendering — the ferret looks headless. Extend the
    # last scene to the audio duration so head + background stay on
    # through any trailing silence.
    if out and out[-1].end < duration - 0.05:
        out[-1].end = duration
    return out


# Root of the bundled asset library. Overlay keys like
# "pictogram:thinking-face" resolve to
#   {LIBRARY_ROOT}/pictograms/thinking-face.svg
LIBRARY_ROOT = Path(__file__).resolve().parent.parent.parent / "assets" / "library"


def _voice_active_from_segments(
    segments, merge_gap: float = 0.25
) -> list[tuple[float, float]]:
    """Collapse the transcript segments into voice-active windows.

    Adjacent segments with a gap smaller than `merge_gap` are merged so
    the avatar's mouth doesn't visibly slam shut during natural
    inter-phrase pauses. Empty segments and unusable timestamps are
    skipped. Result is sorted, non-overlapping.
    """
    ranges: list[tuple[float, float]] = []
    for seg in segments:
        try:
            s = float(seg.start)
            e = float(seg.end)
        except (AttributeError, TypeError, ValueError):
            continue
        if e <= s:
            continue
        if ranges and s - ranges[-1][1] < merge_gap:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], e))
        else:
            ranges.append((s, e))
    return ranges


def _mix_bgm(
    audio_path: Path, bgm_flag, duration: float, work_dir: Path,
    bgm_volume: float = 0.08,
) -> Path | None:
    """Pre-mix a looped BGM under the narration and return the new
    audio file. `bgm_flag` can be `True` (use the default bundled
    ambient pad) or a string path to a custom BGM file. `bgm_volume` is
    the BGM's linear gain multiplier relative to the narration (default
    0.08 ≈ -22dB) — set via `plan.bgm_volume` from the timeline editor's
    volume slider. On any failure return None so the caller falls back
    to the raw audio."""
    import subprocess
    if bgm_flag is True or bgm_flag == "true":
        bgm_file = LIBRARY_ROOT / "se" / "bgm_ambient.mp3"
    else:
        bgm_file = Path(str(bgm_flag))
    if not bgm_file.exists():
        print(f"[bgm] skip: source not found → {bgm_file}")
        return None
    out = work_dir / "audio_with_bgm.m4a"
    # Mix speech + looped BGM. `amix` by default halves both inputs to
    # avoid clipping, which crushes the speech. `normalize=0` disables
    # that auto-attenuation so the speech stays at full level and the
    # BGM sits at its configured relative gain.
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(audio_path),
        "-stream_loop", "-1", "-i", str(bgm_file),
        "-filter_complex",
        f"[0:a]volume=1.5[a];"
        f"[1:a]volume={bgm_volume},atrim=0:{duration}[b];"
        f"[a][b]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix]",
        "-map", "[mix]",
        "-t", f"{duration}",
        "-c:a", "aac", "-b:a", "192k",
        str(out),
    ]
    try:
        # `-stream_loop -1` (infinite BGM loop) feeding a `-filter_complex`
        # graph has been observed to occasionally stall ffmpeg indefinitely
        # under heavy system load instead of stopping at `amix`'s
        # `duration=first` — and since this whole call runs synchronously
        # on the webapp's single-threaded event loop (called from
        # `editor_backend.rebuild_preview`), a stuck ffmpeg here freezes
        # the ENTIRE editor server, not just this request. A bounded
        # timeout plus graceful fallback (skip BGM) keeps a slow/busy
        # machine from making the editor look completely hung.
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        print("[bgm] mix timed out after 60s — skipping BGM for this build")
        return None
    if r.returncode != 0:
        print(f"[bgm] mix failed: {r.stderr[-400:]}")
        return None
    print(f"[bgm] mixed BGM under narration → {out.name}")
    return out


def _resolve_overlay_asset(asset: str) -> Path | None:
    """Resolve an overlay asset spec to a file path.

    Supported forms:
      - `pictogram:<name>` → assets/library/pictograms/<name>.svg
      - `icon:<name>`      → assets/library/icons/<name>.svg
      - `illustration:<name>` → assets/library/illustrations/<name>.svg
      - `library:<subdir>/<name>.<ext>` → assets/library/<subdir>/<name>.<ext>
      - absolute or relative path → used as-is
    Returns None if the file can't be found.
    """
    if not asset:
        return None
    # Bundled library shortcut
    for prefix, subdir in (
        ("pictogram:", "pictograms"),
        ("icon:", "icons"),
        ("illustration:", "illustrations"),
    ):
        if asset.startswith(prefix):
            name = asset[len(prefix):]
            # Default to .svg if no extension given
            if "." not in name:
                name += ".svg"
            candidate = LIBRARY_ROOT / subdir / name
            return candidate if candidate.exists() else None
    if asset.startswith("library:"):
        candidate = LIBRARY_ROOT / asset[len("library:"):]
        return candidate if candidate.exists() else None
    p = Path(asset)
    if p.is_absolute() and p.exists():
        return p
    # Try relative to LIBRARY_ROOT as final fallback
    candidate = LIBRARY_ROOT / asset
    return candidate if candidate.exists() else None


def _overlays_from_plan(plan: EditPlan) -> list:
    """Turn plan.overlays (list of dicts) into OverlayEvent objects with
    resolved asset paths. Silently drops entries whose asset can't be
    found so a missing file never fails the whole render."""
    from .renderer.protocol import OverlayEvent

    out: list[OverlayEvent] = []
    for o in plan.overlays or []:
        asset = o.get("asset", "")
        path = _resolve_overlay_asset(asset)
        if path is None:
            print(f"[overlay] skip: asset not found → {asset!r}")
            continue
        # Merge top-level `caption` into position dict so the renderer
        # can consume both `{caption: ...}` and `{position: {caption: ...}}`.
        pos = dict(o.get("position") or {})
        if "caption" in o and "caption" not in pos:
            pos["caption"] = o["caption"]
        out.append(
            OverlayEvent(
                start=float(o.get("start", 0.0)),
                end=float(o.get("end", 0.0)),
                src=str(path),
                position=pos,
                animation=o.get("animation", "fade"),
            )
        )
    return out


def _extend_overlays_past_nearby_stings(
    overlays: list,
    *sting_lists: list[dict] | None,
    duration: float,
    grace: float = 0.5,
) -> list:
    """Keep an overlay visible through any sting that fires just after
    it would otherwise have faded out.

    A negation/affirmation/insight/surprise sting (❌/⭕/💡/❓) is meant
    to stamp on top of whatever illustration is already on screen — the
    plan times it to a specific narration word, independent of the
    overlay's own start/end. If the overlay already ended by the time
    the sting fires, the stamp reads as reacting to nothing (reported
    directly: "先に表示した要素が消えては意味がなくなります"). Rather
    than trust the plan to keep these in sync, extend the overlay's
    `end` just enough to cover any sting starting within `grace`
    seconds after it — capped so it never runs into the START of the
    next overlay (that would reintroduce the pill/illustration overlap
    the whiteboard-containment fixes deliberately don't chase, per
    user: element-vs-element overlap is fine, but it must be an actual
    overlap the plan chose, not two unrelated overlays colliding
    because one got silently stretched).

    `grace` was originally 2.5s, tuned to the one reported case (a
    0.08s gap). That was too generous — it was later observed pulling
    in a completely UNRELATED overlay 2.3s away just because it
    happened to be the nearest one, producing a ❌ stamped on the wrong
    illustration entirely (a worse bug than the one being fixed: the
    mark's own label text no longer matches what it visually crosses
    out). 0.5s covers "immediately adjacent" gaps like the original
    report without reaching across an unrelated illustration.
    """
    if not overlays or not any(sting_lists):
        return overlays
    ordered = sorted(overlays, key=lambda o: o.start)
    for i, ov in enumerate(ordered):
        next_start = ordered[i + 1].start if i + 1 < len(ordered) else duration
        needed_end = ov.end
        for lst in sting_lists:
            for s in (lst or []):
                at = float(s.get("at", 0.0))
                if ov.end <= at <= ov.end + grace:
                    needed_end = max(needed_end, at + float(s.get("duration", 1.2)))
        if needed_end > ov.end:
            ov.end = min(needed_end, next_start)
    return ordered


def _section_id_for(
    scene: dict, sections: list[dict]
) -> int | None:
    if not sections:
        return None
    mid = (float(scene["start"]) + float(scene["end"])) / 2.0
    for i, sec in enumerate(sections):
        if float(sec["start"]) <= mid < float(sec["end"]):
            return i
    return min(len(sections) - 1, max(0, int(mid / max(sections[-1]["end"], 1) * len(sections))))


_SENTENCE_END_CHARS = "。！？!?…"
_LEAD_PARTICLES = "がのにとをでへもや"


def _merge_continuations(segments):
    """Concatenate Whisper segments that broke mid-sentence.

    Heuristic: if segment N's text doesn't end with sentence-final punct
    AND segment N+1 begins with a bare hiragana particle (が / の / を /
    に / と / で / へ / も / や), the two clearly belong to one spoken
    clause. Merge them so the chunker sees one continuous word stream
    and can place the particle at the END of its chunk.

    Works with `Segment` dataclass instances from `transcribe.py`.
    """
    from .transcribe import Segment as _Segment

    if not segments:
        return segments
    merged: list[_Segment] = []
    cur: _Segment | None = None
    for seg in segments:
        if cur is None:
            cur = _Segment(
                start=seg.start, end=seg.end, text=seg.text, words=list(seg.words)
            )
            continue
        cur_text = (cur.text or "").rstrip()
        nxt_text = (seg.text or "").lstrip()
        last_char = cur_text[-1] if cur_text else ""
        first_char = nxt_text[0] if nxt_text else ""
        ends_open = last_char and last_char not in _SENTENCE_END_CHARS
        starts_particle = first_char and first_char in _LEAD_PARTICLES
        if ends_open and starts_particle:
            cur.text = (cur.text or "") + (seg.text or "")
            cur.words = list(cur.words) + list(seg.words)
            cur.end = seg.end
        else:
            merged.append(cur)
            cur = _Segment(
                start=seg.start, end=seg.end, text=seg.text, words=list(seg.words)
            )
    if cur is not None:
        merged.append(cur)
    return merged


def _captions_from_plan(
    plan: EditPlan, segments, preset: Preset
) -> list[CaptionChunk]:
    """Convert segments into clause-sized caption chunks with emphasis
    colors. Reuses the same Japanese-aware chunker + text-based emphasis
    matching that the ASS renderer uses, so the HyperFrames captions get
    the same break points and the same coloured spans.
    """
    from .caption import (
        LINE_BREAK_MARKER,
        _assign_emphasis_colors,
        _segment_raw_words,
        _segment_to_chunks,
        _words_from_raw,
    )

    # Whisper sometimes splits one continuous spoken sentence across two
    # consecutive segments mid-clause (e.g. ends one segment at "こと",
    # starts the next with "が"). When that happens the next segment's
    # first chunk starts with a bare particle — which we want to never
    # happen. Merge such continuation pairs before chunking.
    segments = _merge_continuations(segments)

    # Global emphasis colour assignment — same approach as render_ass —
    # so emphases identified in segment A can't bleed into segment B.
    per_seg_raw = [_segment_raw_words(s) for s in segments]
    flat_raw = [w for s in per_seg_raw for w in s]
    flat_colors = _assign_emphasis_colors(flat_raw, plan)
    cursor = 0
    color_slices: list[list[str | None]] = []
    for s_raw in per_seg_raw:
        color_slices.append(flat_colors[cursor : cursor + len(s_raw)])
        cursor += len(s_raw)

    # Punctuation we drop from on-screen captions. Spoken punctuation
    # (pause, sentence end) is already implicit in the spoken delivery,
    # so on screen the dots and commas just add visual noise.
    drop_chars = "、。，．,．!?！？"

    def _strip(text: str) -> str:
        return "".join(c for c in text if c not in drop_chars)

    chunks_out: list[CaptionChunk] = []
    for seg_idx, seg in enumerate(segments):
        s_raw = per_seg_raw[seg_idx]
        if not s_raw:
            continue
        pre = _words_from_raw(s_raw, color_slices[seg_idx])
        for telop in _segment_to_chunks(
            seg, plan, preset.caption, pre_built_words=pre
        ):
            runs: list[CaptionRun] = []
            for token, color_name in telop.runs:
                if token == LINE_BREAK_MARKER:
                    runs.append(CaptionRun(text="\n", color=None))
                    continue
                cleaned = _strip(token)
                if not cleaned:
                    continue
                runs.append(CaptionRun(text=cleaned, color=color_name))
            if not runs or all(r.text in ("", "\n") for r in runs):
                continue
            chunks_out.append(
                CaptionChunk(
                    start=float(telop.start),
                    end=float(telop.end),
                    runs=runs,
                )
            )

    # Timeline-editor overrides — captions have no stable identity of
    # their own (they're fully re-derived from the transcript every
    # build), so the editor addresses them by index into THIS list and
    # patches text/timing/position on top after the fact. See
    # webapp/editor_backend.py's `_apply_edits` for how these get
    # written into `plan.caption_overrides`.
    for ov in (plan.caption_overrides or []):
        idx = ov.get("index")
        if not isinstance(idx, int) or not (0 <= idx < len(chunks_out)):
            continue
        chunk = chunks_out[idx]
        if ov.get("start") is not None:
            chunk.start = float(ov["start"])
        if ov.get("end") is not None:
            chunk.end = float(ov["end"])
        if ov.get("text") is not None:
            chunk.runs = [CaptionRun(text=str(ov["text"]), color=None)]
        if ov.get("x_locked"):
            chunk.x_locked = True
            chunk.x = ov.get("x")
        if ov.get("y_locked"):
            chunk.y_locked = True
            chunk.y = ov.get("y")
    return chunks_out
