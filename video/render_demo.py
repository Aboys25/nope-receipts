#!/usr/bin/env python3
import os
import sys
import json
import hashlib
import subprocess
import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SCENES = BASE_DIR / "scenes.json"
OUT_DIR = BASE_DIR / "out"
CAPTURES_DIR = BASE_DIR / "captures"
TTS_CACHE_DIR = OUT_DIR / "tts"
CHROME_BIN = Path.home() / ".cache/ms-playwright/chromium-1255/chrome-linux64/chrome"
PIPER_BIN = Path.home() / "workspace/.venvs/video-design/bin/piper"
PIPER_MODEL = Path.home() / "workspace/.venvs/video-design/piper-voices/en_US-amy-medium.onnx"
FONT_PATH = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
LENGTH_SCALE = "0.95"  # set from --length-scale; see FINAL-RENDER.md for measured rates

def log(msg):
    print(f"[render_demo] {msg}", flush=True)

def fail(msg):
    print(f"[ERROR] {msg}", file=sys.stderr, flush=True)
    sys.exit(1)

def run_cmd(cmd, check=True, capture_output=False):
    log(f"Running: {' '.join(str(c) for c in cmd)}")
    res = subprocess.run(cmd, check=False, capture_output=capture_output, text=True)
    if check and res.returncode != 0:
        if capture_output:
            print(res.stdout)
            print(res.stderr)
        fail(f"Command failed with exit code {res.returncode}: {' '.join(str(c) for c in cmd)}")
    return res

def ensure_tools():
    if not CHROME_BIN.exists():
        fail(f"Headless Chrome not found at {CHROME_BIN}")
    if not PIPER_BIN.exists():
        fail(f"Piper binary not found at {PIPER_BIN}")
    if not PIPER_MODEL.exists():
        fail(f"Piper model not found at {PIPER_MODEL}")
    if not FONT_PATH.exists():
        fail(f"Font not found at {FONT_PATH}")
    for tool in ["ffmpeg", "ffprobe"]:
        if not subprocess.run(["which", tool], capture_output=True).returncode == 0:
            fail(f"Required tool '{tool}' not found in PATH")

def capture_screenshot(url, out_path, window_w=1920, window_h=1080, wait_ms=1500):
    # Preflight check
    import urllib.request
    import urllib.error
    try:
        req = urllib.request.Request(url.split('#')[0])
        with urllib.request.urlopen(req, timeout=5) as response:
            if response.getcode() >= 400:
                fail(f"URL {url} returned HTTP {response.getcode()}")
            if len(response.read()) == 0:
                fail(f"URL {url} returned empty body")
    except urllib.error.URLError as e:
        fail(f"URL {url} failed: {str(e)}")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    
    import uuid
    user_data_dir = Path("/tmp") / f"chrome-screenshot-{uuid.uuid4().hex}"
    user_data_dir.mkdir(parents=True, exist_ok=True)
    
    # Try preferred headless flags
    flags = [
        str(CHROME_BIN),
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        f"--user-data-dir={user_data_dir}",
        "--hide-scrollbars",
        "--force-device-scale-factor=1",
        f"--window-size={window_w},{window_h}",
        f"--virtual-time-budget={wait_ms}",
        f"--screenshot={out_path}",
        url
    ]
    res = subprocess.run(flags, capture_output=True, text=True)
    if res.returncode != 0 or not out_path.exists():
        log("New headless mode failed, trying old headless fallback...")
        flags[1] = "--headless"
        res = subprocess.run(flags, capture_output=True, text=True)
        if res.returncode != 0 or not out_path.exists():
            fail(f"Chrome screenshot failed for {url}\nStdout: {res.stdout}\nStderr: {res.stderr}")
    log(f"Captured screenshot: {out_path}")

def tts_generate(text, out_wav):
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    
    # Check cache by text hash
    text_hash = hashlib.sha256((LENGTH_SCALE + "|" + text).encode("utf-8")).hexdigest()
    cached_wav = TTS_CACHE_DIR / f"{text_hash}.wav"
    
    if cached_wav.exists():
        log(f"Using cached TTS for: '{text[:30]}...'")
        import shutil
        shutil.copy(cached_wav, out_wav)
        return

    log(f"Generating TTS for: '{text[:30]}...'")
    cmd = [
        str(PIPER_BIN),
        "-m", str(PIPER_MODEL),
        "--length-scale", LENGTH_SCALE,
        "-f", str(out_wav)
    ]
    
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stdout, stderr = p.communicate(input=text)
    if p.returncode != 0:
        fail(f"Piper TTS failed: {stderr}")
    
    import shutil
    shutil.copy(out_wav, cached_wav)

def get_audio_duration(wav_path):
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(wav_path)
    ]
    res = run_cmd(cmd, capture_output=True)
    return float(res.stdout.strip())

