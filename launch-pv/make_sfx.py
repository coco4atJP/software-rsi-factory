"""Prepare dry, physical tactile SFX assets for the Software RSI Factory launch film.

Combines trimmed mechanical transients from Wikimedia Commons Public Domain
recordings (Holga_shuttersound.ogg, Computer_keyboard.ogg) with subtle,
physically modeled dry impacts (no chimes, bells, coins, or generic whooshes).
"""

from pathlib import Path
import sys
import wave
import numpy as np
from scipy.signal import butter, sosfilt

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "studio"))
import rhythm  # noqa: E402

SR = 48000
OUT = ROOT / "audio" / "sfx"
OUT.mkdir(parents=True, exist_ok=True)


def write_wav(path: Path, data: np.ndarray) -> None:
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    peak = float(np.max(np.abs(arr)))
    if peak > 0.96:
        arr = arr * (0.96 / peak)
    pcm = np.clip(arr * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def bp(x: np.ndarray, lo: float, hi: float, order: int = 3) -> np.ndarray:
    sos = butter(order, [lo / (SR * 0.5), hi / (SR * 0.5)], btype="band", output="sos")
    return sosfilt(sos, x)


def lp(x: np.ndarray, hi: float, order: int = 3) -> np.ndarray:
    sos = butter(order, hi / (SR * 0.5), btype="low", output="sos")
    return sosfilt(sos, x)


def hp(x: np.ndarray, lo: float, order: int = 2) -> np.ndarray:
    sos = butter(order, lo / (SR * 0.5), btype="high", output="sos")
    return sosfilt(sos, x)


def main() -> None:
    rng = np.random.default_rng(2612)

    # 1. Real mechanical shutter latch from Holga_shuttersound.ogg (PD)
    shutter = rhythm.decode(str(ROOT / "audio" / "holga_shutter.ogg"), rate=SR, stereo=False)
    # Measured peak at 384.5 ms; slice 340ms..540ms so transient lands at ~44ms
    s_click = shutter[int(0.340 * SR) : int(0.540 * SR)].copy()
    s_click *= np.hanning(len(s_click)) ** 0.35
    s_click = hp(s_click, 140.0)
    write_wav(OUT / "shutter_latch.wav", s_click)

    # 2. Real dry keystroke transient from Computer_keyboard.ogg (PD)
    kbd = rhythm.decode(str(ROOT / "audio" / "computer_keyboard.ogg"), rate=SR, stereo=False)
    # Find crisp isolated peak in first 4 seconds
    seg = kbd[: 4 * SR]
    idx = int(np.argmax(np.abs(seg)))
    a = max(0, idx - int(0.025 * SR))
    b = min(len(kbd), a + int(0.140 * SR))
    k_tap = kbd[a:b].copy()
    k_tap *= np.linspace(1.0, 0.0, len(k_tap)) ** 1.4
    k_tap = bp(k_tap, 280.0, 7500.0)
    write_wav(OUT / "key_click.wav", k_tap)

    # 3. Crisp dry reject/block thud (low physical membrane + short damped knock, hit at 25ms)
    n = int(0.28 * SR)
    t = np.arange(n) / SR
    t0 = 0.025
    env = np.where(t >= t0, np.exp(-(t - t0) / 0.045), 0.0)
    env *= np.clip((t - (t0 - 0.004)) / 0.004, 0.0, 1.0)
    f_sweep = 128.0 * np.exp(-(t - t0).clip(0) / 0.032) + 54.0
    phase = 2.0 * np.pi * np.cumsum(f_sweep) / SR
    body = np.sin(phase) * env * 0.85
    knock_env = np.where(t >= t0, np.exp(-(t - t0) / 0.011), 0.0)
    knock = bp(rng.standard_normal(n), 320.0, 1900.0) * knock_env * 0.55
    write_wav(OUT / "reject_thud.wav", lp(body + knock, 3200.0))

    # 4. Seam split / precision hydraulic release (short filtered air + dry sub pulse, peak at 80ms)
    n = int(0.42 * SR)
    t = np.arange(n) / SR
    t_pk = 0.080
    air_env = np.exp(-0.5 * ((t - t_pk) / 0.042) ** 2) * 0.45 + np.where(
        t >= t_pk, np.exp(-(t - t_pk) / 0.11) * 0.35, 0.0
    )
    air = bp(rng.standard_normal(n), 420.0, 3600.0) * air_env
    sub_env = np.where(t >= t_pk, np.exp(-(t - t_pk) / 0.095), np.exp(-((t_pk - t) / 0.012) ** 2))
    sub = np.sin(2.0 * np.pi * (86.0 * np.exp(-(t - t_pk).clip(0) / 0.06) + 46.0) * t) * sub_env * 0.72
    write_wav(OUT / "seam_split.wav", lp(air + sub, 4800.0))

    # 5. Subtle mechanical tick (for Lean 4 theorem checks & topology step, peak at 12ms)
    n = int(0.09 * SR)
    t = np.arange(n) / SR
    t0 = 0.012
    tick_env = np.where(t >= t0, np.exp(-(t - t0) / 0.008), 0.0)
    tick = (
        np.sin(2.0 * np.pi * 1120.0 * (t - t0)) * 0.45
        + np.sin(2.0 * np.pi * 2480.0 * (t - t0)) * 0.25
        + bp(rng.standard_normal(n), 900.0, 4200.0) * 0.35
    ) * tick_env
    write_wav(OUT / "proof_tick.wav", tick)

    # 6. Wasm compile / clean lock impulse (tight tactile snap + short low-mid resonance, peak at 20ms)
    n = int(0.32 * SR)
    t = np.arange(n) / SR
    t0 = 0.020
    c_env = np.where(t >= t0, np.exp(-(t - t0) / 0.055), 0.0)
    snap_env = np.where(t >= t0, np.exp(-(t - t0) / 0.009), 0.0)
    tone = (
        np.sin(2.0 * np.pi * 196.0 * (t - t0)) * 0.45
        + np.sin(2.0 * np.pi * 293.66 * (t - t0)) * 0.30
    ) * c_env
    snap = bp(rng.standard_normal(n), 800.0, 5200.0) * snap_env * 0.55
    write_wav(OUT / "compile_lock.wav", lp(tone + snap, 6000.0))

    print("Generated SFX:")
    for f in sorted(OUT.glob("*.wav")):
        print(" ", f.name, f.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
