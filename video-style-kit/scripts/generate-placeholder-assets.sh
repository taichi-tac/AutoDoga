#!/usr/bin/env bash
# Generate placeholder SE / BGM via ffmpeg synthesis.
#
# These are NOT the final assets. They exist so the compose pipeline can be
# verified end-to-end without bundling third-party audio.
#
# Replace them with curated tracks from:
#   - OtoLogic (https://otologic.jp/)          CC BY 4.0, redistribution allowed
#   - 甘茶の音楽工房 (https://amachamusic.chagasi.com/) free commercial w/ credit
# See credits.txt for required attributions.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SE="$ROOT/assets/se"
BGM="$ROOT/assets/bgm/amacha"
mkdir -p "$SE" "$BGM"

say() { printf "\033[1;36m[assets]\033[0m %s\n" "$*"; }

# ── SE: short, attention-grabbing ──────────────────────────────────────
# pop_in (~150ms): short noise burst with quick fade — telop-in cue
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "anoisesrc=color=pink:duration=0.15:amplitude=0.6" \
    -af "afade=t=in:d=0.02,afade=t=out:st=0.05:d=0.1,highpass=f=1500" \
    -ar 48000 -ac 2 "$SE/pop_in.wav"
say "wrote pop_in.wav"

# ding (~300ms): sine bell, two harmonics
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=1760:duration=0.3:sample_rate=48000" \
    -f lavfi -i "sine=frequency=2640:duration=0.3:sample_rate=48000" \
    -filter_complex "[0:a][1:a]amix=inputs=2:normalize=0,afade=t=out:st=0.05:d=0.25,volume=0.7" \
    -ar 48000 -ac 2 "$SE/ding.wav"
say "wrote ding.wav"

# whoosh (~600ms): swept noise, scene-change cue
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "anoisesrc=color=brown:duration=0.6:amplitude=0.7" \
    -af "afade=t=in:d=0.1,afade=t=out:st=0.4:d=0.2,highpass=f=200,lowpass=f=4000" \
    -ar 48000 -ac 2 "$SE/whoosh.wav"
say "wrote whoosh.wav"

# thud (~250ms): low bass impact
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=80:duration=0.25:sample_rate=48000" \
    -af "afade=t=out:st=0.05:d=0.2,volume=1.0" \
    -ar 48000 -ac 2 "$SE/thud.wav"
say "wrote thud.wav"

# soft_chime (~700ms): gentle chime for education preset
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=880:duration=0.7:sample_rate=48000" \
    -af "afade=t=out:st=0.1:d=0.6,volume=0.5" \
    -ar 48000 -ac 2 "$SE/soft_chime.wav"
say "wrote soft_chime.wav"

# ping (~200ms): callout marker
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=2200:duration=0.2:sample_rate=48000" \
    -af "afade=t=out:st=0.03:d=0.17,volume=0.6" \
    -ar 48000 -ac 2 "$SE/ping.wav"
say "wrote ping.wav"

# fanfare (~800ms): for gaming win
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=523:duration=0.2" \
    -f lavfi -i "sine=frequency=659:duration=0.2" \
    -f lavfi -i "sine=frequency=784:duration=0.4" \
    -filter_complex "[0]adelay=0|0[a];[1]adelay=180|180[b];[2]adelay=360|360[c];[a][b][c]amix=inputs=3:normalize=0,afade=t=out:st=0.6:d=0.2" \
    -ar 48000 -ac 2 "$SE/fanfare.wav"
say "wrote fanfare.wav"

# buzz (~400ms): for gaming fail
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=120:duration=0.4:sample_rate=48000" \
    -af "tremolo=f=25:d=0.6,afade=t=out:st=0.25:d=0.15,volume=0.6" \
    -ar 48000 -ac 2 "$SE/buzz.wav"
say "wrote buzz.wav"

# ── BGM: looped low-volume bed ─────────────────────────────────────────
# calm_loop_01 (~120s): C major arpeggio
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=262:duration=120" \
    -f lavfi -i "sine=frequency=330:duration=120" \
    -f lavfi -i "sine=frequency=392:duration=120" \
    -filter_complex "[0:a][1:a][2:a]amix=inputs=3:normalize=1,volume=0.25,afade=t=in:d=2:duration=2" \
    -ar 48000 -ac 2 -c:a libmp3lame -b:a 192k "$BGM/calm_loop_01.mp3"
say "wrote bgm/amacha/calm_loop_01.mp3"

# study_loop_01: lower octave variant
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=196:duration=120" \
    -f lavfi -i "sine=frequency=247:duration=120" \
    -filter_complex "[0:a][1:a]amix=inputs=2:normalize=1,volume=0.2" \
    -ar 48000 -ac 2 -c:a libmp3lame -b:a 192k "$BGM/study_loop_01.mp3"
say "wrote bgm/amacha/study_loop_01.mp3"

# upbeat_loop_01: pulsing for gaming
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=440:duration=120" \
    -af "tremolo=f=3:d=0.4,volume=0.3" \
    -ar 48000 -ac 2 -c:a libmp3lame -b:a 192k "$BGM/upbeat_loop_01.mp3"
say "wrote bgm/amacha/upbeat_loop_01.mp3"

# warm_loop_01: gentle for cooking
ffmpeg -y -hide_banner -loglevel error \
    -f lavfi -i "sine=frequency=349:duration=120" \
    -f lavfi -i "sine=frequency=440:duration=120" \
    -filter_complex "[0:a][1:a]amix=inputs=2:normalize=1,volume=0.22" \
    -ar 48000 -ac 2 -c:a libmp3lame -b:a 192k "$BGM/warm_loop_01.mp3"
say "wrote bgm/amacha/warm_loop_01.mp3"

say "done. all placeholders generated."
echo
echo "To replace with real assets:"
echo "  1) Download from OtoLogic (CC BY 4.0)        https://otologic.jp/"
echo "  2) Download from 甘茶の音楽工房 (credit req) https://amachamusic.chagasi.com/"
echo "  3) Drop matching filenames into assets/se/ and assets/bgm/amacha/"
echo "  4) Update credits.txt with the actual track names"
