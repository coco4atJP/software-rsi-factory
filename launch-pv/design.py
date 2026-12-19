"""Grand architectural 3D design system, JP+EN typography, and motion primitives for Software RSI Factory PV.

All colors and brand mark geometry match the actual MU-Hackathon-26.12 dashboard
(src/http/dashboard.css and src/http/dashboard.rs).
"""

from functools import lru_cache
from math import cos, pi, radians, sin
from pathlib import Path
import sys
import numpy as np
import skia as sk

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "studio"))
import lettering as lt  # noqa: E402

W, H = 1920, 1080
FPS = 60
DURATION = 30.0
TOTAL_FRAMES = int(DURATION * FPS)  # 1800

FONT_JP = str(ROOT / "fonts" / "NotoSansJP.ttf")
FONT_SANS = str(ROOT / "fonts" / "Inter.ttf")
FONT_MONO = str(ROOT / "fonts" / "JetBrainsMono.ttf")

# Real product palette from src/http/dashboard.css
CHALK = "F4F2EA"
CHALK_LINE = "E2DFD3"
CHALK_CROSS = "B8B4A8"
PAPER = "FFFFFF"
INK = "111316"
INK_SOFT = "4E5662"
INK_MUTED = "788290"

CHASSIS_DEEP = "15181D"
CHASSIS = "1E2228"
CHASSIS_CARD = "262B33"
CHASSIS_LINE = "343B46"
CHASSIS_INK = "F1F4F8"
CHASSIS_MUTED = "9AA4B2"

LAB_BG = "141122"
LAB_CARD = "1D1830"
LAB_LINE = "352E52"
LAB_SOFT = "9E95BE"

LIME = "C4FF2E"
EMERALD = "00B368"
ORANGE = "FF4D1A"
COBALT = "1B5CFF"
YELLOW = "FFD400"
LAVENDER = "B9A4FF"


def col(hex_str: str, alpha: float = 1.0) -> int:
    a = round(max(0.0, min(1.0, alpha)) * 255)
    r, g, b = bytes.fromhex(hex_str)
    return sk.ColorSetARGB(a, r, g, b)


def fill(hex_str: str, alpha: float = 1.0, blur: float = 0.0) -> sk.Paint:
    p = sk.Paint(AntiAlias=True, Color=col(hex_str, alpha))
    if blur > 0.2:
        p.setMaskFilter(sk.MaskFilter.MakeBlur(sk.BlurStyle.kNormal_BlurStyle, blur))
    return p


def stroke(
    hex_str: str,
    width: float = 2.0,
    alpha: float = 1.0,
    cap=sk.Paint.kRound_Cap,
    join=sk.Paint.kRound_Join,
) -> sk.Paint:
    p = sk.Paint(AntiAlias=True, Color=col(hex_str, alpha))
    p.setStyle(sk.Paint.kStroke_Style)
    p.setStrokeWidth(width)
    p.setStrokeCap(cap)
    p.setStrokeJoin(join)
    return p


def clamp01(x: float) -> float:
    return 0.0 if x <= 0.0 else (1.0 if x >= 1.0 else x)


def ease_out(x: float, p: float = 3.4) -> float:
    u = clamp01(x)
    return 1.0 - (1.0 - u) ** p


def ease_in_out(x: float) -> float:
    u = clamp01(x)
    return u * u * (3.0 - 2.0 * u)


def prog(t: float, a: float, b: float) -> float:
    if b <= a:
        return 1.0 if t >= a else 0.0
    return clamp01((t - a) / (b - a))