def split_narration(text, max_chars=75):
    words = text.split()
    lines = []
    current_line = []
    current_len = 0
    for w in words:
        if current_len + len(w) + 1 > max_chars:
            lines.append(" ".join(current_line))
            current_line = [w]
            current_len = len(w)
        else:
            current_line.append(w)
            current_len += len(w) + 1
    if current_line:
        lines.append(" ".join(current_line))
    return lines

def chunk_narration(text, max_lines=2, max_chars=75):
    """Sentence-aware subtitle chunks: never break mid-sentence unless the
    sentence itself is too long, and then only at a comma / dash / colon.
    (The old proportional word splitter produced chunks ending in "and".)"""
    import re
    budget = 118
    protected = re.sub(r'(\d)\.(\d)', lambda m: m.group(1)+chr(0)+m.group(2), text)  # decimals are not sentence ends
    sentences = [x.strip().replace(chr(0), '.') for x in re.findall(r'[^.!?]+[.!?]+|[^.!?]+$', protected) if x.strip()]
    units = []
    for sent in sentences:
        if len(sent) <= budget:
            units.append(sent); continue
        parts = [x.strip() for x in re.split(r'(?<=[,:;])\s+|\s+(?=—)', sent) if x.strip()]
        cur = ""
        for part in parts:
            if cur and len(cur) + 1 + len(part) > budget:
                units.append(cur); cur = part
            else:
                cur = (cur + " " + part).strip()
        if cur: units.append(cur)
    chunks, cur = [], ""
    for u in units:
        if cur and len(cur) + 1 + len(u) > budget:
            chunks.append(cur); cur = u
        else:
            cur = (cur + " " + u).strip()
    if cur: chunks.append(cur)
    return [split_narration(c, 70)[:max_lines] if len(split_narration(c, 70)) <= max_lines
            else split_narration(c, max_chars) for c in chunks]

def chunk_timings(chunks, voice_dur, hold_after):
    chars = [sum(len(l) for l in c) for c in chunks]
    total_chars = sum(chars)
    n_chunks = len(chunks)
    if n_chunks == 1 or total_chars == 0:
        return [(0.0, voice_dur + hold_after)]
    total_span = voice_dur + hold_after
    boundary_starts = [0.0]
    cum = 0
    for i in range(n_chunks - 1):
        cum += chars[i]
        boundary_starts.append(round(total_span * cum / total_chars, 3))
    boundary_starts.append(total_span)
    return [(boundary_starts[i], boundary_starts[i + 1]) for i in range(n_chunks)]

def create_subtitle_png(lines, out_png, width=1920, height=1080):
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    
    try:
        font = ImageFont.truetype(str(FONT_PATH), 42)
    except Exception:
        font = ImageFont.load_default()
        
    # Measure text block
    line_height = 50
    total_text_h = len(lines) * line_height
    
    # Position: bottom safe area, above bottom margin
    box_padding_x = 40
    box_padding_y = 20
    max_w = 0
    for l in lines:
        bbox = font.getbbox(l)
        w = bbox[2] - bbox[0]
        if w > max_w:
            max_w = w
            
    box_w = max_w + box_padding_x * 2
    box_h = total_text_h + box_padding_y * 2
    box_x = (width - box_w) // 2
    box_y = height - box_h - 100
    
    # Draw translucent dark bar
    draw.rounded_rectangle(
        [box_x, box_y, box_x + box_w, box_y + box_h],
        radius=12,
        fill=(15, 15, 15, 210)
    )
    
    # Draw text lines
    curr_y = box_y + box_padding_y
    for l in lines:
        bbox = font.getbbox(l)
        lw = bbox[2] - bbox[0]
        lx = box_x + (box_w - lw) // 2
        draw.text((lx, curr_y), l, font=font, fill=(255, 255, 255, 255))
        curr_y += line_height
        
    img.save(out_png, "PNG")

