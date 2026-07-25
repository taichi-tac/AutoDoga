# assets/library — third-party credits

Bundled assets used by video-style-kit overlays.

## Sound effects (se/*.mp3)

Users provide their own SEs at install time — the paths below are the
_layout_ the pipeline expects. Bundled placeholders may exist for
development but should be replaced with properly-licensed audio before
publishing videos.

| File | Purpose | Notes |
|---|---|---|
| `buzzer_wrong.mp3` | negation (❌/🚫) | User-supplied `bubbu1.wav` currently in place |
| `bell_correct.mp3` | affirmation (⭕) | User-supplied `pinpon1.wav` currently in place |
| `mystery_chime.mp3` | insight (💡) | User-supplied inspiration clip currently in place |
| `surprise_sting.mp3` | surprise / mystery (❓) | User-supplied `驚く.mp3` currently in place |
| `bgm_ambient.mp3` | persistent BGM | User-supplied `Leadership.mp3` currently in place |

Track each SE's license in this table when you swap it. See SKILL.md
「配布時の準備」 for the distribution-time BGM/character setup flow.

## Twemoji (pictograms/*.svg)

- **Source**: https://github.com/twitter/twemoji
- **License**: [CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- **Copyright**: © 2020 Twitter, Inc and other contributors
- **Notes**: When a rendered video is distributed publicly, include
  “Emoji by Twemoji, licensed CC-BY 4.0” in your credits.

## unDraw (illustrations/*.svg)

- **Source**: https://undraw.co (via GitHub mirror `evo-mark/undraw-svg`)
- **License**: [unDraw open license](https://undraw.co/license) — free
  for commercial use, no attribution required.
- **Author**: Katerina Limpitsouni
- **Notes**: SVGs use a single accent colour so you can re-tint them
  by editing `fill="#6C63FF"` occurrences to your brand colour.

## Material Symbols (icons/*.svg)

- **Source**: https://github.com/marella/material-symbols
- **License**: [Apache License 2.0](http://www.apache.org/licenses/LICENSE-2.0)
- **Copyright**: © Google Fonts / Marella
- **Notes**: No attribution required, but keep the LICENSE file if
  redistributing.

## Additions

- Put brand-specific images in `assets/library/user/`. They're auto-listed
  in `manifest.json` on next `vsk video` run (see the pipeline).
- If you add more open-source packs (Undraw, Humaaans, OpenMoji, …), record
  their license here too.
