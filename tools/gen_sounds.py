#!/usr/bin/env python3
"""Synthesize the soft, MacBook-ish key click WAVs (no recordings used; pure math).

Each sound is a very short band-passed noise burst (mid-high, ~1.5-4 kHz) with a fast exponential decay,
plus a tiny low thump (~150-250 Hz). Output: lib/cuckcoding/sounds/*.wav (mono, 16-bit, 22.05 kHz).

    python3 tools/gen_sounds.py [outdir]
"""
import math
import os
import random
import struct
import sys
import wave

RATE = 22050
PEAK_DBFS = -20.0

# name: (duration ms, noise centre Hz, noise Q, noise decay ms, thump Hz, thump level, thump decay ms, seed)
SPECS = {
    "key1": (22, 2800, 1.2, 3.5, 210, 0.30, 5.0, 11),
    "key2": (24, 2400, 1.1, 4.0, 190, 0.32, 5.5, 22),
    "key3": (20, 3300, 1.3, 3.2, 230, 0.26, 4.5, 33),
    "key4": (23, 2600, 1.0, 3.8, 170, 0.34, 5.5, 44),
    "space": (34, 1800, 0.9, 6.0, 150, 0.55, 9.0, 55),
    "return": (32, 2100, 0.9, 5.0, 160, 0.50, 8.0, 66),
    "backspace": (25, 3000, 1.2, 3.6, 200, 0.28, 5.0, 77),
}


def bandpass(xs, fc, q):
    """RBJ biquad band-pass (constant 0 dB peak gain)."""
    w0 = 2 * math.pi * fc / RATE
    alpha = math.sin(w0) / (2 * q)
    b0, b1, b2 = alpha, 0.0, -alpha
    a0, a1, a2 = 1 + alpha, -2 * math.cos(w0), 1 - alpha
    x1 = x2 = y1 = y2 = 0.0
    out = []
    for x in xs:
        y = (b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2) / a0
        x2, x1, y2, y1 = x1, x, y1, y
        out.append(y)
    return out


def render(spec):
    ms, fc, q, nd, tf, tl, td, seed = spec
    n = int(RATE * ms / 1000)
    rng = random.Random(seed)
    noise = bandpass([rng.uniform(-1, 1) for _ in range(n)], fc, q)
    xs = []
    for i in range(n):
        t = i / RATE
        attack = min(1.0, t / 0.0004)  # 0.4 ms, avoids a hard pop
        env = attack * math.exp(-t / (nd / 1000))
        thump = tl * math.sin(2 * math.pi * tf * t) * math.exp(-t / (td / 1000))
        xs.append(noise[i] * env + thump * attack)
    fade = max(1, int(RATE * 0.002))  # 2 ms fade-out so the file ends at silence
    for i in range(fade):
        xs[n - 1 - i] *= i / fade
    top = max(abs(x) for x in xs) or 1.0
    g = (10 ** (PEAK_DBFS / 20)) / top
    return [int(round(x * g * 32767)) for x in xs]


def write_wav(path, samples):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))


def main(outdir=None):
    outdir = outdir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    "lib", "cuckcoding", "sounds")
    os.makedirs(outdir, exist_ok=True)
    for name, spec in SPECS.items():
        write_wav(os.path.join(outdir, name + ".wav"), render(spec))
    return sorted(SPECS)


if __name__ == "__main__":
    print(" ".join(main(sys.argv[1] if len(sys.argv) > 1 else None)))
