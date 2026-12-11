# README-pipeline.md

## Overview
Automated video rendering pipeline for **Nope** demo videos. Driven entirely by Python stdlib + Pillow + Headless Chromium + Piper TTS + FFmpeg.

## Prerequisites
- FFmpeg / ffprobe in PATH (`/usr/bin/ffmpeg`)
- Headless Chromium (`~/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome`)
- Piper TTS venv (`~/workspace/.venvs/video-design/`)

## Scenes Format
The pipeline accepts two scene JSON formats:
- Bare list: `[{"id": "...", "narration": "...", ...}]`
- Object form: `{"_comment": "...", "scenes": [{"id": "...", "narration": "...", ...}]}`

Both forms are supported. The `_comment` key is ignored.

## Subtitle Chunking
Narration is split into chunks of at most 2 lines (each line ≤75 characters). Chunk count is decided by total estimated lines; if the last chunk is much smaller than average (<35%), words are redistributed evenly. Each chunk gets its own subtitle PNG and SRT entry, timed proportionally by character count across the voice + hold duration. Chunks are overlaid sequentially with `enable='between(t,a,b)'` so they never stack. SRT uses a global sequential counter (1..N).

## Subtitle Band Pixel-Diff Proof
To verify subtitle chunks advance correctly: extract two frames from the test video at times within different chunks of the long scene, crop the bottom 300px band, and count pixels that differ by more than 10 in any channel between the two frames. Report the count and the band size.

## Server Without Hanging
To run the test render, start the HTTP server with `setsid` so it doesn't block the shell:
```bash
setsid python3 -m http.server 8765 -d . \
  > /tmp/nope-http.log 2>&1 < /dev/null &
sleep 1; curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/test/fixture.html
```
Kill the server after the render completes:
```bash
lsof -i :8765 | grep -i listen | awk '{print $2}' | xargs -r kill -9
```

## Commands

### 1. Serve Documentation (Required for local captures)
```bash
setsid python3 -m http.server 8765 -d . \
  > /tmp/nope-http.log 2>&1 < /dev/null &
```

### 2. Run Test Render (Deliverable 2)
```bash
python3 ./render_demo.py \
  --scenes ./test/scenes.test.json \
  --out ./out/pipeline-test.mp4
```

### 3. Run Production Render (Deliverable 1)
```bash
python3 ./render_demo.py \
  --scenes ./scenes.json \
  --out ./out/demo.mp4
```
Use `--recapture` to force fresh screenshots via headless Chromium.

## Directory Structure
- `video/scenes.json` — Product scenes and narration script.
- `video/test/scenes.test.json` — Proof test scenes (includes a 45+ word scene for subtitle chunking proof).
- `video/test/fixture.html` — Test receipt HTML page.
- `video/captures/` — Cached Chromium screenshots.
- `video/out/` — Rendered MP4s, SRT subtitles, and TTS audio caches (`video/out/tts/`).

## Voice Speed
To adjust voice speed, modify `--length-scale` in `render_demo.py` (default `0.95`). Lower values speed up speech, higher values slow it down.

## Known Limits
- Headless Chromium operates on local files or `http://127.0.0.1` only (external https through the VM proxy is disabled).
- Piper TTS uses offline `en_US-amy-medium` voice model.
- Segments are combined with clean hard cuts and optional smooth zoompan push-ins.
- Audio is loudnorm'd once at the final concat stage (per-TTS loudnorm was removed to avoid double loudnorm).

## Preflight (added after a real catch)
Every capture URL is fetched before screenshotting; HTTP >=400, connection
error, or an empty body aborts the render loudly. This exists because an
early test render silently filmed a 404 page under perfect subtitles.
Export `NO_PROXY=127.0.0.1,localhost` if your environment uses a proxy.
