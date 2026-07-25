"""Automated sanity checks for a freshly generated avatar set.

Even after auto-alignment, an avatar can look monstrous when:
  • The head and body are drawn at wildly different SCALES.
  • The 6 layers use different COLOUR palettes / styles.
  • Features get duplicated (ears on head_base AND on body).

Independent AI generations drift on all three of these. This module
inspects the six files and returns human-readable warnings so the UI
can steer the user to the specific layer(s) that need regeneration
BEFORE any video render is wasted on a broken character.

All checks are pure PIL — no external services.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

# All layer files, ordered so warnings mention them consistently.
LAYERS = [
    "head_base.png",
    "eyes_open.png",
    "eyes_closed.png",
    "mouth_open.png",
    "mouth_closed.png",
    "body.png",
]

# Empirically-derived ratios that indicate a mismatch. Chibi styles
# push the head_width/body_width ratio up to ~1.6; anything wider
# than 2.0 is almost certainly a scale mismatch. Similarly on the
# small side: a chibi body isn't usually less than 0.5× the head.
HEAD_BODY_WIDTH_RATIO_MAX = 2.0
HEAD_BODY_WIDTH_RATIO_MIN = 0.5

# Colour distance (RGB euclidean, 0–441) above which we flag a
# palette mismatch. 60 is roughly "clearly different" in perception;
# 100+ is "obviously different pass at the same character".
PALETTE_MISMATCH_THRESHOLD = 90


def _load(path: Path) -> Image.Image:
    return Image.open(path).convert("RGBA")


def _alpha_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    return img.getchannel("A").getbbox()


def _mean_opaque_rgb(img: Image.Image, min_alpha: int = 128) -> tuple[float, float, float] | None:
    """Average RGB across opaque pixels only. Ignores anti-alias edges."""
    r, g, b, a = img.split()
    # Compose against a neutral grey so the average isn't dominated by
    # semi-transparent pixels blending to white/black.
    px = img.load()
    tot_r = tot_g = tot_b = n = 0
    W, H = img.size
    # Sample every 8th pixel for speed on a 1024×1024 image.
    for y in range(0, H, 8):
        for x in range(0, W, 8):
            pr, pg, pb, pa = px[x, y]
            if pa < min_alpha:
                continue
            tot_r += pr; tot_g += pg; tot_b += pb; n += 1
    if n == 0:
        return None
    return (tot_r / n, tot_g / n, tot_b / n)


def _rgb_distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def validate_character(parts_dir: Path) -> list[str]:
    """Run every check and return a list of warning strings. Empty
    list = everything looks internally consistent.
    """
    warnings: list[str] = []

    imgs: dict[str, Image.Image] = {}
    for name in LAYERS:
        p = parts_dir / name
        if not p.exists():
            warnings.append(f"❌ {name} が見つかりません")
            continue
        imgs[name] = _load(p)

    # ── 1. Proportion check: head vs body width ────────────────────
    if "head_base.png" in imgs and "body.png" in imgs:
        head_bbox = _alpha_bbox(imgs["head_base.png"])
        body_bbox = _alpha_bbox(imgs["body.png"])
        if head_bbox and body_bbox:
            hw = head_bbox[2] - head_bbox[0]
            bw = body_bbox[2] - body_bbox[0]
            if bw > 0:
                ratio = hw / bw
                if ratio > HEAD_BODY_WIDTH_RATIO_MAX:
                    warnings.append(
                        f"⚠️ 頭 ({hw}px) が体 ({bw}px) より {ratio:.1f}× 広い"
                        f" — 体を大きく描き直すか、頭を小さくしてください"
                    )
                elif ratio < HEAD_BODY_WIDTH_RATIO_MIN:
                    warnings.append(
                        f"⚠️ 体 ({bw}px) が頭 ({hw}px) より {1/ratio:.1f}× 広い"
                        f" — 頭を大きく描き直すか、体を細くしてください"
                    )

    # ── 2. Style check: colour palette consistency ─────────────────
    means: dict[str, tuple[float, float, float]] = {}
    for name, img in imgs.items():
        m = _mean_opaque_rgb(img)
        if m is not None:
            means[name] = m

    if "head_base.png" in means and "body.png" in means:
        d = _rgb_distance(means["head_base.png"], means["body.png"])
        if d > PALETTE_MISMATCH_THRESHOLD:
            warnings.append(
                f"⚠️ 頭 と 体 の色調が {d:.0f} 離れています (閾値 {PALETTE_MISMATCH_THRESHOLD})"
                f" — 同じキャラの生成に見えていない可能性があります"
            )

    # NOTE: we deliberately do NOT compare eye/mouth sprite palettes
    # against head_base. Closed-eye arcs are dark strokes on a mostly
    # transparent canvas, so their opaque-mean colour is nearly black
    # even when the character is cream-and-white — that's not a
    # style mismatch, just how sprite masking works.

    # ── 3. Duplicate features check: does body cover head's area? ──
    # If body's alpha extends into the head zone (top of canvas), the
    # body layer likely includes an unwanted head silhouette.
    if "body.png" in imgs:
        body_bbox = _alpha_bbox(imgs["body.png"])
        if body_bbox and body_bbox[1] < 200:
            warnings.append(
                f"⚠️ body.png の内容が上部 (y={body_bbox[1]}) に伸びています"
                f" — head を二重に描いていないか確認してください (body は首から下のみ)"
            )
    if "head_base.png" in imgs:
        head_bbox = _alpha_bbox(imgs["head_base.png"])
        if head_bbox and head_bbox[3] > 700:
            warnings.append(
                f"⚠️ head_base.png の内容が下部 (y={head_bbox[3]}) まで伸びています"
                f" — body を二重に描いていないか確認してください (head は顎まで)"
            )

    # ── Face-slot cleanliness on head_base ─────────────────────────
    # A common Codex failure: head_base is drawn WITH tiny eye markers
    # (small dots at eye positions) and/or eyebrow arcs. When the eye
    # sprite overlays, we see BOTH — doubled eyebrows, extra dots. Look
    # for dark pixels inside the head's eye/mouth zones and warn.
    if "head_base.png" in imgs:
        head = imgs["head_base.png"]
        # Use the eye/mouth sprites' actual bboxes to know WHERE on the
        # head the eye and mouth zones are — hippo/panda/etc. chibis
        # have very different face-to-hat ratios so a fixed % of the
        # head bbox is unreliable. If sprites aren't available yet,
        # fall back to the parts_v4-style default zone.
        if "eyes_open.png" in imgs and _alpha_bbox(imgs["eyes_open.png"]):
            eb = _alpha_bbox(imgs["eyes_open.png"])
            eye_y0 = max(0, eb[1] - 20)
            eye_y1 = min(1024, eb[3] + 20)
        else:
            eye_y0, eye_y1 = 200, 320  # parts_v4 default eye band

        if "mouth_open.png" in imgs and _alpha_bbox(imgs["mouth_open.png"]):
            mb = _alpha_bbox(imgs["mouth_open.png"])
            mouth_y0 = max(0, mb[1] - 15)
            mouth_y1 = min(1024, mb[3] + 15)
        else:
            mouth_y0, mouth_y1 = 340, 420

        head_bbox = _alpha_bbox(head)
        head_arr = head.load()
        HEAD_W, HEAD_H = head.size
        if head_bbox:
            # Match the sprite bboxes' horizontal span if available —
            # this scans the exact zone where the sprite will land,
            # so any dark strokes there are guaranteed to double-up.
            if "eyes_open.png" in imgs and _alpha_bbox(imgs["eyes_open.png"]):
                eb = _alpha_bbox(imgs["eyes_open.png"])
                cx0, cx1 = eb[0], eb[2]
            else:
                head_w = head_bbox[2] - head_bbox[0]
                cx0 = head_bbox[0] + int(head_w * 0.30)
                cx1 = head_bbox[0] + int(head_w * 0.70)

            def _dark_center_pixels(y0: int, y1: int) -> int:
                dark = 0
                for y in range(y0, min(y1, HEAD_H), 4):
                    for x in range(max(0, cx0), min(cx1, HEAD_W), 4):
                        r, g, b, a = head_arr[x, y]
                        if a < 128:
                            continue
                        # Really dark = a stroke / marker (not a fur
                        # shading gradient). Any channel < 70.
                        if r < 70 and g < 70 and b < 70:
                            dark += 1
                return dark

            eye_dark = _dark_center_pixels(eye_y0, eye_y1)
            mouth_dark = _dark_center_pixels(mouth_y0, mouth_y1)
            # Thresholds tuned so the working ferret (which has some
            # incidental darkening in cheek freckles) passes, and the
            # broken kabakaba (which has explicit eye dots + eyebrows)
            # trips.
            if eye_dark > 100:
                warnings.append(
                    f"⚠️ head_base.png の目領域中央に描き込み検出 ({eye_dark} px) — "
                    f"目マーカーやまゆげが描かれていると sprite と二重になります。"
                )
            if mouth_dark > 100:
                warnings.append(
                    f"⚠️ head_base.png の口領域中央に描き込み検出 ({mouth_dark} px) — "
                    f"口線が描かれていると mouth sprite と二重になります。"
                )

    # ── 4. Sprite content sanity ───────────────────────────────────
    # Eye/mouth sprites should NOT have head-sized alpha (that means
    # the generator drew a whole head instead of just the sprite).
    for sprite in ("eyes_open.png", "eyes_closed.png",
                   "mouth_open.png", "mouth_closed.png"):
        if sprite in imgs:
            bbox = _alpha_bbox(imgs[sprite])
            if bbox is None:
                warnings.append(f"⚠️ {sprite} が空 (完全透過) です")
                continue
            w = bbox[2] - bbox[0]
            h = bbox[3] - bbox[1]
            if w > 700 or h > 500:
                warnings.append(
                    f"⚠️ {sprite} のサイズが {w}×{h}px — スプライトのみのはずが"
                    f"頭ごと描かれている可能性があります (期待: 目 300×100 程度, 口 100×50 程度)"
                )

    return warnings
