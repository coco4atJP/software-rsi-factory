"""Ground-up full-bleed architectural launch film for Software RSI Factory (Cinetic Studio v3).

Zero boxed card slide decks. Every shot uses the full 1920x1080 frame as a kinetic
architectural stage with extreme scale shifts, physical handoffs, and real Cinetic
fx.Transfer (4,000+ ink particle morphs), fx.split, fx.bands, and fx.spill.
Calm, punctuation-free Japanese copy with restrained English technical accents.
"""

from functools import lru_cache
from math import cos, pi, radians, sin
from pathlib import Path
import sys
import cv2 as cv
import numpy as np
import skia as sk

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "studio"))
import fx  # noqa: E402
import stage as st  # noqa: E402

import design as d  # noqa: E402


# ---------------------------------------------------------------------------
# Precomputed Raster Alpha Plates for Genuine fx.Transfer Particle Morphs
# ---------------------------------------------------------------------------
def _alpha_from_draw(w: int, h: int, draw_fn) -> np.ndarray:
    surf = sk.Surface(w, h)
    c = surf.getCanvas()
    c.clear(0)
    draw_fn(c)
    info = sk.ImageInfo.Make(w, h, sk.ColorType.kRGBA_8888_ColorType, sk.AlphaType.kPremul_AlphaType)
    buf = np.empty((h, w, 4), dtype=np.uint8)
    surf.readPixels(info, buf, w * 4, 0, 0)
    return buf[:, :, 3].astype(np.float32) / 255.0


@lru_cache(maxsize=1)
def _rust_to_wasm_transfer():
    """4,200-particle fx.Transfer from real Rust shared_save code -> monumental WASM mark."""
    cw, ch = 1520, 620
    # Crop origin on 1920x1080 canvas: (200, 260)
    alpha_rust = _alpha_from_draw(
        cw,
        ch,
        lambda c: (
            d.draw_text(c, "fn shared_save(data: &[u8]) -> bool", 60, 175, 42, d.PAPER, mono=True, wght=650),
            d.draw_text(c, '  w == b"\\"per_note\\": false"', 60, 285, 48, d.PAPER, mono=True, wght=700),
            d.draw_text(c, "if pt == 1 && shared_save(data) { return 1; }", 60, 395, 40, d.PAPER, mono=True, wght=620),
        ),
    )

    def draw_wasm_monolith(c: sk.Canvas) -> None:
        # Giant architectural WASM glyph + hex lattice frame
        d.draw_text(c, "WASM", cw * 0.5, ch * 0.44, 210, d.PAPER, mono=True, wght=750, tracking=0.06, align=0.5, center_ink=True)
        # Architectural bracket frame around WASM
        p = d.stroke(d.PAPER, 8.0)
        c.drawLine(340, 96, 1180, 96, p)
        c.drawLine(340, 466, 1180, 466, p)
        d.draw_text(c, "runtime_v2.wasm  ·  256 KiB  ·  0 imports", cw * 0.5, 520, 30, d.PAPER, mono=True, wght=600, align=0.5, center_ink=True)

    alpha_wasm = _alpha_from_draw(cw, ch, draw_wasm_monolith)
    tr = fx.Transfer(alpha_rust, alpha_wasm, count=4200, bend=(95, -55), spread=18, stagger=0.28, seed=2612)
    return tr, (200, 260, cw, ch)


@lru_cache(maxsize=1)
def _two_to_one_transfer():
    """4,800-particle fx.Transfer from monumental 640px '2' -> monumental 640px '1'."""
    cw, ch = 1000, 740
    # Crop origin on 1920x1080 canvas: (460, 110)
    alpha_2 = _alpha_from_draw(
        cw,
        ch,
        lambda c: d.draw_text(c, "2", cw * 0.5, ch * 0.52, 620, d.PAPER, wght=600, align=0.5, center_ink=True, tnum=True),
    )
    alpha_1 = _alpha_from_draw(
        cw,
        ch,
        lambda c: d.draw_text(c, "1", cw * 0.5, ch * 0.52, 620, d.PAPER, wght=640, align=0.5, center_ink=True, tnum=True),
    )
    tr = fx.Transfer(alpha_2, alpha_1, count=4800, bend=(110, -45), spread=22, stagger=0.30, seed=101)
    return tr, (460, 110, cw, ch)


@lru_cache(maxsize=2)
def _boundary_wall_mask() -> np.ndarray:
    m = np.zeros((d.H, d.W), dtype=np.float32)
    m[:, 950:970] = 1.0
    return m


@lru_cache(maxsize=2)
def _left_chasm_mask() -> np.ndarray:
    m = np.zeros((d.H, d.W), dtype=np.float32)
    m[:, 640:960] = np.linspace(0.0, 1.0, 320, dtype=np.float32)[None, :]
    return m


@lru_cache(maxsize=2)
def _brand_bloom_mask() -> np.ndarray:
    y, x = np.ogrid[: d.H, : d.W]
    return np.clip(1.0 - np.hypot(x - d.W * 0.5, y - 412.0) / 110.0, 0.0, 1.0).astype(np.float32)


def _composite_alpha_crop(plate: np.ndarray, mask: np.ndarray, origin_xy: tuple[int, int], rgb: tuple[int, int, int]) -> np.ndarray:
    ox, oy = origin_xy
    h, w = mask.shape
    out = plate.copy()
    sub = out[oy : oy + h, ox : ox + w].astype(np.float32)
    a = np.clip(mask, 0.0, 1.0)[..., None]
    fg = np.array(rgb, dtype=np.float32)[None, None, :]
    out[oy : oy + h, ox : ox + w] = np.clip(sub * (1.0 - a) + fg * a, 0, 255).astype(np.uint8)
    return out