# ---------------------------------------------------------------------------
# True 3D Perspective Camera (Skia M44)
# ---------------------------------------------------------------------------
def camera_3d(
    rx_deg: float = 0.0,
    ry_deg: float = 0.0,
    rz_deg: float = 0.0,
    scale: float = 1.0,
    tx: float = 0.0,
    ty: float = 0.0,
    cx: float = W * 0.5,
    cy: float = H * 0.5,
    focal: float = 1800.0,
) -> sk.M44:
    """Build a 3D perspective camera transform around pivot (cx, cy)."""
    persp = sk.M44()
    persp.setRC(3, 2, -1.0 / focal)
    m = sk.M44.Translate(cx + tx, cy + ty, 0.0)
    m = m.preConcat(persp)
    if ry_deg:
        m = m.preConcat(sk.M44.Rotate((0.0, 1.0, 0.0), radians(ry_deg)))
    if rx_deg:
        m = m.preConcat(sk.M44.Rotate((1.0, 0.0, 0.0), radians(rx_deg)))
    if rz_deg:
        m = m.preConcat(sk.M44.Rotate((0.0, 0.0, 1.0), radians(rz_deg)))
    if scale != 1.0:
        m = m.preConcat(sk.M44.Scale(scale, scale, 1.0))
    m = m.preConcat(sk.M44.Translate(-cx, -cy, 0.0))
    return m


# ---------------------------------------------------------------------------
# Typography (Noto Sans JP + Inter + JetBrains Mono)
# ---------------------------------------------------------------------------
def _has_cjk(text: str) -> bool:
    return any(ord(ch) > 0x2E80 for ch in text)


@lru_cache(maxsize=1024)
def shaped_line(
    text: str,
    mono: bool = False,
    jp: bool = False,
    wght: float = 480.0,
    tracking: float = 0.0,
    tnum: bool = False,
):
    use_jp = jp or _has_cjk(text)
    if use_jp:
        font_path = FONT_JP
        axes = {"wght": wght}
        feats = {"palt": True}
        if tnum:
            feats["tnum"] = True
    elif mono:
        font_path = FONT_MONO
        axes = {"wght": wght}
        feats = {"tnum": True} if tnum else None
    else:
        font_path = FONT_SANS
        axes = {"wght": wght, "opsz": 28.0 if wght < 540 else 24.0}
        feats = {"tnum": True} if tnum else None
    return lt.shape(font_path, text, tracking=tracking, features=feats, axes=axes)


def draw_text(
    canvas: sk.Canvas,
    text: str,
    x: float,
    y: float,
    size: float,
    color_hex: str,
    *,
    alpha: float = 1.0,
    mono: bool = False,
    jp: bool = False,
    wght: float = 500.0,
    tracking: float = -0.01,
    align: float = 0.0,
    center_ink: bool = False,
    tnum: bool = False,
    blur: float = 0.0,
) -> lt.Placed:
    line = shaped_line(text, mono=mono, jp=jp, wght=wght, tracking=tracking, tnum=tnum)
    placed = line.place(size, x, y, align=align, center_ink=center_ink)
    if alpha > 0.004:
        canvas.drawPath(placed.path, fill(color_hex, alpha, blur=blur))
    return placed


def draw_phrase(
    canvas: sk.Canvas,
    groups: list[str],
    onsets: list[float],
    f: float,
    *,
    y: float = 540.0,
    size: float = 88.0,
    color_hex: str = INK,
    accent_group: int | None = None,
    accent_hex: str = LIME,
    accent_peak_f: float | None = None,
    wght: float = 580.0,
    tracking: float = -0.02,
    lift: float = 22.0,
    half: float = 2.2,
    alpha_mul: float = 1.0,
    sep: str = "",
) -> None:
    """Optically centered kinetic phrase with crisp arrival and calm poise."""
    full_text = sep.join(groups)
    use_jp = _has_cjk(full_text)
    line = shaped_line(full_text, mono=False, jp=use_jp, wght=wght, tracking=tracking)
    placed = line.place(size, W * 0.5, y, align=0.5, center_ink=True)
    pos = 0
    for idx, g_text in enumerate(groups):
        onset = onsets[idx]
        if f < onset:
            pos += len(g_text) + len(sep)
            continue
        occ = full_text[:pos].count(g_text)
        ink = placed.select(g_text, occurrence=occ)
        pos += len(g_text) + len(sep)
        dt = max(0.0, f - onset)
        rem = 0.0 if dt >= half * 7.0 else 0.5 ** (dt / half)
        dy = lift * rem
        a = clamp01(1.0 - rem * 1.1) * alpha_mul
        bl = 4.2 * rem
        c_hex = color_hex
        if accent_group == idx and accent_peak_f is not None:
            if accent_peak_f < 0:
                c_hex = accent_hex
            else:
                pulse = float(np.exp(-0.5 * ((f - accent_peak_f) / 11.0) ** 2))
                if pulse > 0.2:
                    r0, g0, b0 = bytes.fromhex(color_hex)
                    r1, g1, b1 = bytes.fromhex(accent_hex)
                    c_hex = f"{round(r0 + (r1 - r0) * pulse):02X}{round(g0 + (g1 - g0) * pulse):02X}{round(b0 + (b1 - b0) * pulse):02X}"
        canvas.save()
        canvas.translate(0.0, dy)
        canvas.drawPath(ink.path, fill(c_hex, a, blur=bl))
        canvas.restore()


