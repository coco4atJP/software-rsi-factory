"""Render, score, and verify the Software RSI Factory launch film (Full-Bleed Architectural Cinema v4)."""

import argparse
from pathlib import Path
import sys
import time
import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "studio"))
import stage as st  # noqa: E402

import design as d  # noqa: E402
import scenes  # noqa: E402

SFX = ROOT / "audio" / "sfx"
# Scott Buckley — Emergent (hybrid strings + dark synth crescendo -> serene cliff drop at +25.5s!)
MUSIC = ROOT / "audio" / "sb_emergent.mp3"
MUSIC_START = 168.5


def build_cues() -> list[st.Cue]:
    """Tactile physical foley synchronized to architectural impacts (zero SFX on final brand hold)."""
    return [
        st.Cue(str(SFX / "shutter_latch.wav"), 24, 41.0, 0.0, 0.16, -12.0, "Reload scanline wipe"),
        st.Cue(str(SFX / "seam_split.wav"), 54, 50.0, 0.0, 0.34, -10.0, "Cursor aperture expands"),
        st.Cue(str(SFX / "seam_split.wav"), 186, 50.0, 0.0, 0.32, -9.5, "Obsidian blade polarity flip"),
        st.Cue(str(SFX / "reject_thud.wav"), 324, 25.1, 0.0, 0.25, -8.5, "Attempt 1 rejected"),
        st.Cue(str(SFX / "shutter_latch.wav"), 404, 41.0, 0.0, 0.16, -11.0, "Split-flap false -> true"),
        st.Cue(str(SFX / "proof_tick.wav"), 418, 12.0, 0.0, 0.08, -16.0, "Gate 1 tests", pan=-0.3),
        st.Cue(str(SFX / "proof_tick.wav"), 426, 12.0, 0.0, 0.08, -16.0, "Gate 2 review", pan=0.0),
        st.Cue(str(SFX / "compile_lock.wav"), 434, 20.0, 0.0, 0.22, -12.0, "Gate 3 merged", pan=0.3),
        st.Cue(str(SFX / "seam_split.wav"), 480, 50.0, 0.0, 0.40, -7.5, "Tectonic hangar split"),
        st.Cue(str(SFX / "seam_split.wav"), 640, 50.0, 0.0, 0.32, -10.5, "Rail loom band switch", speed=1.22),
        st.Cue(str(SFX / "seam_split.wav"), 802, 50.0, 0.0, 0.36, -11.0, "4,200-particle Rust -> Wasm lift", speed=0.85),
        st.Cue(str(SFX / "compile_lock.wav"), 864, 20.0, 0.0, 0.30, -8.5, "WASM monolith crystallized"),
        st.Cue(str(SFX / "proof_tick.wav"), 946, 12.0, 0.0, 0.08, -16.0, "theorem admission", pan=0.4),
        st.Cue(str(SFX / "proof_tick.wav"), 970, 12.0, 0.0, 0.08, -16.0, "theorem modelCannotGrant", pan=0.4),
        st.Cue(str(SFX / "proof_tick.wav"), 994, 12.0, 0.0, 0.08, -16.0, "theorem noTargetSubstitution", pan=0.4),
        st.Cue(str(SFX / "proof_tick.wav"), 1018, 12.0, 0.0, 0.08, -16.0, "theorem stableAuthority", pan=0.4),
        st.Cue(str(SFX / "reject_thud.wav"), 1126, 25.1, 0.0, 0.28, -7.0, "Trust Boundary shatter BLOCKED"),
        st.Cue(str(SFX / "seam_split.wav"), 1232, 50.0, 0.0, 0.30, -11.0, "Boundary 90 deg rotation"),
        st.Cue(str(SFX / "proof_tick.wav"), 1288, 12.0, 0.0, 0.08, -13.5, "0.4ms Wasm intercept"),
        st.Cue(str(SFX / "compile_lock.wav"), 1318, 20.0, 0.0, 0.24, -11.0, "First-try merge", pan=0.25),
        st.Cue(str(SFX / "seam_split.wav"), 1390, 50.0, 0.0, 0.38, -9.5, "4,800-particle 2 -> 1 morph", speed=0.9),
        st.Cue(str(SFX / "compile_lock.wav"), 1442, 20.0, 0.0, 0.28, -9.0, "Monumental 1 locks"),
    ]


def build_ducks() -> list[tuple[int, float, float, float]]:
    return [
        (324, 0.08, 0.22, 3.0),
        (480, 0.10, 0.28, 3.5),
        (864, 0.08, 0.22, 2.5),
        (1126, 0.10, 0.32, 4.5),
        (1442, 0.08, 0.24, 3.0),
    ]


