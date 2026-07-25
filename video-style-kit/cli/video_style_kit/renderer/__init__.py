"""Pluggable renderer backends.

The pipeline produces a structured `RenderSpec` (sections, slides, avatar
track, telop, audio refs) and hands it to a `Renderer`. Backends translate
that spec into their own composition format (HyperFrames HTML, Remotion
TSX, etc.) and emit an MP4. We isolate the backend behind this protocol so
the same upstream pipeline can switch renderers without code changes.
"""

from __future__ import annotations

from .protocol import Renderer, RenderSpec, RenderResult

__all__ = ["Renderer", "RenderSpec", "RenderResult"]
