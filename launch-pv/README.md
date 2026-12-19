# Software RSI Factory — Launch PV (Cinetic v3)

A 30-second, 1920 × 1080 @ 60 fps full-bleed architectural launch film for **Software RSI Factory** (`MU-Hackathon-26.12`), built with **Cinetic v3 (`cinetic-studio`)** (`Skia` + `uHarfBuzz` + `OpenCV` + `NumPy` + `FFmpeg`).

## Deliverables
- **Final master**: [out/software-rsi-factory-launch.mp4](out/software-rsi-factory-launch.mp4) (1920 × 1080, 60 fps progressive Rec.709 H.264, 48 kHz stereo AAC, −14.5 LUFS, −3.5 dBTP)
- **Editable source**: [scenes.py](scenes.py), [design.py](design.py), [render.py](render.py), [make_sfx.py](make_sfx.py)
- **Direction & timing map**: [BRIEF.md](BRIEF.md), [edit.json](edit.json)
- **Credits & disclosures**: [CREDITS.md](CREDITS.md)

## Rebuild from a Clean Clone

1. Create a Python 3.13 environment and install Cinetic Studio dependencies:
```sh
uv venv launch-pv/.venv --python 3.13
uv pip install --python launch-pv/.venv/bin/python numpy scipy skia-python uharfbuzz opencv-python-headless
```

2. Fetch the CC BY 4.0 score (kept out of git; see [CREDITS.md](CREDITS.md)):
```sh
curl -sL "https://www.scottbuckley.com.au/library/wp-content/uploads/2019/11/sb_emergent.mp3" -o launch-pv/audio/sb_emergent.mp3
```

3. Render stills or rebuild the 1080p60 master:
```sh
# 20 key-beat stills + contact sheet (< 1s)
launch-pv/.venv/bin/python launch-pv/render.py --stills

# Full 1080p60 master with music & foley
launch-pv/.venv/bin/python launch-pv/render.py --final --threads 6
```

4. Run Cinetic v3 tempo & master verification:
```sh
launch-pv/.venv/bin/python launch-pv/studio/tempo.py launch-pv/out/software-rsi-factory-launch.mp4 --out launch-pv/work/pace.json --tail 2.5
launch-pv/.venv/bin/python launch-pv/studio/review.py launch-pv/out/software-rsi-factory-launch.mp4 \
  --fps 60 --size 1920x1080 --seconds 30 --max-peak -1 --web --launch \
  --edit launch-pv/edit.json --cues launch-pv/work/cues_cinema.json --html --out launch-pv/work/proof
```