def draw_bilingual_header(
    canvas: sk.Canvas,
    jp_groups: list[str],
    onsets: list[float],
    en_sub: str,
    f: float,
    *,
    y: float = 540.0,
    jp_size: float = 88.0,
    en_size: float = 19.0,
    jp_color: str = INK,
    en_color: str = INK_MUTED,
    accent_group: int | None = None,
    accent_hex: str = LIME,
    accent_peak_f: float | None = None,
    kicker: str | None = None,
    kicker_color: str = LIME,
    wght: float = 580.0,
    alpha_mul: float = 1.0,
) -> None:
    """Calm, punctuation-free Japanese headline paired with sleek tracked English sub-copy."""
    start_f = onsets[0]
    sub_p = ease_out(prog(f, start_f + 4.0, start_f + 16.0), 3.2)

    if kicker and sub_p > 0.01:
        ky = y - jp_size * 0.90
        draw_text(
            canvas,
            kicker,
            W * 0.5,
            ky + (1.0 - sub_p) * 8.0,
            16.0,
            kicker_color,
            alpha=sub_p * alpha_mul * 0.90,
            mono=True,
            wght=600,
            tracking=0.16,
            align=0.5,
            center_ink=True,
        )

    draw_phrase(
        canvas,
        jp_groups,
        onsets,
        f,
        y=y,
        size=jp_size,
        color_hex=jp_color,
        accent_group=accent_group,
        accent_hex=accent_hex,
        accent_peak_f=accent_peak_f,
        wght=wght,
        tracking=-0.02,
        lift=24.0,
        half=2.1,
        alpha_mul=alpha_mul,
        sep="",
    )

    if en_sub and sub_p > 0.01:
        ey = y + jp_size * 0.78
        draw_text(
            canvas,
            en_sub,
            W * 0.5,
            ey + (1.0 - sub_p) * 10.0,
            en_size,
            en_color,
            alpha=sub_p * alpha_mul * 0.86,
            mono=True,
            wght=520,
            tracking=0.12,
            align=0.5,
            center_ink=True,
        )


# ---------------------------------------------------------------------------
# Grand Architectural 3D Spaces (Continuous Multi-Layer Parallax Motion)
# ---------------------------------------------------------------------------
@lru_cache(maxsize=4)
def _mote_field(seed: int = 2612, count: int = 48) -> np.ndarray:
    rng = np.random.default_rng(seed)
    # columns: x0, y0, depth (0.3..1.6), radius, speed_x, speed_y
    xs = rng.uniform(0, W, count)
    ys = rng.uniform(0, H, count)
    depth = rng.uniform(0.35, 1.5, count)
    rad = rng.uniform(1.2, 3.2, count)
    vx = rng.uniform(-24.0, 24.0, count) * depth
    vy = rng.uniform(-34.0, -10.0, count) * depth
    return np.stack([xs, ys, depth, rad, vx, vy], axis=1)


