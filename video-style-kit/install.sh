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
# Prefer specific, known-stable minor versions over the bare `python3`
# on PATH — on at least one dev machine, Homebrew's python@3.14 had a
# broken pyexpat build (symbol mismatch against the system libexpat),
# which fails venv's `ensurepip` step with a cryptic traceback. `python3`
# alone can silently start pointing at whatever the newest installed
# formula is after a `brew upgrade`, so we smoke-test each candidate
# (the same import ensurepip needs) before committing to it, rather
# than trusting `command -v python3` blindly.
PYTHON_BIN=""
for cand in python3.13 python3.12 python3.11 python3; do
    if ! command -v "$cand" >/dev/null; then
        continue
    fi
    if ! "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
        continue
    fi
    if ! "$cand" -c 'import ensurepip, xml.parsers.expat' 2>/dev/null; then
        warn "$cand found but its stdlib looks broken (ensurepip/pyexpat import failed) — skipping"
        continue
    fi
    PYTHON_BIN="$cand"
    break
done
if [ -z "$PYTHON_BIN" ]; then
    die "No working Python 3.11+ found. Candidates tried: python3.13, python3.12, python3.11, python3. Install one (e.g. 'brew install python@3.12') and re-run."
fi
PY_VER=$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}")')
say "using ${PYTHON_BIN} (${PY_VER})"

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

# ── Node (HyperFrames render engine — `npx hyperframes render`) ────────
if ! command -v node >/dev/null; then
    warn "node not found"
    if [[ "$(uname -s)" == "Darwin" ]] && command -v brew >/dev/null; then
        say "installing node via Homebrew (this may take a minute)…"
        brew install node
    else
        die "Install Node 22+ manually (e.g. 'brew install node') and re-run."
    fi
else
    NODE_VER=$(node -v | sed 's/^v//')
    NODE_MAJOR=$(echo "$NODE_VER" | cut -d. -f1)
    say "node ${NODE_VER} detected"
    if [ "$NODE_MAJOR" -lt 22 ]; then
        warn "Node 22+ recommended (you have ${NODE_VER}) — HyperFrames rendering may fail on older versions."
    fi
fi

# ── claude CLI (webapp's "Claude CLI" editorial mode — optional) ───────
# Not required to install video-style-kit itself: the /video-create skill
# runs INSIDE Claude Code (so `claude` is inherently available), and the
# webapp's OpenAI editorial mode doesn't need it either. Only the
# webapp's own "Claude CLI (サブスク)" mode shells out to this binary
# directly, so a missing `claude` here is a soft warning, not a failure.
if ! command -v claude >/dev/null; then
    warn "claude CLI not found — the webapp's 「Claude CLI (サブスク)」 editorial mode won't work until it's installed and logged in (OpenAI mode still works)."
else
    say "claude CLI detected"
fi

# ── venv ──────────────────────────────────────────────────────────────
if [ ! -d ".venv" ]; then
    say "creating .venv"
    "$PYTHON_BIN" -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate
say "upgrading pip"
python -m pip install --upgrade pip wheel >/dev/null

say "installing video-style-kit and dependencies (this may take a few minutes)…"
# `[webapp]` pulls in gradio/openai for webapp/app.py (the timeline
# editor UI) — not required for the CLI-only /video-create skill path,
# but installed by default so a fresh clone can use either without a
# separate manual pip install later.
python -m pip install -e ".[webapp]" 2>&1 | tail -3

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
# Claude Code reads ~/.claude/skills/<name>/SKILL.md, so registering as
# `video-create` makes the slash command `/video-create` available.
SKILL_DEST="${HOME}/.claude/skills/video-create"
mkdir -p "$(dirname "$SKILL_DEST")"
if [ -e "$SKILL_DEST" ] && [ ! -L "$SKILL_DEST" ]; then
    warn "Skill destination exists and is not a symlink: $SKILL_DEST"
    warn "Leaving it alone. Move it aside and re-run to symlink."
else
    rm -f "$SKILL_DEST"
    ln -s "$ROOT" "$SKILL_DEST"
    say "symlinked $SKILL_DEST -> $ROOT"
fi

# Clean up the legacy registration if it still points here.
LEGACY_SKILL="${HOME}/.claude/skills/video-style-kit"
if [ -L "$LEGACY_SKILL" ] && [ "$(readlink "$LEGACY_SKILL")" = "$ROOT" ]; then
    rm -f "$LEGACY_SKILL"
    say "removed legacy symlink $LEGACY_SKILL"
fi

# Avatar art is intentionally NOT bundled in the repo (licensing — see
# SKILL.md「配布時の準備」), so a fresh clone never has one yet. This is
# expected, not an error.
HAS_AVATAR=0
if [ -d "$ROOT/avatar/parts_v3" ] || [ -d "$ROOT/avatar/parts_v4" ]; then
    HAS_AVATAR=1
fi
if [ "$HAS_AVATAR" = "0" ]; then
    warn "no avatar found under avatar/ yet — create one before your first render"
fi

# ── Done ──────────────────────────────────────────────────────────────
say "done."

if [ "$HAS_AVATAR" = "1" ]; then
cat <<'OUT'

┌─────────────────────────────────────────────────────────────────────┐
│  /video-create is now registered for Claude Code.                   │
├─────────────────────────────────────────────────────────────────────┤
│  No Anthropic API key needed — Claude Code drives the editorial     │
│  step from inside your active session.                              │
│                                                                     │
│  Restart Claude Code, then try:                                     │
│    /video-create ~/Downloads/narration.mp3                          │
└─────────────────────────────────────────────────────────────────────┘
OUT
else
cat <<'OUT'

┌─────────────────────────────────────────────────────────────────────┐
│  Almost there — you need a character before your first render.      │
├─────────────────────────────────────────────────────────────────────┤
│  Avatar art isn't bundled in the repo (licensing). Create one:      │
│    ./.venv/bin/python -m webapp.app                                 │
│    → open ①キャラ作成 → ②背景作成 in the browser tab that opens     │
│                                                                     │
│  Once that's done, restart Claude Code and try:                     │
│    /video-create ~/Downloads/narration.mp3                          │
└─────────────────────────────────────────────────────────────────────┘
OUT
fi
