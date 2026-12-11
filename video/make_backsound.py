#!/usr/bin/env python3
"""Original ambient backsound, synthesised locally (stdlib only).

No samples, no downloads, nothing copyrighted: slow sine-partial pads over
Am - F - C - G(add9 colours), one chord per 8 s, crossfaded, with a very
soft low pulse.  Written for this video; free to use with the repo (MIT).
Usage: python3 make_backsound.py --seconds 180 --out out/backsound.wav
"""
import argparse, math, struct, wave
from pathlib import Path

SR = 48000
# (root Hz, [semitone offsets])  Am9, Fmaj9, Cmaj9, G6/9 -- low, warm register
CHORDS = [(110.0, [0, 12, 15, 19, 26]), (87.31, [0, 12, 16, 19, 26]),
          (65.41, [12, 19, 24, 28, 38]), (98.0, [0, 12, 16, 19, 21])]
CHORD_S, XFADE = 8.0, 2.5

def tone(freq, t, gain):
    # sine + quiet 2nd/3rd partials, slow breathing so it never feels static
    b = 0.85 + 0.15 * math.sin(2 * math.pi * 0.07 * t + freq)
    return gain * b * (math.sin(2*math.pi*freq*t) + 0.28*math.sin(4*math.pi*freq*t)
                       + 0.07*math.sin(6*math.pi*freq*t))

def chord_at(idx, t):
    root, offs = CHORDS[idx % len(CHORDS)]
    gains = [0.50, 0.30, 0.24, 0.20, 0.12]
    return sum(tone(root * 2**(o/12), t, g) for o, g in zip(offs, gains))

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--seconds", type=float, default=180)
    ap.add_argument("--out", default="out/backsound.wav"); a = ap.parse_args()
    n = int(a.seconds * SR); frames = bytearray()
    for i in range(n):
        t = i / SR
        idx = int(t // CHORD_S); into = t - idx * CHORD_S
        v = chord_at(idx, t)
        if into < XFADE and idx:  # equal-power crossfade from previous chord
            k = into / XFADE
            v = chord_at(idx - 1, t) * math.cos(k * math.pi/2) + v * math.sin(k * math.pi/2)
        pulse = 0.05 * math.sin(2*math.pi*55*t) * max(0.0, math.sin(2*math.pi*t/4))**3
        env = min(1.0, t/1.5, max(0.0, (a.seconds - t)/3.0))
        x = max(-1.0, min(1.0, (v * 0.42 + pulse) * env))
        # gentle stereo width: right channel a hair softer and phase-shifted by gain only
        frames += struct.pack("<hh", int(x * 28000), int(x * 25500))
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(bytes(frames))
    print(f"backsound {a.seconds:.1f}s -> {out} (original local synth, no samples)")

if __name__ == "__main__":
    main()