def draw_grand_chalk_space(
    canvas: sk.Canvas,
    t: float,
    *,
    orbit_alpha: float = 0.11,
    floor_tilt: bool = True,
) -> None:
    """Vast architectural drafting space with receding 3D floor plane, sweeping light & giant compass arcs."""
    canvas.clear(col(CHALK))

    # Sweeping warm architectural light band across drafting floor
    lx = W * (0.2 + 0.6 * ((t * 0.14) % 1.0))
    light_shader = sk.GradientShader.MakeRadial(
        (lx, H * 0.36),
        980.0,
        [col(PAPER, 0.72), col(CHALK, 0.0)],
        [0.0, 1.0],
    )
    canvas.drawRect(sk.Rect.MakeWH(W, H), sk.Paint(Shader=light_shader))

    # 3D perspective receding floor grid along lower horizon
    if floor_tilt:
        canvas.save()
        canvas.concat(camera_3d(rx_deg=66.0, ry_deg=sin(t * 0.35) * 3.5, scale=1.45, ty=260.0, focal=1200.0))
        grid_p = stroke(INK, width=1.1, alpha=0.065)
        step = 76.0
        oy = (t * 48.0) % step
        for x in np.arange(-400, W + 400, step):
            canvas.drawLine(float(x), -300.0, float(x), H + 400.0, grid_p)
        for y in np.arange(-300 + oy, H + 400, step):
            canvas.drawLine(-400.0, float(y), W + 400.0, float(y), grid_p)
        canvas.restore()
    else:
        grid_p = stroke(INK, width=1.0, alpha=0.048)
        step = 64.0
        ox = (t * 14.0) % step
        oy = (t * 7.0) % step
        for x in np.arange(-step + ox, W + step, step):
            canvas.drawLine(float(x), 0.0, float(x), float(H), grid_p)
        for y in np.arange(-step + oy, H + step, step):
            canvas.drawLine(0.0, float(y), float(W), float(y), grid_p)

    # Giant slowly rotating architectural orbital compass arcs
    if orbit_alpha > 0.005:
        for idx, (rx, ry, spd, deg0) in enumerate(((880, 390, 6.5, -24), (720, 310, -4.8, 34), (1080, 480, 3.0, -8))):
            canvas.save()
            canvas.translate(W * 0.5, H * 0.5)
            canvas.rotate(deg0 + t * spd)
            canvas.drawOval(
                sk.Rect.MakeLTRB(-rx, -ry, rx, ry),
                stroke(INK, width=1.4 if idx == 0 else 1.0, alpha=orbit_alpha * (1.0 - idx * 0.25)),
            )
            canvas.restore()

    # Parallax corner registration crosshairs
    cross_p = stroke(CHALK_CROSS, width=1.6, alpha=0.82)
    px = sin(t * 0.6) * 8.0
    for cx, cy in ((104, 84), (1816, 84), (104, 996), (1816, 996), (960, 84), (960, 996)):
        canvas.drawLine(cx + px - 11, cy, cx + px + 11, cy, cross_p)
        canvas.drawLine(cx + px, cy - 11, cx + px, cy + 11, cross_p)


