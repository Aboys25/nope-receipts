#!/usr/bin/env python3
"""One command: freeze snapshot -> captures -> narration from JSON -> render
-> backsound mixed under the voice -> verification report.

  python3 render_final.py --label 2026-12-14            # freeze live docs/ now
  python3 render_final.py --snapshot frozen-2026-12-11   # reuse a frozen copy

Output: out/nope-demo-<label>.mp4 + .srt, scenes-<label>.json (the exact
script + snapshot meta), captures-<label>/.  Nothing is uploaded anywhere.
"""
import argparse, json, os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, cwd=HERE,
                   env={**os.environ, "NO_PROXY": "127.0.0.1,localhost"}, **kw)
def probe(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                                   "-of", "json", str(path)], text=True)
    return json.loads(out)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", help="freeze live ../docs into frozen-<label> and render that")
    ap.add_argument("--snapshot", help="existing frozen dir (containing docs/)")
    ap.add_argument("--out", help="output mp4 (default out/nope-demo-<label>.mp4)")
    a = ap.parse_args()
    if bool(a.label) == bool(a.snapshot): sys.exit("give exactly one of --label / --snapshot")
    if a.label:
        snap = HERE / f"frozen-{a.label}"; label = a.label
        if snap.exists(): sys.exit(f"FATAL: {snap} exists; frozen snapshots are never overwritten")
        shutil.copytree(HERE.parent / "docs", snap / "docs")
        print(f"froze live docs/ -> {snap}")
    else:
        snap = (HERE / a.snapshot).resolve(); label = snap.name.removeprefix("frozen-")
    meta = json.loads((snap / "docs/data.json").read_text())
    print(f"snapshot generated {meta['generated_at_utc']}  receipts={meta['summary']['receipts']} "
          f"chain={meta['summary']['chain']['records']} verified={meta['summary']['chain']['verified']}")
    if not meta["summary"]["chain"]["verified"]: sys.exit("FATAL: chain not verified in snapshot")

    caps, scenes = f"captures-{label}", f"scenes-{label}.json"
    run(["node", "capture.mjs", snap / "docs", caps])
    run([sys.executable, "make_scenes.py", "--snapshot", snap, "--out", scenes, "--captures", caps])
    out = Path(a.out) if a.out else HERE / "out" / f"nope-demo-{label}.mp4"
    voice = out.with_name(out.stem + "-voice.mp4")
    run([sys.executable, "render_demo.py", "--scenes", scenes, "--out", voice, "--length-scale", "0.85"])  # measured ~150 spoken wpm; 0.95 gave 136 and 3:08

    dur = float(probe(voice)["format"]["duration"])
    music = HERE / "out" / "backsound.wav"
    run([sys.executable, "make_backsound.py", "--seconds", f"{dur + 1:.2f}", "--out", music])
    # Music well under the voice, ducked further whenever Piper speaks.
    fc = ("[1:a]volume=0.30,aresample=48000[mus];"
          "[0:a]aresample=48000,asplit=2[vox][key];"
          "[mus][key]sidechaincompress=threshold=0.02:ratio=6:attack=50:release=400[duck];"
          "[vox][duck]amix=inputs=2:duration=first:normalize=0,"
          "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]")
    run(["ffmpeg", "-y", "-v", "error", "-i", voice, "-i", music, "-filter_complex", fc,
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", out])
    shutil.copy(voice.with_suffix(".srt"), out.with_suffix(".srt"))

    p = probe(out); d = float(p["format"]["duration"])
    print("\n=== VERIFY ===")
    for st in p["streams"]:
        print(st["codec_type"], st["codec_name"], st.get("width", ""), st.get("height", ""),
              st.get("sample_rate", ""), st.get("channels", ""))
    print(f"duration {d:.2f}s ({int(d//60)}:{d%60:05.2f})  size {out.stat().st_size/1e6:.2f} MB  {out}")
    print("OVER 3:00 — TRIM BEFORE SUBMIT" if d > 180 else "within 3:00" +
          (" and inside the 2:15-2:45 target" if 135 <= d <= 165 else ", outside 2:15-2:45 target"))
    vol = subprocess.run(["ffmpeg", "-i", str(out), "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    print("\n".join(l.split("] ")[-1] for l in vol.splitlines() if "volume:" in l))
    print("Now extract one frame per scene and LOOK at them (FINAL-RENDER.md step 5).")

if __name__ == "__main__":
    main()
