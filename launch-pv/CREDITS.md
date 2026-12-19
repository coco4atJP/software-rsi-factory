# Credits & Disclosures — Software RSI Factory Launch PV

## Music
- **Emergent** by **Scott Buckley** — released under CC BY 4.0.
  - Website: https://www.scottbuckley.com.au/library/emergent/
  - License: https://creativecommons.org/licenses/by/4.0/
  - Usage notes: https://www.scottbuckley.com.au/library/using-this-music/
  - Edits: 30.0-second excerpt (`168.5s–198.5s`) aligned to 60 fps architectural transitions and the `25.5s` symphonic cliff drop, ducked lightly under key impacts, faded out naturally over the final 0.55s, loudness-normalized to −14.5 LUFS, and mixed with sound effects.

## Sound Effects
- **Holga shuttersound** (`Holga_shuttersound.ogg`) by Doitashimashite — Public Domain dedication on Wikimedia Commons.
  - Source: https://commons.wikimedia.org/wiki/File:Holga_shuttersound.ogg
  - Edits: Isolated mechanical shutter transient (`340ms–540ms`), high-pass filtered, trimmed, and aligned to visual cuts and state latches.
- **Computer keyboard** (`Computer_keyboard.ogg`) by russiandoll — Public Domain dedication on Wikimedia Commons.
  - Source: https://commons.wikimedia.org/wiki/File:Computer_keyboard.ogg
  - Edits: Single dry keystroke transient extracted, band-pass filtered, and aligned to UI button clicks.
- **Synthesized tactile foley** (`reject_thud.wav`, `seam_split.wav`, `proof_tick.wav`, `compile_lock.wav`): Original dry physical-impact transients generated via `make_sfx.py` specifically for this film.

## Typography
- **Noto Sans JP** (Variable Font, weights 480–700) — SIL Open Font License 1.1 (https://github.com/notofonts/noto-cjk).
- **Inter** (Variable Font, weights 400–650) — SIL Open Font License 1.1 (https://github.com/rsms/inter).
- **JetBrains Mono** (Variable Font, weights 400–750) — SIL Open Font License 1.1 (https://github.com/JetBrains/JetBrainsMono).

## Tooling
- Directed, composited, scored, and verified with **Cinetic v3 (`cinetic-studio`)** by Leonxlnx (MIT License, https://github.com/Leonxlnx/cinetic).

## Product Reconstruction & Scope Disclosure
- All product claims, code excerpts (`swarm/runtime.rs`, `lean/FactorySafety.lean`), design tokens (`src/http/dashboard.css`), orbital brand mark (`ICON_BRAND` in `src/http/dashboard.rs`), and the `editor/draft-lost` closed-loop scenario (`initial_attempts: 2` → `recurrence_attempts: 1`) are measured vector reconstructions grounded directly in `MU-Hackathon-26.12` (`main` @ `fd05968`).
- No real user data, credentials, or external production metrics are depicted. The notes-app scenario mirrors the repository's reproducible offline closed-loop demos (`examples/closed-loop/demo.py`, `evolution.py`, and `runtime_tools.py`).