def draw_grand_dark_space(
    canvas: sk.Canvas,
    t: float,
    *,
    bg: str = CHASSIS_DEEP,
    glow_hex: str = LIME,
    glow_alpha: float = 0.14,
    glow_pos: tuple[float, float] | None = None,
    orbit_hex: str = LIME,
    orbit_alpha: float = 0.16,
    show_floor: bool = True,
    show_motes: bool = True,
) -> None:
    """Grand cinematic dark architectural space with volumetric light, 3D floor grid, giant orbits & motes."""
    canvas.clear(col(bg))

    # Volumetric ambient light source drifting gently in depth
    gx, gy = glow_pos if glow_pos else (W * (0.5 + 0.12 * sin(t * 0.55)), H * (0.46 + 0.06 * cos(t * 0.42)))
    rad = sk.GradientShader.MakeRadial(
        (gx, gy),
        960.0,
        [col(glow_hex, glow_alpha), col(glow_hex, glow_alpha * 0.28), col(bg, 0.0)],
        [0.0, 0.42, 1.0],
    )
    canvas.drawRect(sk.Rect.MakeWH(W, H), sk.Paint(Shader=rad))

    # 3D perspective receding architectural floor grid (glides continuously toward viewer!)
    if show_floor:
        canvas.save()
        canvas.concat(camera_3d(rx_deg=70.0, ry_deg=sin(t * 0.4) * 4.5, scale=1.55, ty=290.0, focal=1150.0))
        grid_p = stroke("FFFFFF", width=1.1, alpha=0.065)
        step = 80.0
        oy = (t * 68.0) % step
        for x in np.arange(-500, W + 500, step):
            canvas.drawLine(float(x), -360.0, float(x), H + 460.0, grid_p)
        for y in np.arange(-360 + oy, H + 460, step):
            canvas.drawLine(-500.0, float(y), W + 500.0, float(y), grid_p)
        canvas.restore()

    # Giant multi-plane architectural astrolabe rings rotating in far background
    if orbit_alpha > 0.005:
        rings = [
            (920, 410, 7.2, -32.0, orbit_hex, orbit_alpha),
            (760, 340, -5.5, 36.0, PAPER, orbit_alpha * 0.55),
            (1140, 500, 3.2, -12.0, orbit_hex, orbit_alpha * 0.38),
        ]
        for rx, ry, spd, deg0, rcol, ral in rings:
            canvas.save()
            canvas.translate(W * 0.5, H * 0.5)
            canvas.rotate(deg0 + t * spd)
            canvas.drawOval(sk.Rect.MakeLTRB(-rx, -ry, rx, ry), stroke(rcol, width=1.6, alpha=ral))
            # Orbiting tiny satellite node on each ring
            ang = radians(t * spd * 4.5 + deg0 * 3.0)
            nx, ny = cos(ang) * rx, sin(ang) * ry
            canvas.drawCircle(nx, ny, 3.6, fill(rcol, min(1.0, ral * 3.2)))
            canvas.restore()

    # Parallax atmospheric telemetry motes rising smoothly through depth
    if show_motes:
        motes = _mote_field()
        for x0, y0, depth, r, vx, vy in motes:
            mx = (x0 + t * vx) % W
            my = (y0 + t * vy) % H
            a = 0.08 + 0.14 * (depth / 1.5)
            canvas.drawCircle(float(mx), float(my), float(r), fill(glow_hex if depth > 1.15 else PAPER, a))

    # Crisp framing ticks
    tick_p = stroke("FFFFFF", width=1.4, alpha=0.18)
    for cx, cy in ((96, 78), (1824, 78), (96, 1002), (1824, 1002)):
        canvas.drawLine(cx - 10, cy, cx + 10, cy, tick_p)
        canvas.drawLine(cx, cy - 10, cx, cy + 10, tick_p)


def draw_signal_stream(
    canvas: sk.Canvas,
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    t: float,
    color_hex: str,
    *,
    count: int = 6,
    speed: float = 0.75,
    width: float = 2.4,
    alpha: float = 0.9,
) -> None:
    """Draw a luminous quadratic bezier conduit with continuously flowing energy pulses."""
    path = sk.Path()
    path.moveTo(*p0)
    path.quadTo(*p1, *p2)
    canvas.drawPath(path, stroke(color_hex, width=width, alpha=alpha * 0.28))

    for i in range(count):
        u = (t * speed + i / count) % 1.0
        # Position & trail on quadratic bezier
        u_prev = max(0.0, u - 0.09)
        pts = []
        for s in np.linspace(u_prev, u, 6):
            inv = 1.0 - s
            x = inv * inv * p0[0] + 2 * inv * s * p1[0] + s * s * p2[0]
            y = inv * inv * p0[1] + 2 * inv * s * p1[1] + s * s * p2[1]
            pts.append((float(x), float(y)))
        seg = sk.Path()
        seg.moveTo(*pts[0])
        for pt in pts[1:]:
            seg.lineTo(*pt)
        fade = sin(pi * u) ** 0.5
        canvas.drawPath(seg, stroke(color_hex, width=width * 1.4, alpha=alpha * fade))
        canvas.drawCircle(pts[-1][0], pts[-1][1], width * 1.9, fill(PAPER, alpha * fade * 0.9, blur=1.5))


