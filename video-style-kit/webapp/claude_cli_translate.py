"""Japanese → English translation via Claude CLI (headless).

Character / background descriptions read most naturally in Japanese
for a Japanese user, but image-generation models (gpt-image-1,
Sora, Midjourney, …) all perform noticeably better with English
prompts. This module bridges the two: it detects Japanese input,
sends it to `claude -p`, and returns the English rendering.

No cost — the subprocess call uses the user's Claude subscription.
"""

from __future__ import annotations

import subprocess


def is_japanese(text: str) -> bool:
    """True if the string contains any hiragana, katakana, or CJK
    ideograph. Latin-only strings return False so we skip the round
    trip to Claude for descriptions the user already wrote in English.
    """
    for c in text:
        n = ord(c)
        if 0x3040 <= n <= 0x309F:  # hiragana
            return True
        if 0x30A0 <= n <= 0x30FF:  # katakana
            return True
        if 0x4E00 <= n <= 0x9FFF:  # CJK unified ideographs
            return True
        if 0xFF00 <= n <= 0xFFEF:  # halfwidth/fullwidth forms
            return True
    return False


def translate_jp_to_en(
    text: str,
    kind: str = "character",
    *,
    timeout: int = 90,
) -> str:
    """Translate a Japanese character/background/style description to
    English suitable for an image-generation prompt.

    `kind` picks the tone: "character" (mascot style), "background"
    (scene description), or "style" (visual attributes). The tone
    only affects Claude's word choice — no schema changes downstream.
    """
    text = text.strip()
    if not text:
        return ""
    if not is_japanese(text):
        return text  # already English, nothing to do

    role = {
        "character": (
            "Expand this brief Japanese character description into a "
            "concise but VIVID English character brief suitable as part "
            "of an image generation prompt for a chibi/kawaii mascot. "
            "If the user only says something like '紫のカバ', enrich "
            "it with reasonable defaults: species/silhouette, main "
            "colour, an accessory (bandana/vest/hat), a friendly "
            "expression, and 'standing upright on hind legs'.\n\n"
            "**Preserve any POSE / GESTURE the user specified verbatim** "
            "(e.g. '公演をしているように腕を曲げて手のひらは広がっている' "
            "→ 'presenting with elbows bent and palms open to the "
            "sides'). Pose direction is important for the body layer — "
            "don't drop it. Keep the whole brief to 2–3 sentences, "
            "natural English."
        ),
        "background": (
            "Translate this Japanese ROOM/SCENE description into concise, "
            "vivid English suitable for an image generation prompt for a "
            "flat-vector explainer-video background. Include the setting, "
            "notable props, and mood. Do NOT invent details."
        ),
        "style": (
            "Translate this Japanese STYLE description into concise, "
            "well-known English art-direction terms suitable for an image "
            "generation prompt (colour palette, line style, mood)."
        ),
        "notes": (
            "Translate this Japanese ADDITIONAL CONSTRAINT list into "
            "concise English suitable for an image generation prompt. "
            "Keep the constraint form (e.g., 'always visible', 'never draw', "
            "'must land on same pixel')."
        ),
    }.get(kind, "Translate this Japanese text into English.")

    prompt = (
        f"{role}\n\n"
        f"Output ONLY the English translation as a single line or short "
        f"paragraph. Do NOT include quotes, preamble, explanation, or the "
        f"original Japanese. Do NOT wrap in code blocks.\n\n"
        f"Japanese:\n{text}"
    )
    # Claude CLI prefers its own login over ANTHROPIC_API_KEY when it
    # comes to using the user's subscription — but if the env var is
    # set the CLI complains and, in some versions, refuses to run at
    # all. Strip both auth vars so the subprocess falls back to the
    # logged-in session cookies.
    import os as _os
    env = _os.environ.copy()
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(k, None)
    r = subprocess.run(
        ["claude", "-p", prompt, "--output-format", "text"],
        capture_output=True, text=True, timeout=timeout, env=env,
    )
    if r.returncode != 0:
        raise RuntimeError(
            f"claude CLI 翻訳失敗 (exit {r.returncode}): {r.stderr[-200:]}"
        )
    out = r.stdout.strip()
    # Strip leading/trailing quotes / code fences if the model added any.
    for prefix in ('"', "'", "```", "```en"):
        if out.startswith(prefix):
            out = out[len(prefix):].lstrip()
    for suffix in ('"', "'", "```"):
        if out.endswith(suffix):
            out = out[:-len(suffix)].rstrip()
    return out