def process_scene(scene, idx, args):
    scene_id = scene.get("id", f"scene_{idx}")
    narration = scene.get("narration", "")
    hold_after = float(scene.get("hold_after_s", 0.4))
    
    log(f"Processing scene {idx}: {scene_id}")
    
    # 1. Image / Capture
    img_path = None
    if "image" in scene:
        img_path = BASE_DIR / scene["image"]
        if not img_path.exists():
            fail(f"Scene {scene_id} specified image {img_path} which does not exist")
    elif "capture" in scene:
        cap = scene["capture"]
        url = cap["url"]
        wait_ms = cap.get("wait_ms", 1500)
        win = cap.get("window", [1920, 1080])
        img_path = CAPTURES_DIR / f"{scene_id}.png"
        if args.recapture or not img_path.exists():
            capture_screenshot(url, img_path, win[0], win[1], wait_ms)
        else:
            log(f"Using existing screenshot: {img_path}")
    else:
        fail(f"Scene {scene_id} has neither 'image' nor 'capture'")
        
    # 2. TTS Audio
    wav_path = OUT_DIR / f"segment_{idx}_{scene_id}.wav"
    # Piper has no number text-normalisation: scenes may carry a spoken
    # rendering ("zero point three zero nine one") while subtitles keep digits.
    tts_generate(scene.get("narration_tts") or narration, wav_path)
    voice_dur = get_audio_duration(wav_path)
    total_dur = voice_dur + hold_after
    
    log(f"Scene duration: voice={voice_dur:.2f}s, hold={hold_after}s, total={total_dur:.2f}s")
    
    # Pad audio with silence to exact total_dur and resample to 44100 stereo for concat consistency
    padded_wav = OUT_DIR / f"segment_{idx}_{scene_id}_padded.wav"
    run_cmd([
        "ffmpeg", "-y",
        "-i", str(wav_path),
        "-af", f"apad,atrim=0:{total_dur},aresample=44100,aformat=channel_layouts=stereo",
        str(padded_wav)
    ])
    
    # 3. Subtitles (chunked)
    sub_pngs = []
    chunks = chunk_narration(narration, max_lines=2, max_chars=75)
    n_chunks = max(1, len(chunks))
    for ci, chunk in enumerate(chunks):
        sub_png = OUT_DIR / f"sub_{idx}_{scene_id}_c{ci}.png"
        create_subtitle_png(chunk, sub_png)
        sub_pngs.append(sub_png)
    
    # For 1 chunk, use input 1; for n>1, inputs 1..n
    # Input layout: 0=image, 1=first subtitle png, ..., n=last subtitle png, n+1=audio
    audio_input_idx = n_chunks + 1
    
    # 4. Render scene video segment (supersample image to 3840x2160 for smooth zoompan, then scale to 1920x1080)
    # Zoom setup
    zoom_range = scene.get("zoom", [1.0, 1.0])
    focus = scene.get("focus", [0.5, 0.5])
    
    fps = 30
    n_frames = int(round(total_dur * fps))
    
    seg_mp4 = OUT_DIR / f"segment_{idx}_{scene_id}.mp4"
    
    z_start, z_end = zoom_range[0], zoom_range[1]
    zoom_expr = f"'{z_start} + ({z_end}-{z_start})*min(on/{n_frames},1)'"
    x_expr = f"'(iw-iw/zoom)*{focus[0]}'"
    y_expr = f"'(ih-ih/zoom)*{focus[1]}'"
    
    filter_complex = (
        f"[0:v]scale=2560:1440:force_original_aspect_ratio=increase,crop=2560:1440[v0];"
        f"[v0]zoompan=z={zoom_expr}:x={x_expr}:y={y_expr}:d={n_frames}:s=1920x1080:fps={fps}[v_zoom];"
    )
    
    timings = chunk_timings(chunks, voice_dur, hold_after)
    
    if n_chunks == 1:
        start_t, end_t = timings[0]
        filter_complex += (
            f"[v_zoom][1:v]overlay=0:0:enable='between(t,{start_t:.3f},{end_t:.3f})'[v_out0]"
        )
        prev = "v_out0"
    else:
        prev = "v_zoom"
        for ci in range(n_chunks):
            start_t, end_t = timings[ci]
            out_tag = f"v_out{ci}" if ci == n_chunks - 1 else f"v_out{ci}"
            filter_complex += (
                f"[{prev}][{ci+1}:v]overlay=0:0:enable='between(t,{start_t:.3f},{end_t:.3f})'[{out_tag}];"
            )
            prev = out_tag
        filter_complex = filter_complex.rstrip(";")
    
    # Build the ffmpeg command
    ffmpeg_cmd = [
        "ffmpeg", "-y",
        "-i", str(img_path),
    ]
    for p in sub_pngs:
        ffmpeg_cmd += ["-loop", "1", "-i", str(p)]
    ffmpeg_cmd += [
        "-i", str(padded_wav),
        "-filter_complex", filter_complex,
        "-map", f"[{prev}]", "-map", f"{audio_input_idx}:a",
        "-t", f"{total_dur}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-preset", "fast",
        "-c:a", "aac", "-b:a", "192k",
        str(seg_mp4)
    ]
    run_cmd(ffmpeg_cmd)
    
    return seg_mp4, total_dur, len(narration.split()), chunks, timings