def draw_shockwave_ring(
    canvas: sk.Canvas,
    cx: float,
    cy: float,
    p: float,
    max_r: float,
    color_hex: str,
    *,
    width: float = 4.0,
) -> None:
    if p <= 0.002 or p >= 0.998:
        return
    ep = ease_out(p, 2.8)
    r = 12.0 + max_r * ep
    a = (1.0 - ep) ** 1.4
    canvas.drawCircle(cx, cy, r, stroke(color_hex, width=width * (1.0 - 0.6 * ep), alpha=a * 0.92))
    canvas.drawCircle(cx, cy, r * 0.72, stroke(PAPER, width=width * 0.45, alpha=a * 0.42))


def draw_dissolve_particles(
    canvas: sk.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    p: float,
    color_hex: str = ORANGE,
    seed: int = 2612,
) -> None:
    """Crisp ink/ash fragments drifting outward when the draft vanishes on reload."""
    if p <= 0.005 or p >= 0.995:
        return
    rng = np.random.default_rng(seed)
    n = 64
    xs = rng.uniform(x, x + w, n)
    ys = rng.uniform(y, y + h, n)
    vxs = rng.uniform(180.0, 560.0, n)
    vys = rng.uniform(-110.0, 90.0, n)
    sizes = rng.uniform(3.0, 9.5, n)
    ep = ease_out(p, 2.2)
    alpha = (1.0 - p) ** 1.2
    for xi, yi, vx, vy, sz in zip(xs, ys, vxs, vys, sizes):
        px = float(xi + vx * ep)
        py = float(yi + vy * ep)
        canvas.drawRect(sk.Rect.MakeXYWH(px, py, float(sz), float(sz * 0.45)), fill(color_hex, alpha * 0.85))


# ---------------------------------------------------------------------------
# UI Surfaces & Brand Mark
# ---------------------------------------------------------------------------
def draw_card(
    canvas: sk.Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    radius: float = 16.0,
    bg: str = PAPER,
    border: str = INK,
    border_w: float = 2.0,
    shadow_offset: tuple[float, float] = (0.0, 16.0),
    shadow_blur: float = 28.0,
    shadow_alpha: float = 0.16,
    hard_shadow: tuple[float, float] | None = None,
) -> sk.RRect:
    rect = sk.Rect.MakeXYWH(x, y, w, h)
    rrect = sk.RRect.MakeRectXY(rect, radius, radius)
    if hard_shadow is not None:
        hx, hy = hard_shadow
        srect = sk.RRect.MakeRectXY(sk.Rect.MakeXYWH(x + hx, y + hy, w, h), radius, radius)
        canvas.drawRRect(srect, fill(INK, 0.92))
    elif shadow_alpha > 0:
        sx, sy = shadow_offset
        srect = sk.RRect.MakeRectXY(sk.Rect.MakeXYWH(x + sx, y + sy, w, h), radius, radius)
        canvas.drawRRect(srect, fill("000000", shadow_alpha, blur=shadow_blur))
    canvas.drawRRect(rrect, fill(bg))
    if border_w > 0:
        canvas.drawRRect(rrect, stroke(border, border_w))
    return rrect