def render_stills() -> None:
    out_dir = ROOT / "work" / "stills_v4"
    out_dir.mkdir(parents=True, exist_ok=True)
    key_frames = [
        (14, "01_macro_editor"),
        (34, "02_scanline_dissolve"),
        (78, "03_cursor_aperture"),
        (148, "04_diagonal_thesis"),
        (216, "05_obsidian_thesis"),
        (348, "06_imax_reject"),
        (412, "07_split_flap_true"),
        (496, "08_tectonic_split"),
        (548, "09_hangar_design"),
        (654, "10_rail_loom_bands"),
        (710, "11_rail_loom_v2"),
        (830, "12_rust_wasm_particles"),
        (884, "13_wasm_monolith"),
        (1040, "14_vault_theorems"),
        (1134, "15_boundary_shatter"),
        (1240, "16_90deg_rotate"),
        (1296, "17_04ms_intercept"),
        (1414, "18_2to1_particles"),
        (1462, "19_monumental_one"),
        (1660, "20_serene_lockup"),
    ]
    tiles = []
    t0 = time.time()
    for fr, name in key_frames:
        img = scenes.scene(fr / d.FPS, fr)
        bgr = cv.cvtColor(img, cv.COLOR_RGB2BGR)
        cv.imwrite(str(out_dir / f"{name}_f{fr:04d}.png"), bgr)
        thumb = cv.resize(bgr, (480, 270), interpolation=cv.INTER_AREA)
        cv.putText(thumb, f"f{fr} {name}", (10, 26), cv.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv.LINE_AA)
        cv.putText(thumb, f"f{fr} {name}", (10, 26), cv.FONT_HERSHEY_SIMPLEX, 0.55, (235, 255, 80), 1, cv.LINE_AA)
        tiles.append(thumb)

    rows = [np.hstack(tiles[i : i + 4]) for i in range(0, len(tiles), 4)]
    sheet = np.vstack(rows)
    sheet_path = ROOT / "work" / "contact_sheet_v4.png"
    cv.imwrite(str(sheet_path), sheet)
    print(f"Rendered {len(key_frames)} v4 architectural stills in {time.time() - t0:.2f}s -> {sheet_path}")


def sample_schedule(t: float) -> int:
    """3-sample motion blur on fast architectural sweeps, wipes, and rotations; 1 on holds."""
    f = t * d.FPS
    if f >= 1626.0:
        return 1
    if (
        (22 <= f <= 108)
        or (186 <= f <= 216)
        or (264 <= f <= 336)
        or (390 <= f <= 450)
        or (480 <= f <= 520)
        or (634 <= f <= 680)
        or (1104 <= f <= 1168)
        or (1230 <= f <= 1262)
        or (1490 <= f <= 1546)
    ):
        return 3
    return 1


def render_movie(final: bool = True, threads: int = 6, tag: str = "cinema") -> None:
    out_dir = ROOT / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    pic_path = ROOT / "work" / (f"picture_{tag}.mp4" if final else "picture_preview.mp4")
    out_path = out_dir / ("software-rsi-factory-launch.mp4" if final else "preview.mp4")
    cues_log = ROOT / "work" / f"cues_{tag}.json"
    for p in (pic_path, out_path, cues_log):
        if p.exists():
            p.unlink()

    t0 = time.time()
    print(f"Rendering {'FINAL 1080p60 CINEMA v4' if final else 'PREVIEW'} ({d.DURATION}s, {d.TOTAL_FRAMES} frames)...")
    st.render(
        scenes.scene,
        str(pic_path),
        d.DURATION,
        width=d.W,
        height=d.H,
        fps=d.FPS,
        samples=sample_schedule if final else 1,
        shutter=0.42,
        crf=15 if final else 22,
        cuts=scenes.CUTS,
        threads=threads,
    )
    print(f"Picture rendered in {time.time() - t0:.1f}s -> {pic_path}")

    cues = build_cues()
    ducks = build_ducks()
    t1 = time.time()
    st.finish(
        str(pic_path),
        str(out_path),
        d.DURATION,
        d.FPS,
        bed=(str(MUSIC), MUSIC_START),
        cues=cues,
        ducks=ducks,
        fade=0.55,
        lufs=-14.5,
        log=str(cues_log),
    )
    print(f"Mixed & muxed in {time.time() - t1:.1f}s -> {out_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stills", action="store_true")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--threads", type=int, default=6)
    args = ap.parse_args()
    if args.stills:
        render_stills()
    elif args.preview:
        render_movie(final=False, threads=args.threads)
    elif args.final:
        render_movie(final=True, threads=args.threads)
    else:
        render_stills()