def main():
    parser = argparse.ArgumentParser(description="Render Nope demo video pipeline")
    parser.add_argument("--scenes", default=str(DEFAULT_SCENES), help="Path to scenes JSON")
    parser.add_argument("--out", default=str(OUT_DIR / "demo.mp4"), help="Output video path")
    parser.add_argument("--recapture", action="store_true", help="Force fresh screenshots")
    parser.add_argument("--length-scale", default="0.95", help="Piper length scale (lower = faster)")
    args = parser.parse_args()
    global LENGTH_SCALE; LENGTH_SCALE = args.length_scale

    ensure_tools()

    scenes_path = Path(args.scenes)
    if not scenes_path.exists():
        fail(f"Scenes file not found at {scenes_path}")

    with open(scenes_path, "r", encoding="utf-8") as f:
        scenes = json.load(f)

    # Accept both a bare list and {"scenes": [...]}
    if isinstance(scenes, dict):
        scenes = scenes.get("scenes", [])

    if not isinstance(scenes, list) or len(scenes) == 0:
        fail("Scenes file must be a non-empty JSON list or object with 'scenes' key")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CAPTURES_DIR.mkdir(parents=True, exist_ok=True)

    segment_files = []
    timing_table = []
    chunk_info_list = []
    current_time = 0.0
    total_words = 0

    for idx, scene in enumerate(scenes):
        seg_mp4, dur, words, chunks, timings = process_scene(scene, idx, args)
        segment_files.append(seg_mp4)
        timing_table.append({
            "scene": scene.get("id", f"scene_{idx}"),
            "start": current_time,
            "duration": dur,
            "voice_dur": dur - float(scene.get("hold_after_s", 0.4)),
            "words": words
        })
        chunk_info = []
        for ci, (chunk, (t0, t1)) in enumerate(zip(chunks, timings)):
            chunk_info.append({
                "text": " ".join(chunk),
                "start": current_time + t0,
                "end": current_time + t1
            })
            log(f"  Scene {idx} chunk {ci}: '{' '.join(chunk)}' [{current_time + t0:.3f} - {current_time + t1:.3f}]")
        chunk_info_list.append(chunk_info)
        current_time += dur
        total_words += words

    log(f"Total video duration: {current_time:.2f}s ({total_words} words)")
    if current_time > 175.0:
        log("WARNING: Total video duration exceeds 175 seconds!")

    # Concat segments using ffmpes concat demuxer
    concat_list_path = OUT_DIR / "concat_list.txt"
    with open(concat_list_path, "w", encoding="utf-8") as f:
        for seg in segment_files:
            f.write(f"file '{seg.resolve()}'\n")

    raw_out_mp4 = OUT_DIR / "raw_concat.mp4"
    run_cmd([
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(concat_list_path),
        "-c", "copy",
        str(raw_out_mp4)
    ])

    # Final loudnorm and faststart
    final_out_path = Path(args.out)
    final_out_path.parent.mkdir(parents=True, exist_ok=True)
    
    run_cmd([
        "ffmpeg", "-y",
        "-i", str(raw_out_mp4),
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(final_out_path)
    ])

    # Generate SRT sidecar
    srt_path = final_out_path.with_suffix(".srt")
    with open(srt_path, "w", encoding="utf-8") as f:
        srt_counter = 1
        for i, entry in enumerate(timing_table):
            s_start = entry["start"]
            s_dur = entry["duration"]
            s_end = s_start + s_dur
            
            # Format SRT timestamp: HH:MM:SS,mmm
            def fmt_ts(sec):
                h = int(sec // 3600)
                m = int((sec % 3600) // 60)
                s = int(sec % 60)
                ms = int(round((sec - int(sec)) * 1000))
                return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
            
            # Find matching scene narration
            scene = scenes[i]
            narration = scene.get("narration", "")
            chunks = chunk_narration(narration, max_lines=2, max_chars=75)
            timings = chunk_timings(chunks, entry["voice_dur"], float(scene.get("hold_after_s", 0.4)))
            
            # Write one SRT entry per chunk
            for ci, (chunk, (t0, t1)) in enumerate(zip(chunks, timings)):
                chunk_start = s_start + t0
                chunk_end = s_start + t1
                
                f.write(f"{srt_counter}\n")
                f.write(f"{fmt_ts(chunk_start)} --> {fmt_ts(chunk_end)}\n")
                f.write(f"{' '.join(chunk)}\n\n")
                srt_counter += 1

    print("\n=== TIMING TABLE ===")
    print(f"{'Scene':<15} | {'Start (s)':<10} | {'Duration (s)':<12} | {'Words':<6}")
    print("-" * 51)
    for entry in timing_table:
        print(f"{entry['scene']:<15} | {entry['start']:<10.2f} | {entry['duration']:<12.2f} | {entry['words']:<6}")
    print("-" * 51)
    print(f"Total Duration: {current_time:.2f}s")
    print(f"Output rendered to: {final_out_path}")
    print(f"Subtitles written to: {srt_path}")

if __name__ == "__main__":
    main()