def draw_pill(
    canvas: sk.Canvas,
    cx: float,
    cy: float,
    text: str,
    *,
    bg: str = LIME,
    fg: str = INK,
    border: str | None = None,
    size: float = 19.0,
    pad_x: float = 18.0,
    pad_y: float = 9.0,
    mono: bool = True,
    wght: float = 640.0,
    alpha: float = 1.0,
    dot_hex: str | None = None,
) -> tuple[float, float, float, float]:
    use_jp = _has_cjk(text)
    line = shaped_line(text, mono=(mono and not use_jp), jp=use_jp, wght=wght, tracking=0.02 if not use_jp else -0.01)
    tw = line.width(size)
    dot_space = 18.0 if dot_hex else 0.0
    pw = tw + pad_x * 2.0 + dot_space
    ph = size + pad_y * 2.0
    x = cx - pw * 0.5
    y = cy - ph * 0.5
    rr = sk.RRect.MakeRectXY(sk.Rect.MakeXYWH(x, y, pw, ph), ph * 0.5, ph * 0.5)
    canvas.drawRRect(rr, fill(bg, alpha))
    if border:
        canvas.drawRRect(rr, stroke(border, 1.8, alpha=alpha))
    if dot_hex:
        canvas.drawCircle(x + pad_x + 5.0, cy, 5.0, fill(dot_hex, alpha))
    placed_y = line.place(size, x + pad_x + dot_space, cy, align=0.0, center_ink=False)
    _, t_b, _, b_b = placed_y.ink
    dy = cy - (t_b + b_b) * 0.5
    canvas.save()
    canvas.translate(0.0, dy)
    canvas.drawPath(placed_y.path, fill(fg, alpha))
    canvas.restore()
    return (x, y, pw, ph)


def draw_brand_mark(
    canvas: sk.Canvas,
    cx: float,
    cy: float,
    scale: float = 1.0,
    *,
    ring_progress: float = 1.0,
    dot_scale: float = 1.0,
    angle_offset: float = 0.0,
    ring_color: str = LIME,
    dot_color: str = PAPER,
    alpha: float = 1.0,
) -> None:
    """Exact orbital brand mark from src/http/dashboard.rs (ICON_BRAND)."""
    rx = 10.0 * scale
    ry = 4.8 * scale
    sw = 2.2 * scale
    p = stroke(ring_color, width=sw, alpha=alpha)
    for deg in (-38.0 + angle_offset, 38.0 - angle_offset):
        canvas.save()
        canvas.translate(cx, cy)
        canvas.rotate(deg)
        oval = sk.Rect.MakeLTRB(-rx, -ry, rx, ry)
        if ring_progress >= 0.999:
            canvas.drawOval(oval, p)
        elif ring_progress > 0.001:
            path = sk.Path()
            path.addArc(oval, -90.0, 360.0 * clamp01(ring_progress))
            canvas.drawPath(path, p)
        canvas.restore()
    if dot_scale > 0.01:
        canvas.drawCircle(cx, cy, 2.7 * scale * dot_scale, fill(dot_color, alpha))


def draw_cursor(canvas: sk.Canvas, x: float, y: float, press: float = 0.0, alpha: float = 1.0) -> None:
    s = 1.0 - 0.14 * clamp01(press)
    canvas.save()
    canvas.translate(x, y)
    canvas.scale(s, s)
    path = sk.Path()
    path.moveTo(0, 0)
    path.lineTo(0, 28)
    path.lineTo(7.2, 21.8)
    path.lineTo(12.2, 32.2)
    path.lineTo(16.4, 30.2)
    path.lineTo(11.4, 19.8)
    path.lineTo(20.5, 19.2)
    path.close()
    canvas.save()
    canvas.translate(2.0, 3.0)
    canvas.drawPath(path, fill("000000", 0.28 * alpha, blur=3.0))
    canvas.restore()
    canvas.drawPath(path, fill(INK, alpha))
    canvas.drawPath(path, stroke(PAPER, width=2.2, alpha=alpha))
    canvas.restore()


def render_surface(draw_fn) -> np.ndarray:
    """Render a Skia drawing callback into an (H, W, 3) uint8 RGB NumPy array."""
    surface = sk.Surface(W, H)
    canvas = surface.getCanvas()
    draw_fn(canvas)
    info = sk.ImageInfo.Make(W, H, sk.ColorType.kRGBA_8888_ColorType, sk.AlphaType.kPremul_AlphaType)
    buf = np.empty((H, W, 4), dtype=np.uint8)
    surface.readPixels(info, buf, W * 4, 0, 0)
    return buf[:, :, :3].copy()