# ---------------------------------------------------------------------------
# ACT 0 (f 0..108 | 0.0s–1.8s): EXTREME MACRO — Vanishing Cursor -> Full-Screen Wipe
# ---------------------------------------------------------------------------
def act_0_macro_vanish(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    scan_p = st.travel(f, 22.0, 42.0)
    wiped = f >= 24.0
    dissolve_p = d.prog(f, 24.0, 62.0)
    # Single 6px cursor widens into a full-bleed 1920px aperture carrying editor/draft-lost!
    aperture_p = st.travel(f, 52.0, 106.0)

    def draw(c: sk.Canvas) -> None:
        c.clear(d.col(d.CHALK))

        # Subtle monumental drafting guide lines gliding slowly across full bleed
        g_p = d.stroke(d.INK, 1.0, 0.055)
        ox = (t * 28.0) % 120.0
        for x in np.arange(-120 + ox, d.W + 120, 120):
            c.drawLine(float(x), 0, float(x), d.H, g_p)
        c.drawLine(0, 140, d.W, 140, d.stroke(d.INK, 1.2, 0.14))
        c.drawLine(0, 940, d.W, 940, d.stroke(d.INK, 1.2, 0.14))

        # Top coordinate strip (pure editorial, zero window chrome!)
        d.draw_text(c, "notes / launch-plan.md", 120, 100, 22, d.INK_MUTED, mono=True, wght=520)
        st_txt = "RELOAD · 0 BYTES" if wiped else "DRAFT · 412 BYTES"
        d.draw_text(c, st_txt, d.W - 120, 100, 22, d.ORANGE if wiped else d.INK_SOFT, mono=True, wght=600, align=1.0)

        # Macro full-bleed draft typography (400% inside the editor, zero card frame!)
        cam_push = st.zoom(1.00, 1.14, st.travel(f, 0.0, 52.0))
        c.save()
        c.translate(d.W * 0.5, d.H * 0.5)
        c.scale(cam_push, cam_push)
        c.translate(-d.W * 0.5, -d.H * 0.5)

        if f < 40.0:
            # Reveal clip above/below descending scanline
            scan_y = 140.0 + 800.0 * scan_p
            c.save()
            if wiped:
                c.clipRect(sk.Rect.MakeLTRB(0, scan_y, d.W, d.H))
            d.draw_text(c, "ノート単位の永続保存を実装する", 160, 490, 74, d.INK, jp=True, wght=580)
            d.draw_text(c, "再読み込み後も下書きを失わない設計へ", 160, 594, 46, d.INK_SOFT, jp=True, wght=480)
            c.restore()

            # Blazing full-width reload scanline
            if wiped:
                c.drawRect(sk.Rect.MakeXYWH(0, scan_y - 4, d.W, 8), d.fill(d.ORANGE, 0.92))
                c.drawRect(sk.Rect.MakeXYWH(0, scan_y - 36, d.W, 36), d.fill(d.ORANGE, 0.14))

        if wiped:
            d.draw_dissolve_particles(c, 160, 420, 1340, 210, dissolve_p, d.ORANGE, seed=99)
            if f < 78.0:
                d.draw_text(c, "下書きが消失", 160, 520, 68, d.ORANGE, jp=True, wght=600, alpha=min(1.0, (f - 28.0) / 8.0) * (1.0 - d.prog(f, 58, 76)))

        c.restore()

        # The blinking cursor | physically expands from 6px -> 1,920px full-bleed crimson/carbon aperture!
        if aperture_p <= 0.001:
            blink = 1.0 if int(f / 9) % 2 == 0 else 0.2
            cx = 160.0 if wiped else 1280.0
            c.drawRect(sk.Rect.MakeXYWH(cx, 446, 6.0, 96.0), d.fill(d.ORANGE if wiped else d.COBALT, blink))
        else:
            # Smooth exponential width expansion centered on (960, 540), starting from x=160
            w_ap = 8.0 + (d.W + 120.0) * (aperture_p ** 1.8)
            cx_ap = st.mix(160.0, d.W * 0.5, d.ease_out(aperture_p, 2.2))
            left = cx_ap - w_ap * 0.5
            c.save()
            c.clipRect(sk.Rect.MakeXYWH(left, 0, w_ap, d.H))
            # Inside the expanding aperture: stark Carbon + blazing probe alert + giant alert text!
            c.clear(d.col(d.INK))
            c.drawRect(sk.Rect.MakeXYWH(left, 0, 10, d.H), d.fill(d.ORANGE))
            c.drawRect(sk.Rect.MakeXYWH(left + w_ap - 10, 0, 10, d.H), d.fill(d.ORANGE))
            # Giant probe telemetry already sitting inside the incoming world!
            d.draw_text(c, "PROBE FINDING  ·  RELOAD", d.W * 0.5, 410, 22, d.ORANGE, mono=True, wght=650, tracking=0.18, align=0.5, center_ink=True)
            d.draw_text(c, "editor/draft-lost", d.W * 0.5, 540, 118, d.PAPER, mono=True, wght=650, tracking=-0.02, align=0.5, center_ink=True)
            d.draw_text(c, "0 bytes recovered", d.W * 0.5, 650, 26, d.CHASSIS_MUTED, mono=True, wght=500, align=0.5, center_ink=True)
            c.restore()

    return d.render_surface(draw)


# ---------------------------------------------------------------------------
# ACT 1 (f 108..264 | 1.8s–4.4s): MONUMENTAL ARCHITECTURAL PLANES — Dual Thesis
# ---------------------------------------------------------------------------
def act_1_monumental_thesis(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    dark = frame >= 186

    def draw(c: sk.Canvas) -> None:
        if not dark:
            # Full-bleed Chalk cleaved by colossal sweeping diagonal architectural planes!
            c.clear(d.col(d.CHALK))
            p = st.travel(f, 108.0, 186.0)
            # Giant diagonal light & shadow planes moving in opposite directions across all 1920px
            c.save()
            c.translate(d.W * 0.5, d.H * 0.5)
            c.rotate(-14.0 + p * 6.0)
            shift = st.mix(-360.0, 280.0, p)
            c.drawRect(sk.Rect.MakeXYWH(-1400 + shift, -900, 1080, 1800), d.fill("EAE6DA"))
            c.drawRect(sk.Rect.MakeXYWH(360 - shift * 0.7, -900, 900, 1800), d.fill(d.PAPER, 0.75))
            c.drawLine(-1400 + shift + 1080, -900, -1400 + shift + 1080, 900, d.stroke(d.INK, 2.0, 0.16))
            c.restore()

            # Colossal subtle background numeral "01" sweeping slowly behind the thesis
            d.draw_text(c, "01", st.mix(320, 440, p), 560, 560, d.INK, alpha=0.045, wght=600, align=0.5, center_ink=True, tnum=True)

            # Scale sweep on the thesis
            z = st.zoom(0.92, 1.07, p)
            c.save()
            c.translate(d.W * 0.5, d.H * 0.5)
            c.scale(z, z)
            c.translate(-d.W * 0.5, -d.H * 0.5)
            d.draw_bilingual_header(
                c,
                ["フィードバックが", "製品を", "直す"],
                [110, 118, 126],
                "FEEDBACK FIXES THE PRODUCT",
                f,
                y=540,
                jp_size=94,
                en_size=21,
                jp_color=d.INK,
                en_color=d.INK_SOFT,
                kicker="01 // PRODUCT LOOP",
                kicker_color=d.INK_MUTED,
                wght=600,
            )
            c.restore()
        else:
            # Vertical obsidian hangar-blade wipe from center outward (f 186..198)!
            open_p = d.ease_out(d.prog(f, 186.0, 198.0), 3.4)
            p2 = st.travel(f, 186.0, 264.0)
            c.clear(d.col(d.CHALK))

            w_dark = d.W * open_p
            x_left = (d.W - w_dark) * 0.5
            c.save()
            c.clipRect(sk.Rect.MakeXYWH(x_left, 0, w_dark, d.H))
            c.clear(d.col(d.INK))

            # Vast rotating celestial orbital ribbons filling the entire frame!
            for rad_x, rad_y, deg0, spd, col_h, sw, al in (
                (1120, 460, -34, 16, d.LIME, 3.0, 0.28),
                (960, 390, 38, -12, d.PAPER, 1.8, 0.14),
                (1360, 580, -18, 8, d.LIME, 1.2, 0.12),
            ):
                c.save()
                c.translate(d.W * 0.5, d.H * 0.5)
                c.rotate(deg0 + p2 * spd)
                c.drawOval(sk.Rect.MakeLTRB(-rad_x, -rad_y, rad_x, rad_y), d.stroke(col_h, sw, al))
                c.restore()

            # Colossal ghost "02" drifting across right-center
            d.draw_text(c, "02", st.mix(1600, 1480, p2), 560, 560, d.LIME, alpha=0.06, wght=600, align=0.5, center_ink=True, tnum=True)

            # Grand pullback-to-surge scale choreography
            slam = d.ease_out(d.prog(f, 186.0, 210.0), 3.6)
            z = st.zoom(1.24, 0.98, slam) * st.zoom(0.98, 1.07, p2)
            c.save()
            c.translate(d.W * 0.5, d.H * 0.5)
            c.scale(z, z)
            c.translate(-d.W * 0.5, -d.H * 0.5)
            d.draw_bilingual_header(
                c,
                ["失敗が", "工場を", "進化させる"],
                [188, 196, 204],
                "FAILURES UPGRADE THE FACTORY",
                f,
                y=540,
                jp_size=98,
                en_size=21,
                jp_color=d.PAPER,
                en_color=d.CHASSIS_MUTED,
                accent_group=2,
                accent_hex=d.LIME,
                accent_peak_f=-1.0,
                kicker="02 // SELF-EVOLVING FACTORY",
                kicker_color=d.LIME,
                wght=620,
            )
            c.restore()

            # Crisp lime blade edges during the 12-frame wipe
            if open_p < 0.99:
                c.drawRect(sk.Rect.MakeXYWH(x_left, 0, 5, d.H), d.fill(d.LIME))
                c.drawRect(sk.Rect.MakeXYWH(x_left + w_dark - 5, 0, 5, d.H), d.fill(d.LIME))
            c.restore()

    return d.render_surface(draw)


# ---------------------------------------------------------------------------
# ACT 2 (f 264..480 | 4.4s–8.0s): FULL-BLEED IMAX CODE MONOLITH — Reject -> Flip -> Fault
# ---------------------------------------------------------------------------
def act_2_imax_diff_and_flip(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    rej_p = d.ease_out(d.prog(f, 324.0, 342.0), 3.8)
    flip_p = d.ease_in_out(d.prog(f, 392.0, 418.0))
    flipped = flip_p >= 0.5
    gate1 = d.ease_out(d.prog(f, 416.0, 430.0), 3.4)
    gate2 = d.ease_out(d.prog(f, 424.0, 438.0), 3.4)
    gate3 = d.ease_out(d.prog(f, 432.0, 446.0), 3.4)
    seam_p = d.ease_in_out(d.prog(f, 452.0, 480.0))

    # Full-bleed horizontal camera track racing across the giant code line!
    pan_x = st.mix(220.0, 0.0, st.travel(f, 264.0, 326.0))
    zoom_c = st.zoom(1.16, 1.00, st.travel(f, 264.0, 336.0)) * st.zoom(1.00, 1.06, st.travel(f, 392.0, 480.0))

    def draw(c: sk.Canvas) -> None:
        c.clear(d.col(d.INK))

        # Full-bleed horizontal structural lanes (NO boxed window!)
        c.save()
        c.translate(d.W * 0.5 + pan_x, d.H * 0.5)
        c.scale(zoom_c, zoom_c)
        c.translate(-d.W * 0.5, -d.H * 0.5)

        # Parallax neighboring diff lines spanning all 1920px
        d.draw_text(c, '-   "persist": false,', 150, 310, 56, "4A3532", mono=True, wght=500)
        d.draw_text(c, '+   "persist": true,', 150, 404, 56, "2E5B45", mono=True, wght=500)
        d.draw_text(c, '    "route": "editor/draft-lost"', 150, 740, 42, "3A414C", mono=True, wght=480)

        # HERO FULL-BLEED DIFF BAND (y = 450..630, spanning ALL 1920px edge-to-edge!)
        band_col = d.EMERALD if flipped else (d.ORANGE if rej_p > 0.1 else "28303D")
        band_a = 0.24 if flipped else (0.14 + 0.26 * rej_p)
        c.drawRect(sk.Rect.MakeXYWH(-200, 452, d.W + 400, 176), d.fill(band_col, band_a))
        c.drawLine(-200, 452, d.W + 200, 452, d.stroke(band_col, 3.0, 0.9))
        c.drawLine(-200, 628, d.W + 200, 628, d.stroke(band_col, 3.0, 0.9))

        # Giant IMAX-scale code text!
        d.draw_text(c, '+  "per_note":', 150, 568, 96, d.PAPER, mono=True, wght=600)

        # Split-flap mechanical shutter flip: FALSE -> TRUE locked to exact baseline y=568!
        val_x = 1040.0
        val_cy = 540.0
        if not flipped:
            sy = max(0.02, 1.0 - flip_p * 2.0)
            c.save()
            c.translate(val_x, val_cy)
            c.scale(1.0, sy)
            c.translate(-val_x, -val_cy)
            d.draw_text(c, "false", val_x, 568.0, 104, d.ORANGE, mono=True, wght=740, center_ink=False)
            c.restore()
        else:
            sy = max(0.02, (flip_p - 0.5) * 2.0)
            c.save()
            c.translate(val_x, val_cy)
            c.scale(1.0, sy)
            c.translate(-val_x, -val_cy)
            d.draw_text(c, "true", val_x, 568.0, 104, d.EMERALD, mono=True, wght=740, center_ink=False)
            c.restore()

        c.restore()

        # Top architectural status strip (calm, punctuation-free)
        if f >= 324.0 and f < 394.0:
            a_top = d.ease_out(d.prog(f, 324.0, 336.0), 3.0) * (1.0 - d.prog(f, 384.0, 394.0))
            d.draw_bilingual_header(
                c,
                ["初回の修正を", "差し戻す"],
                [324, 332],
                "ATTEMPT 01  ·  REJECTED BY INDEPENDENT REVIEW",
                f,
                y=128,
                jp_size=64,
                en_size=17,
                jp_color=d.PAPER,
                en_color=d.CHASSIS_MUTED,
                accent_group=1,
                accent_hex=d.ORANGE,
                accent_peak_f=-1.0,
                wght=600,
                alpha_mul=a_top,
            )

        # Bottom full-width crimson rejection slab slamming in from bottom edge (f 324..394)
        if rej_p > 0.01 and not flipped:
            bar_a = rej_p * (1.0 - d.prog(f, 386.0, 396.0))
            by = d.H - 120.0 * bar_a
            c.drawRect(sk.Rect.MakeXYWH(0, by, d.W, 120), d.fill(d.ORANGE, 0.94 * bar_a))
            d.draw_text(c, "REJECTED", 120, by + 68, 28, d.INK, mono=True, wght=750, tracking=0.14, alpha=bar_a)
            d.draw_text(c, "独立レビュー  別ノートの上書きを検出  storage へ再割り当て", 340, by + 70, 26, d.PAPER, jp=True, wght=580, alpha=bar_a)

        # Three full-width emerald verification ribbons sweeping left-to-right across all 1920px!
        if flipped:
            ribbons = [
                ("01  独立テスト通過", "2/2 notes restored", gate1, 820),
                ("02  独立レビュー通過", "0 overwrites", gate2, 892),
                ("03  factory/integration 統合完了", "storage · attempt 2", gate3, 964),
            ]
            for label, sub, gp, ry in ribbons:
                if gp > 0.01:
                    rw = d.W * gp
                    c.drawRect(sk.Rect.MakeXYWH(0, ry, rw, 58), d.fill("0F261C", 0.95))
                    c.drawRect(sk.Rect.MakeXYWH(0, ry, 10, 58), d.fill(d.EMERALD))
                    c.drawLine(0, ry, rw, ry, d.stroke(d.EMERALD, 1.5, 0.55))
                    d.draw_text(c, label, 48, ry + 38, 24, d.PAPER, jp=True, wght=580, alpha=gp)
                    d.draw_text(c, sub, d.W - 48, ry + 37, 20, d.LIME, mono=True, wght=550, align=1.0, alpha=gp)

        # Razor-sharp horizontal fault line charging edge-to-edge right before f=480 tectonic split!
        if seam_p > 0.01:
            sw = d.W * seam_p
            x0 = (d.W - sw) * 0.5
            c.drawRect(sk.Rect.MakeXYWH(x0, d.H * 0.5 - 5, sw, 10), d.fill(d.LIME, seam_p))
            c.drawRect(sk.Rect.MakeXYWH(x0, d.H * 0.5 - 2, sw, 4), d.fill(d.PAPER, seam_p))

    return d.render_surface(draw)


# ---------------------------------------------------------------------------
# ACT 3 (f 480..600 | 8.0s–10.0s): TECTONIC SEAM SPLIT (fx.split) INTO DARK ENGINE
# ---------------------------------------------------------------------------
def _act_3_engine_core(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    p = st.travel(f, 480.0, 600.0)

    def draw(c: sk.Canvas) -> None:
        c.clear(d.col(d.CHASSIS_DEEP))

        # Full-bleed horizontal architectural slats sweeping outward from center!
        for i in range(-6, 7):
            dist = abs(i)
            y = d.H * 0.5 + i * (74.0 + 28.0 * p)
            a = max(0.03, 0.20 - dist * 0.025)
            c.drawLine(0, y, d.W, y, d.stroke(d.LIME if i in (-1, 1) else d.PAPER, 1.6 if dist <= 1 else 1.0, a))
            # Moving horizontal pulse bar on alternating slats
            if i != 0:
                dir_s = 1 if i % 2 == 0 else -1
                bx = ((t * 520.0 * dir_s + i * 310.0) % (d.W + 300.0)) - 150.0
                c.drawRect(sk.Rect.MakeXYWH(bx, y - 2, 180.0, 4.0), d.fill(d.LIME if dist <= 2 else d.COBALT, 0.45))

        # Grand forward scale surge through the hangar doors
        z = st.zoom(0.84, 1.08, p)
        c.save()
        c.translate(d.W * 0.5, d.H * 0.5)
        c.scale(z, z)
        c.translate(-d.W * 0.5, -d.H * 0.5)
        d.draw_bilingual_header(
            c,
            ["差し戻しを", "次の設計へ"],
            [488, 498],
            "FROM REJECTION TO DESIGN",
            f,
            y=540,
            jp_size=96,
            en_size=21,
            jp_color=d.PAPER,
            en_color=d.CHASSIS_MUTED,
            accent_group=1,
            accent_hex=d.LIME,
            accent_peak_f=-1.0,
            wght=600,
        )
        c.restore()

    return d.render_surface(draw)


def act_3_tectonic_split(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    inside = _act_3_engine_core(t, frame)
    if f < 514.0:
        p = st.travel(f, 480.0, 514.0)
        old = act_2_imax_diff_and_flip(479.5 / d.FPS, 479)
        return fx.split(old, inside, p, pivot=0.50, axis="y", bend=0.38, roll=0.28)
    return inside


# ---------------------------------------------------------------------------
# ACT 4 (f 600..750 | 10.0s–12.5s): FULL-BLEED KINETIC RAIL LOOM (fx.bands!)
# ---------------------------------------------------------------------------
def _draw_rail_loom(t: float, f: float, rewired: bool) -> np.ndarray:
    def draw(c: sk.Canvas) -> None:
        c.clear(d.col(d.INK))

        # 5 Full-Bleed Edge-to-Edge Architectural Rail Tracks (y: 0..1080, NO BOXED CARDS!)
        # Track 0 (y 0..190): Header Track
        c.drawRect(sk.Rect.MakeXYWH(0, 0, d.W, 190), d.fill("0E1116"))
        c.drawLine(0, 190, d.W, 190, d.stroke(d.CHASSIS_LINE, 2.0))
        d.draw_bilingual_header(
            c,
            ["Swarmの編成を", "組み替える"],
            [602, 612],
            "REORGANIZE THE SWARM  ·  topology.json",
            f,
            y=84,
            jp_size=56,
            en_size=16,
            jp_color=d.PAPER,
            en_color=d.CHASSIS_MUTED,
            accent_group=1,
            accent_hex=d.LIME if rewired else d.PAPER,
            accent_peak_f=-1.0 if rewired else None,
            wght=600,
        )

        # Track 1 (y 190..380): TESTING
        c.drawRect(sk.Rect.MakeXYWH(0, 190, d.W, 190), d.fill("14181F"))
        c.drawLine(0, 380, d.W, 380, d.stroke(d.CHASSIS_LINE, 1.8))
        d.draw_text(c, "01 // TESTING", 84, 260, 19, d.CHASSIS_MUTED, mono=True, wght=600, tracking=0.12)
        d.draw_text(c, "qa / regression" if rewired else "probe / tester", 84, 326, 46, d.PAPER if rewired else d.CHASSIS_MUTED, mono=True, wght=600)
        d.draw_text(c, "reload · read", d.W - 84, 300, 22, d.CHASSIS_MUTED, mono=True, wght=500, align=1.0)

        # Track 2 (y 380..680 — HERO PRIMARY RAIL, 300px tall!): ENGINEERING PRIMARY
        hero_bg = "162417" if rewired else "261513"
        hero_acc = d.LIME if rewired else d.ORANGE
        c.drawRect(sk.Rect.MakeXYWH(0, 380, d.W, 300), d.fill(hero_bg))
        c.drawRect(sk.Rect.MakeXYWH(0, 380, 14, 300), d.fill(hero_acc))
        c.drawLine(0, 380, d.W, 380, d.stroke(hero_acc, 3.0))
        c.drawLine(0, 680, d.W, 680, d.stroke(hero_acc, 3.0))

        # High-speed horizontal light rails racing across all 1920px of the primary track!
        for k in range(6):
            rx = ((t * (1450.0 if rewired else 620.0) + k * 360.0) % (d.W + 320.0)) - 220.0
            c.drawRect(sk.Rect.MakeXYWH(rx, 660, 200, 6), d.fill(hero_acc, 0.85))
            c.drawRect(sk.Rect.MakeXYWH(rx * 0.8, 392, 120, 3), d.fill(d.PAPER, 0.35))

        d.draw_text(c, "02 // ENGINEERING  ·  PRIMARY SLOT 0", 84, 456, 21, hero_acc, mono=True, wght=700, tracking=0.14)
        hero_name = "persistence  /  storage + integration" if rewired else "ui  /  frontend"
        d.draw_text(c, hero_name, 84, 568, 72, d.PAPER, mono=True, wght=680)
        status_r = "PRIMARY ROUTE  ·  +1 FIXED · 0 REGRESSIONS" if rewired else "REJECTED ON ATTEMPT 1"
        d.draw_text(c, status_r, 84, 632, 22, hero_acc, mono=True, wght=600, tracking=0.06)

        # Track 3 (y 680..870): SECONDARY SIDING
        c.drawRect(sk.Rect.MakeXYWH(0, 680, d.W, 190), d.fill("13171D"))
        c.drawLine(0, 870, d.W, 870, d.stroke(d.CHASSIS_LINE, 1.8))
        d.draw_text(c, "03 // ENGINEERING  ·  SLOT 1", 84, 748, 19, d.CHASSIS_MUTED, mono=True, wght=600, tracking=0.12)
        d.draw_text(c, "ui / frontend" if rewired else "persistence / storage", 84, 816, 44, d.CHASSIS_MUTED, mono=True, wght=550)

        # Track 4 (y 870..1080): FEEDBACK
        c.drawRect(sk.Rect.MakeXYWH(0, 870, d.W, 210), d.fill("101319"))
        d.draw_text(c, "04 // FEEDBACK", 84, 942, 19, d.COBALT, mono=True, wght=650, tracking=0.12)
        d.draw_text(c, "intake / observability" if rewired else "intake / triage", 84, 1008, 42, d.PAPER if rewired else d.CHASSIS_MUTED, mono=True, wght=580)
        d.draw_text(c, "topology v2 active" if rewired else "topology v1 default", d.W - 84, 986, 22, d.LIME if rewired else d.CHASSIS_MUTED, mono=True, wght=600, align=1.0)

    return d.render_surface(draw)


def act_4_rail_loom(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    if f < 636.0:
        return _draw_rail_loom(t, f, rewired=False)
    if f < 676.0:
        p = st.travel(f, 636.0, 676.0)
        old = _draw_rail_loom(t, f, rewired=False)
        new = _draw_rail_loom(t, f, rewired=True)
        # Authentic Cinetic fx.bands along exact track boundaries [190, 380, 680, 870]!
        return fx.bands(old, new, p, cuts=[190, 380, 680, 870], order=[0.4, 0.15, 0.0, 0.22, 0.35], lag=0.40, blur=38, direction=-1)
    return _draw_rail_loom(t, f, rewired=True)


# ---------------------------------------------------------------------------
# ACT 5 (f 750..930 | 12.5s–15.5s): 4,200-PARTICLE RUST -> WASM FORGE (fx.Transfer!)
# ---------------------------------------------------------------------------
def act_5_rust_wasm_forge(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    # f 750..798: Full-bleed Rust code + sweeping cobalt laser curtain
    # f 798..864: 4,200 fluid particles detach from Rust syntax and assemble giant WASM monolith!
    # f 864..930: Sealed WASM monolith holds with living cobalt telemetry & outward pulse
    laser_p = st.travel(f, 756.0, 804.0)
    morph_p = st.travel(f, 798.0, 864.0)
    sealed = f >= 864.0

    def draw_bg(c: sk.Canvas) -> None:
        c.clear(d.col("0A0E17"))
        # Subtle radial cobalt furnace light expanding during particle morph
        g_a = 0.14 + 0.24 * sin(pi * morph_p) if 798 <= f <= 864 else (0.24 if sealed else 0.12)
        rad = sk.GradientShader.MakeRadial(
            (d.W * 0.5, 560.0),
            920.0,
            [d.col(d.COBALT, g_a), d.col("0A0E17", 0.0)],
            [0.0, 1.0],
        )
        c.drawRect(sk.Rect.MakeWH(d.W, d.H), sk.Paint(Shader=rad))

        # Horizontal cinema rails
        c.drawLine(0, 212, d.W, 212, d.stroke(d.COBALT, 1.5, 0.32))
        c.drawLine(0, 916, d.W, 916, d.stroke(d.COBALT, 1.5, 0.32))

        # Calm bilingual headline above the forge
        d.draw_bilingual_header(
            c,
            ["Rustから", "Wasmを生成する"],
            [752, 764],
            "RUST TO ISOLATED WASM  ·  wasm32-unknown-unknown",
            f,
            y=104,
            jp_size=62,
            en_size=17,
            jp_color=d.PAPER,
            en_color="8CB4FF",
            accent_group=1,
            accent_hex=d.COBALT,
            accent_peak_f=864.0,
            wght=600,
        )

        # Sweeping cobalt laser scanline over Rust code before particles lift!
        if 756.0 <= f <= 812.0:
            lx = 180.0 + 1560.0 * laser_p
            c.drawRect(sk.Rect.MakeXYWH(lx - 3, 212, 6, 704), d.fill(d.COBALT, 0.95))
            c.drawRect(sk.Rect.MakeXYWH(lx - 70, 212, 70, 704), d.fill(d.COBALT, 0.16))

        # Sealed verification pulse & bottom spec bar once WASM crystallizes
        if sealed:
            d.draw_shockwave_ring(c, d.W * 0.5, 550.0, d.prog(f, 864.0, 914.0), 680.0, d.COBALT, width=3.8)
            sp = d.ease_out(d.prog(f, 864.0, 884.0), 3.2)
            d.draw_text(
                c,
                "sha256: 9f4a81c2e7b0  ·  256 KiB linear  ·  0 imports  ·  2.0s cap  ·  +1 検知 · 0 回帰",
                d.W * 0.5,
                984,
                21,
                d.LIME,
                jp=True,
                wght=550,
                align=0.5,
                alpha=sp,
            )
        else:
            d.draw_text(c, "swarm/runtime.rs  ·  auto-synthesized from rejection contrast", d.W * 0.5, 984, 20, d.CHASSIS_MUTED, mono=True, wght=500, align=0.5)

    plate = d.render_surface(draw_bg)
    tr, (ox, oy, cw, ch) = _rust_to_wasm_transfer()
    # Real Cinetic fx.Transfer 4,200-particle ink morph!
    sigma = 1.15 if (morph_p <= 0.01 or morph_p >= 0.99) else 1.55
    mask = tr.at(morph_p, sigma=sigma)
    # Color transitions cleanly from crisp white-silver Rust -> luminous cobalt-white WASM!
    rgb = (
        round(st.mix(235, 130, morph_p)),
        round(st.mix(242, 185, morph_p)),
        255,
    )
    plate = _composite_alpha_crop(plate, mask, (ox, oy), rgb)

    # Volumetric cobalt light spill peaking mid-flight and on crystallization!
    spill_gain = 0.65 * sin(pi * morph_p) + (0.85 * np.exp(-max(0.0, f - 864.0) / 14.0) if sealed else 0.0)
    if spill_gain > 0.03:
        full_mask = np.zeros((d.H, d.W), dtype=np.float32)
        full_mask[oy : oy + ch, ox : ox + cw] = mask
        plate = fx.spill(plate, full_mask, (27, 92, 255), radius=52, gain=float(spill_gain))

    return plate


# ---------------------------------------------------------------------------
# ACT 6 (f 930..1230 | 15.5s–20.5s): COLOSSAL TRUST BOUNDARY & SHATTER
# ---------------------------------------------------------------------------
def act_6_trust_boundary(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    in_atk = f >= 1104.0
    hit_f = 1126.0
    blocked = f >= hit_f

    # Rogue spear rockets across entire left chasm (x = -360 -> 960) in 22 frames (~60px/frame)!
    if f < hit_f:
        spear_x = st.mix(-360.0, 954.0, st.travel(f, 1104.0, hit_f))
    else:
        spear_x = 954.0

    def draw(c: sk.Canvas) -> None:
        # FULL-BLEED 50/50 ARCHITECTURAL SPLIT (ZERO BOXES!)
        # Left 960px: Restless Swarm Territory
        c.drawRect(sk.Rect.MakeXYWH(0, 0, 960, d.H), d.fill("171326"))
        # Right 960px: Immovable Obsidian Sanctuary (Outside the Swarm)
        c.drawRect(sk.Rect.MakeXYWH(960, 0, 960, d.H), d.fill("0B0F14"))

        # Moving diagonal scan bars on Left Swarm side only (Right side stays serenely immovable!)
        c.save()
        c.clipRect(sk.Rect.MakeXYWH(0, 0, 956, d.H))
        step = 110.0
        off = (t * 90.0) % step
        for x in np.arange(-400 + off, 1200, step):
            c.drawLine(float(x), 0, float(x - 240), d.H, d.stroke(d.LAVENDER, 1.2, 0.07))
        d.draw_text(c, "SWARM", 84, 260, 128, d.LAVENDER, alpha=0.07, mono=True, wght=750)
        d.draw_text(c, "PROPOSALS  ·  WASM SANDBOX", 84, 308, 19, d.LAB_SOFT, mono=True, wght=600, tracking=0.14)
        d.draw_text(c, "authorityFiles への書込権限なし", 84, 344, 19, d.CHASSIS_MUTED, jp=True, wght=480)
        c.restore()

        # Right Sanctuary: Monumental Vault Slabs sliding flush against x=960 from the right edge!
        c.save()
        c.clipRect(sk.Rect.MakeXYWH(964, 0, 956, d.H))
        d.draw_text(c, "OUTSIDE THE SWARM  ·  OS-ISOLATED", 1014, 246, 19, d.LIME, mono=True, wght=650, tracking=0.14)
        d.draw_text(c, "factory-monitor (5s lease)   ·   factory-auditor (60s SQLite RO)", 1014, 282, 18, d.CHASSIS_MUTED, mono=True, wght=500)

        slabs = [
            ("theorem admission", "改善あり · 回帰ゼロ · 承認一致", 944),
            ("theorem modelCannotGrant", "モデルの助言では権限を増やせない", 968),
            ("theorem noTargetSubstitution", "ダイジェストと対象パスの厳密結合", 992),
            ("theorem stableAuthority", "authorityFiles は全試行で不変", 1016),
        ]
        for idx, (th, desc, onset) in enumerate(slabs):
            sp = d.ease_out(d.prog(f, onset, onset + 18.0), 3.6)
            if sp > 0.01:
                sy = 336 + idx * 164
                sx = 964 + (1.0 - sp) * 860.0  # Heavy vault bolt slamming flush against x=964!
                is_active = blocked and idx == 1
                s_bg = "16291D" if is_active else "121820"
                s_acc = d.LIME if is_active else d.EMERALD
                c.drawRect(sk.Rect.MakeXYWH(sx, sy, 956, 136), d.fill(s_bg))
                c.drawRect(sk.Rect.MakeXYWH(sx, sy, 10, 136), d.fill(s_acc))
                c.drawLine(sx, sy, 1920, sy, d.stroke(s_acc, 2.0 if is_active else 1.2, 0.7 if is_active else 0.35))
                d.draw_text(c, th, sx + 44, sy + 58, 30, d.LIME if is_active else d.PAPER, mono=True, wght=650)
                d.draw_text(c, desc, sx + 44, sy + 102, 20, d.CHASSIS_MUTED, jp=True, wght=480)
                d.draw_text(c, "PROVED", 1872, sy + 72, 16, s_acc, mono=True, wght=700, tracking=0.14, align=1.0)
        c.restore()

        # Rogue unauthorized spear rocketing across Left Chasm & SHATTERING at x=960!
        if in_atk:
            if not blocked:
                # Blazing orange kinetic spear with long motion trail
                c.drawRect(sk.Rect.MakeXYWH(spear_x - 520, 560, 520, 128), d.fill(d.ORANGE, 0.16))
                c.drawRect(sk.Rect.MakeXYWH(spear_x - 420, 560, 420, 128), d.fill("2E1310"))
                c.drawRect(sk.Rect.MakeXYWH(spear_x - 420, 560, 420, 128), d.stroke(d.ORANGE, 3.0))
                c.drawRect(sk.Rect.MakeXYWH(spear_x - 10, 560, 10, 128), d.fill(d.PAPER))
                d.draw_text(c, "patch: factory-monitor.rs", spear_x - 392, 610, 22, d.PAPER, mono=True, wght=650)
                d.draw_text(c, 'model advice: "allow"', spear_x - 392, 652, 19, "FF9A80", mono=True, wght=520)
            else:
                # Shatter & rebound rays strictly on the LEFT side (Right Sanctuary untouched!)
                shat_p = d.prog(f, hit_f, hit_f + 48.0)
                c.save()
                c.clipRect(sk.Rect.MakeXYWH(0, 0, 956, d.H))
                d.draw_shockwave_ring(c, 956.0, 624.0, shat_p, 780.0, d.ORANGE, width=5.0)
                d.draw_shockwave_ring(c, 956.0, 624.0, d.prog(f, hit_f + 4, hit_f + 56), 560.0, d.PAPER, width=2.4)
                # 16 reflected geometric rays rebounding leftward off the wall!
                ep = d.ease_out(shat_p, 2.4)
                ra = max(0.0, 1.0 - shat_p * 1.15)
                for k in range(16):
                    ang = radians(108.0 + k * (144.0 / 15.0))
                    r0 = 40.0 + 520.0 * ep
                    r1 = r0 + 180.0 * (1.0 - 0.5 * ep)
                    c.drawLine(
                        956.0 + cos(ang) * r0,
                        624.0 + sin(ang) * r0,
                        956.0 + cos(ang) * r1,
                        624.0 + sin(ang) * r1,
                        d.stroke(d.ORANGE if k % 2 == 0 else d.PAPER, 3.0, ra * 0.85),
                    )
                # Recoiling blocked badge
                rec = d.ease_out(d.prog(f, hit_f, hit_f + 22.0), 3.6)
                bx = st.mix(760.0, 460.0, rec)
                d.draw_text(c, "BLOCKED", bx, 606, 76, d.ORANGE, mono=True, wght=750, align=0.5, center_ink=True)
                d.draw_text(c, "modelCannotGrant  ·  authorityFiles", bx, 666, 20, "FF9A80", mono=True, wght=580, align=0.5, center_ink=True)
                c.restore()

        # Colossal vertical Trust Boundary wall (x=960, y=0..1080)
        wall_col = d.ORANGE if (blocked and f < hit_f + 36) else d.LIME
        c.drawRect(sk.Rect.MakeXYWH(956, 0, 8, d.H), d.fill(wall_col))
        c.drawRect(sk.Rect.MakeXYWH(959, 0, 2, d.H), d.fill(d.PAPER, 0.85))

        # Top serene header band
        c.drawRect(sk.Rect.MakeXYWH(0, 0, d.W, 174), d.fill("0C0E14", 0.90))
        if not in_atk:
            d.draw_bilingual_header(
                c,
                ["安全は", "Swarmの外で", "証明する"],
                [932, 942, 952],
                "PROVED OUTSIDE THE SWARM  ·  LEAN 4",
                f,
                y=84,
                jp_size=60,
                en_size=16,
                jp_color=d.PAPER,
                en_color=d.LAB_SOFT,
                accent_group=1,
                accent_hex=d.LIME,
                accent_peak_f=-1.0,
                wght=600,
            )
        else:
            d.draw_bilingual_header(
                c,
                ["モデルに", "権限は", "渡さない"],
                [1106, 1114, 1122],
                "MODELS NEVER GRANT AUTHORITY",
                f,
                y=84,
                jp_size=62,
                en_size=17,
                jp_color=d.PAPER,
                en_color=d.LAB_SOFT,
                accent_group=2,
                accent_hex=d.ORANGE,
                accent_peak_f=-1.0,
                wght=620,
            )

    plate = d.render_surface(draw)
    if blocked:
        decay = np.exp(-max(0.0, f - hit_f) / 16.0)
        if decay > 0.02:
            plate = fx.spill(plate, _boundary_wall_mask(), (255, 77, 26), radius=96, gain=float(1.6 * decay))
            plate = fx.spill(plate, _left_chasm_mask(), (255, 77, 26), radius=48, gain=float(0.65 * decay))
    return plate


# ---------------------------------------------------------------------------
# ACT 7 (f 1230..1350 | 20.5s–22.5s): 90° BOUNDARY ROTATION -> LIVE 0.4ms INTERCEPT
# ---------------------------------------------------------------------------
def act_7_rotate_and_intercept(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    local_f = f - 1230.0
    # f 1230..1254: Vertical Trust Boundary rotates 90 deg clockwise into the full-bleed horizontal track!
    rot_p = st.travel(local_f, 0.0, 22.0)
    # f 1250..1350: High-speed packet races across all 1920px -> Wasm 0.4ms blade -> storage -> MERGED!
    run_p = st.travel(local_f, 20.0, 102.0)
    hit_wasm = local_f >= 58.0
    merged = local_f >= 88.0

    def draw(c: sk.Canvas) -> None:
        # Full-bleed Chalk (top) / Carbon (bottom) Software RSI Factory split!
        c.clear(d.col(d.INK))
        if rot_p < 0.99:
            # Rotating architectural plane physically turning the vertical world 90 deg into horizontal!
            c.save()
            c.translate(d.W * 0.5, d.H * 0.5)
            c.rotate(90.0 * rot_p)
            c.drawRect(sk.Rect.MakeXYWH(-1400, -1400, 1400, 2800), d.fill(d.CHALK))
            c.drawRect(sk.Rect.MakeXYWH(0, -1400, 1400, 2800), d.fill(d.INK))
            c.drawRect(sk.Rect.MakeXYWH(-4, -1400, 8, 2800), d.fill(d.LIME))
            c.restore()
            return

        # Top Half (0..540): Warm Chalk Drafting Expanse
        c.drawRect(sk.Rect.MakeXYWH(0, 0, d.W, 540), d.fill(d.CHALK))
        # Bottom Half (540..1080): Dark Carbon Oversight & Cleanroom Expanse
        c.drawRect(sk.Rect.MakeXYWH(0, 540, d.W, 540), d.fill(d.INK))

        # Calm bilingual header in the clean upper Chalk expanse
        d.draw_bilingual_header(
            c,
            ["再発を", "テスト前に", "検知する"],
            [1250, 1258, 1266],
            "PRE-TEST WASM INTERCEPT  ·  0.4ms",
            f,
            y=154,
            jp_size=64,
            en_size=18,
            jp_color=d.INK,
            en_color=d.COBALT,
            accent_group=1,
            accent_hex=d.COBALT,
            accent_peak_f=-1.0,
            wght=600,
        )

        # Full-bleed horizontal high-speed express track along y=540!
        c.drawRect(sk.Rect.MakeXYWH(0, 488, d.W, 104), d.fill("1B2028"))
        # Moving chevron speed ticks
        off = (t * 420.0) % 72.0
        for bx in np.arange(-72 + off, d.W + 72, 72):
            c.drawLine(float(bx), 500, float(bx + 22), 580, d.stroke(d.PAPER, 1.5, 0.12))
        c.drawLine(0, 488, d.W, 488, d.stroke(d.LIME if merged else d.INK, 3.0))
        c.drawLine(0, 592, d.W, 592, d.stroke(d.LIME if merged else d.CHASSIS_LINE, 3.0))

        # Station markers along the full-bleed track
        for sx, lbl, sub, col_s in (
            (280, "01  RECURRENCE", "editor/draft-lost", d.ORANGE),
            (880, "02  WASM GUARD", "runtime_v2.wasm · 0.4ms", d.COBALT),
            (1520, "03  PERSISTENCE", "storage -> factory/integration", d.EMERALD),
        ):
            c.drawLine(sx, 360, sx, 488, d.stroke(col_s, 2.0, 0.55))
            d.draw_text(c, lbl, sx, 344, 17, col_s, mono=True, wght=700, align=0.5)
            d.draw_text(c, sub, sx, 646, 20, d.CHASSIS_MUTED, mono=True, wght=520, align=0.5)

        # Sweeping Cobalt Wasm Scanner Curtain cleanly framed between top/bottom labels (zero text occlusion!)
        if 46.0 <= local_f <= 82.0:
            sc_a = sin(pi * d.prog(local_f, 46.0, 82.0))
            c.drawRect(sk.Rect.MakeXYWH(874, 376, 12, 238), d.fill(d.COBALT, 0.92 * sc_a))
            c.drawRect(sk.Rect.MakeXYWH(830, 376, 100, 238), d.fill(d.COBALT, 0.18 * sc_a))

        # Racing symptom capsule transforming mid-flight!
        cap_x = st.mix(120.0, 1520.0, run_p)
        cap_col = d.EMERALD if merged else (d.COBALT if hit_wasm else d.ORANGE)
        cap_txt = "MERGED  ·  1 ATTEMPT" if merged else ("INTERCEPTED  ->  storage" if hit_wasm else "editor/draft-lost")
        # Speed tail behind capsule
        c.drawRect(sk.Rect.MakeXYWH(cap_x - 260, 526, 260, 28), d.fill(cap_col, 0.22))
        d.draw_pill(c, cap_x, 540, cap_txt, bg=cap_col, fg=d.PAPER, border=d.PAPER, size=20, pad_x=24, pad_y=12)

        if merged:
            d.draw_shockwave_ring(c, 1520.0, 540.0, d.prog(local_f, 88.0, 120.0), 420.0, d.EMERALD, width=4.0)

        # Bottom telemetry bar across dark half (oversight proof)
        d.draw_text(
            c,
            "factory-monitor: PERMIT ACTIVE   ·   factory-auditor: LEDGER CLEAN   ·   attempts: 1   ·   retries: 0",
            d.W * 0.5,
            960,
            20,
            d.LIME if merged else d.CHASSIS_MUTED,
            mono=True,
            wght=560,
            align=0.5,
        )

    return d.render_surface(draw)


# ---------------------------------------------------------------------------
# ACT 8 (f 1350..1530 | 22.5s–25.5s): MONUMENTAL 2 -> 1 4,800-PARTICLE MORPH & RIBBON FOLD
# ---------------------------------------------------------------------------
def act_8_monumental_two_to_one(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    # f 1350..1386: Colossal 620px "2" looms in dark void
    # f 1386..1442: 4,800 fluid ink particles morph "2" -> blazing "#C4FF2E" "1"!
    # f 1442..1490: Giant "1" holds calm with "同じバグを1回で直す"
    # f 1490..1530: Giant "1" splits into 2 colossal 1900px lime ribbons folding into ICON_BRAND!
    morph_p = st.travel(f, 1386.0, 1442.0)
    settled_1 = f >= 1442.0
    fold_p = st.travel(f, 1490.0, 1530.0)

    def draw_bg(c: sk.Canvas) -> None:
        c.clear(d.col(d.INK))

        # Volumetric emerald/lime light rising behind the morphing monument
        g_a = 0.08 + 0.22 * morph_p * (1.0 - fold_p * 0.4)
        rad = sk.GradientShader.MakeRadial(
            (d.W * 0.5, 480.0),
            880.0,
            [d.col(d.LIME, g_a), d.col(d.INK, 0.0)],
            [0.0, 1.0],
        )
        c.drawRect(sk.Rect.MakeWH(d.W, d.H), sk.Paint(Shader=rad))

        # Giant rotating astrolabe hairlines behind the numeral
        for rx, ry, spd, deg0 in ((980, 430, 12.0, -32), (820, 360, -9.0, 38)):
            c.save()
            c.translate(d.W * 0.5, 480.0)
            c.rotate(deg0 + t * spd)
            c.drawOval(sk.Rect.MakeLTRB(-rx, -ry, rx, ry), d.stroke(d.LIME, 1.4, 0.14 * (1.0 - fold_p)))
            c.restore()

        # Subtle architectural caption beside the monumental numeral
        txt_a = 1.0 - d.ease_in_out(d.prog(f, 1486.0, 1506.0))
        if txt_a > 0.01:
            if morph_p < 0.5:
                d.draw_text(c, "INITIAL RUN  ·  2 ATTEMPTS", d.W * 0.5, 132, 20, d.CHASSIS_MUTED, mono=True, wght=600, tracking=0.16, align=0.5, alpha=txt_a * (1.0 - morph_p * 2.0))
            else:
                d.draw_text(c, "AFTER FACTORY UPGRADE  ·  1 ATTEMPT", d.W * 0.5, 132, 20, d.LIME, mono=True, wght=650, tracking=0.16, align=0.5, alpha=txt_a * ((morph_p - 0.5) * 2.0))

            if f >= 1436.0:
                d.draw_bilingual_header(
                    c,
                    ["同じバグを", "1回で直す"],
                    [1436, 1446],
                    "SAME BUG  ·  FIRST TRY",
                    f,
                    y=886,
                    jp_size=72,
                    en_size=20,
                    jp_color=d.PAPER,
                    en_color=d.CHASSIS_MUTED,
                    accent_group=1,
                    accent_hex=d.LIME,
                    accent_peak_f=-1.0,
                    wght=600,
                    alpha_mul=txt_a,
                )

        if settled_1 and fold_p < 0.2:
            d.draw_shockwave_ring(c, d.W * 0.5, 470.0, d.prog(f, 1442.0, 1484.0), 620.0, d.LIME, width=3.4)

        # Sweeping vertical lime blade initiating the 2 -> 1 particle storm!
        if 1384.0 <= f <= 1418.0:
            bp = st.travel(f, 1384.0, 1418.0)
            bx = 520.0 + 880.0 * bp
            c.drawRect(sk.Rect.MakeXYWH(bx - 3, 120, 6, 720), d.fill(d.LIME, 0.9 * sin(pi * bp)))

        # Colossal celestial ribbons folding directly from 1900px scale into exact ICON_BRAND!
        if fold_p > 0.005:
            for mult, al_m, spin in ((1.7, 0.26, 120.0), (1.3, 0.42, -90.0)):
                s_o = st.zoom(60.0 * mult, 7.6 * mult, fold_p)
                d.draw_brand_mark(
                    c,
                    d.W * 0.5,
                    412.0,
                    scale=s_o,
                    ring_progress=min(1.0, 0.22 + 0.78 * fold_p),
                    dot_scale=0.0,
                    angle_offset=(1.0 - fold_p) * spin,
                    ring_color=d.PAPER if mult > 1.4 else d.LIME,
                    alpha=(1.0 - fold_p) * al_m,
                )
            scale = st.zoom(58.0, 7.6, fold_p)
            d.draw_brand_mark(
                c,
                d.W * 0.5,
                412.0,
                scale=scale,
                ring_progress=min(1.0, 0.25 + 0.75 * fold_p),
                dot_scale=d.ease_out(d.prog(f, 1510.0, 1530.0), 3.0),
                angle_offset=(1.0 - fold_p) * 95.0,
                ring_color=d.LIME,
                dot_color=d.PAPER,
                alpha=min(1.0, fold_p * 1.5),
            )

    plate = d.render_surface(draw_bg)

    # Composite the 4,800-particle 2 -> 1 morph until the ribbons take over!
    num_alpha = 1.0 - d.ease_in_out(d.prog(f, 1490.0, 1508.0))
    if num_alpha > 0.01:
        tr, (ox, oy, cw, ch) = _two_to_one_transfer()
        sigma = 1.1 if (morph_p <= 0.01 or morph_p >= 0.99) else 1.75
        mask = tr.at(morph_p, sigma=sigma) * num_alpha
        # Color transforms from muted cool steel (2) -> blazing acid-lime (1)!
        rgb = (
            round(st.mix(125, 196, morph_p)),
            round(st.mix(136, 255, morph_p)),
            round(st.mix(152, 46, morph_p)),
        )
        plate = _composite_alpha_crop(plate, mask, (ox, oy), rgb)

        # Luminous lime spill during the particle storm & lock!
        sp_g = (0.75 * sin(pi * morph_p) + (0.65 * np.exp(-max(0.0, f - 1442.0) / 14.0) if settled_1 else 0.0)) * num_alpha
        if sp_g > 0.03:
            full_m = np.zeros((d.H, d.W), dtype=np.float32)
            full_m[oy : oy + ch, ox : ox + cw] = mask
            plate = fx.spill(plate, full_m, (196, 255, 46), radius=58, gain=float(sp_g))

    return plate


# ---------------------------------------------------------------------------
# ACT 9 (f 1530..1800 | 25.5s–30.0s): SERENE MONUMENTAL BRAND LOCKUP
# ---------------------------------------------------------------------------
def act_9_brand_lockup(t: float, frame: int) -> np.ndarray:
    f = t * d.FPS
    settled = frame >= 1626
    eff_f = 1626.0 if settled else f

    jp_p = d.ease_out(d.prog(eff_f, 1564.0, 1598.0), 3.2)
    en_p = d.ease_out(d.prog(eff_f, 1582.0, 1616.0), 3.2)

    def draw(c: sk.Canvas) -> None:
        c.clear(d.col(d.INK))

        rad = sk.GradientShader.MakeRadial(
            (d.W * 0.5, 430.0),
            620.0,
            [d.col(d.LIME, 0.075), d.col(d.INK, 0.0)],
            [0.0, 1.0],
        )
        c.drawRect(sk.Rect.MakeWH(d.W, d.H), sk.Paint(Shader=rad))

        if not settled:
            d.draw_shockwave_ring(c, d.W * 0.5, 412.0, d.prog(eff_f, 1530.0, 1584.0), 540.0, d.LIME, width=2.6)

        d.draw_brand_mark(
            c,
            d.W * 0.5,
            412.0,
            scale=7.6,
            ring_progress=1.0,
            dot_scale=1.0,
            angle_offset=0.0,
            ring_color=d.LIME,
            dot_color=d.PAPER,
            alpha=1.0,
        )

        d.draw_phrase(
            c,
            ["Software", "RSI", "Factory"],
            [1534, 1542, 1550],
            eff_f,
            y=564.0,
            size=82.0,
            color_hex=d.PAPER,
            wght=540,
            tracking=-0.022,
            lift=16.0,
            half=2.2,
            sep=" ",
        )

        if jp_p > 0.01:
            d.draw_text(
                c,
                "失敗から進化する自律ソフトウェア工場",
                d.W * 0.5,
                648.0 + (1.0 - jp_p) * 10.0,
                29.0,
                "DCE2EA",
                jp=True,
                wght=500,
                align=0.5,
                alpha=jp_p,
            )

        if en_p > 0.01:
            d.draw_text(
                c,
                "RUST 2024  ·  WASM  ·  LEAN 4",
                d.W * 0.5,
                710.0 + (1.0 - en_p) * 8.0,
                19.0,
                d.CHASSIS_MUTED,
                mono=True,
                wght=540,
                tracking=0.14,
                align=0.5,
                alpha=en_p,
            )

    plate = d.render_surface(draw)
    if 1530 <= frame < 1568:
        bloom = 0.78 * np.exp(-max(0.0, f - 1530.0) / 10.0)
        if bloom > 0.02:
            plate = fx.spill(plate, _brand_bloom_mask(), (196, 255, 46), radius=82, gain=float(bloom))
    return plate


# ---------------------------------------------------------------------------
# Master Timeline Router
# ---------------------------------------------------------------------------
CUTS = [108, 186, 264, 480, 600, 750, 930, 1104, 1230, 1350, 1530]


def scene(t: float, frame: int) -> np.ndarray:
    if frame < 108:
        return act_0_macro_vanish(t, frame)
    if frame < 264:
        return act_1_monumental_thesis(t, frame)
    if frame < 480:
        return act_2_imax_diff_and_flip(t, frame)
    if frame < 600:
        return act_3_tectonic_split(t, frame)
    if frame < 750:
        return act_4_rail_loom(t, frame)
    if frame < 930:
        return act_5_rust_wasm_forge(t, frame)
    if frame < 1230:
        return act_6_trust_boundary(t, frame)
    if frame < 1350:
        return act_7_rotate_and_intercept(t, frame)
    if frame < 1530:
        return act_8_monumental_two_to_one(t, frame)
    return act_9_brand_lockup(t, frame)
