#!/usr/bin/env bash
# video-style-kit installer
#
# - Creates / uses a Python venv at .venv
# - Installs the package and Python dependencies
# - Verifies ffmpeg / ffprobe / auto-editor
# - Symlinks SKILL.md into ~/.claude/skills/video-style-kit/ for Claude Code

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

say() { printf "\033[1;36m[install]\033[0m %s\n" "$*"; }
warn() { printf "\033[1;33m[install]\033[0m %s\n" "$*"; }
die() { printf "\033[1;31m[install]\033[0m %s\n" "$*" >&2; exit 1; }

# ── Python ────────────────────────────────────────────────────────────
if ! command -v python3 >/dev/null; then
    die "python3 is required (install Python 3.11+ first)"
fi
PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
say "python3 ${PY_VER} detected"
PY_OK=$(python3 -c 'import sys; print(int(sys.version_info >= (3,11)))')
if [ "${PY_OK}" != "1" ]; then
    die "Python 3.11+ required (you have ${PY_VER})"
fi

# ── ffmpeg ─────────────────────────────────────────────────────────────
if ! command -v ffmpeg >/dev/null; then
    warn "ffmpeg not found"
    if [[ "$(uname -s)" == "Darwin" ]] && command -v brew >/dev/null; then
        say "installing ffmpeg via Homebrew (this may take a minute)…"
        brew install ffmpeg
    else
        die "Install ffmpeg manually (e.g. 'brew install ffmpeg') and re-run."
    fi
else
    say "ffmpeg detected: $(ffmpeg -version | head -1)"
fi

# ── venv ──────────────────────────────────────────────────────────────
if [ ! -d ".venv" ]; then
    say "creating .venv"
    python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate
say "upgrading pip"
python -m pip install --upgrade pip wheel >/dev/null

say "installing video-style-kit and dependencies (this may take a few minutes)…"
python -m pip install -e . 2>&1 | tail -3

# Sanity-check imports
say "verifying installation"
python - <<'PY'
import importlib, sys

modules = ["video_style_kit", "video_style_kit.config", "video_style_kit.transcribe",
           "video_style_kit.cut", "video_style_kit.editorial",
           "video_style_kit.caption", "video_style_kit.compose"]
missing = []
for m in modules:
    try:
        importlib.import_module(m)
    except Exception as e:
        missing.append((m, str(e)))
if missing:
    for m, e in missing:
        print(f"  FAIL  {m}: {e}")
    sys.exit(1)
print("  all modules import OK")
PY

# ── Skill registration ───────────────────────────────────────────────
SKILL_DEST="${HOME}/.claude/skills/video-style-kit"
mkdir -p "$(dirname "$SKILL_DEST")"
if [ -e "$SKILL_DEST" ] && [ ! -L "$SKILL_DEST" ]; then
    warn "Skill destination exists and is not a symlink: $SKILL_DEST"
    warn "Leaving it alone. Move it aside and re-run to symlink."
else
    rm -f "$SKILL_DEST"
    ln -s "$ROOT" "$SKILL_DEST"
    say "symlinked $SKILL_DEST -> $ROOT"
fi

# ── Done ──────────────────────────────────────────────────────────────
say "done."

if [ -z "${ANTHROPIC_API_KEY:-}" ]; then
    cat <<'OUT'

┌─────────────────────────────────────────────────────────────────────┐
│  Optional: enable Claude (Opus 4.7) for editorial decisions         │
├─────────────────────────────────────────────────────────────────────┤
│  Without a key, the pipeline still works (rule-based heuristic).    │
│  With a key, Claude makes higher-quality decisions on:              │
│    • which words to color-emphasize                                 │
│    • where sections begin/end                                       │
│    • which moments make the best 60-second shorts                   │
│                                                                     │
│  Cost: typically under $0.05 per 10-minute video.                   │
│                                                                     │
│  Setup (one-time):                                                  │
│    1. Get a key:  https://console.anthropic.com/settings/keys       │
│    2. Run:        video-style-kit setup                             │
│       (the command guides you and writes to ~/.zshrc safely)        │
│    3. Verify:     video-style-kit doctor                            │
└─────────────────────────────────────────────────────────────────────┘
OUT
else
    say "ANTHROPIC_API_KEY detected — Claude editorial pass will be used."
fi

cat <<'OUT'

Next steps:
  1) Activate the venv:    source .venv/bin/activate
  2) Sanity-check:         video-style-kit doctor
  3) Try it:               video-style-kit run <input.mp4> --preset business-explainer

Restart Claude Code so it picks up the new SKILL.md.
OUT
