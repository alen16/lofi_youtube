# YouTube Weekly

Pipeline to generate a looping ~15 minute “deep focus” video (Veo clip + lofi audio) and prepare upload metadata.

## Prereqs

- macOS/Linux
- `gcloud` + `gsutil` authenticated for project `rd-generate`
- `ffmpeg`
- Env vars available to the Gateway (LaunchAgent recommended):
  - `GEMINI_API_KEY`
  - `BORING_API_KEY`
  - `GOOGLE_PROJECT_ID=rd-generate`
  - `GOOGLE_LOCATION=us-central1`

Veo output bucket:
- `gs://veo-videos-generate/videos/`

## What this repo does

1) Pull the latest Veo output video from GCS
2) Trim it to a seamless loop segment (or accept the whole clip)
3) Loop the video to ~15:00
4) Download royalty-free lofi audio → `output/audio-src/`; update CREDITS.md
5) Mix N audio tracks into a single 15-min MP3 with crossfades + loudnorm
6) Mux audio + silent video → `output/final_15min.mp4`
7) Produce thumbnail + YouTube title/hashtags
8) Upload via Boring MCP (Shorts/Reels/TikTok uploader available)

## Quick start

```bash
cd ~/git/lofi_youtube
python3 src/lofi_youtube/fetch_latest_from_gcs.py \
  --bucket gs://veo-videos-generate/videos \
  --out output/source.mp4

# Optional: pick an exact loop segment if the clip isn't inherently seamless
python3 src/lofi_youtube/make_loop_segment.py \
  --in output/source.mp4 \
  --out output/loop-segment.mp4 \
  --start 0 \
  --duration 20

# Hard loop (fast path)

```bash
python3 src/lofi_youtube/build_15min_video.py \
  --video output/loop-segment.mp4 \
  --audio output/audio.mp3 \
  --out output/final_15min.mp4 \
  --minutes 15
```

# Crossfade loop (recommended)

If the loop seam is visible, use crossfade looping:

```bash
python3 src/lofi_youtube/build_15min_video_crossfade.py \
  --video output/loop-segment.mp4 \
  --audio output/audio.mp3 \
  --out output/final_15min.mp4 \
  --minutes 15 \
  --xfade 1.5
```

## Audio pipeline (steps 4–6)

### Step 4 — Download tracks

```bash
cd ~/git/lofi_youtube
python3 src/lofi_youtube/download_lofi_audio.py \
  "https://pixabay.com/music/..." \
  "https://mixkit.co/free-stock-music/..." \
  --out output/audio-src
```

- Known royalty-free domains are accepted automatically.
- Unknown domains trigger an interactive confirmation prompt; bypass with `--confirm-license` only when you have verified the license yourself.
- Metadata is appended to `CREDITS.md` automatically.

### Step 5 — Build 15-min audio

```bash
python3 src/lofi_youtube/build_15min_audio.py \
  --audio output/audio-src/track1.mp3 output/audio-src/track2.mp3 \
  --out   output/audio_15min.mp3 \
  --minutes 15 \
  --xfade 2 \
  --fade  3
```

Tracks are looped/repeated as needed. Crossfades are applied between every adjacent pair. Output is loudness-normalised to −16 LUFS with a 3 s fade-in/out.

### Step 6 — Mux audio + video

```bash
python3 src/lofi_youtube/mux_audio_video.py \
  --video output/final_15min_silent.mp4 \
  --audio output/audio_15min.mp3 \
  --out   output/final_15min.mp4
```

Video is stream-copied (no re-encode). Audio receives a second loudnorm pass + fades and is encoded as AAC 192 kbps. Pass `--no-normalize` to skip normalization if audio is already at target LUFS.

---

## Notes

- For “hard to notice” looping: use a clip with subtle motion (candle flame, dust motes, light flicker).
- Crossfade looping hides small mismatches between first/last frames.

## GCP auth (service account)

You said the service account key is stored at:
- `./config/rd-generate-32723c15f767.json`

For commands that use `gsutil`, run:

```bash
export GOOGLE_APPLICATION_CREDENTIALS="$PWD/config/rd-generate-32723c15f767.json"
gcloud auth activate-service-account --key-file "$GOOGLE_APPLICATION_CREDENTIALS"
```

(Do not commit the JSON key file; it is ignored by the repo .gitignore.)


## Upload a vertical short (YouTube Shorts / TikTok / Instagram Reels)

This uses the Boring MCP server via `mcporter`.

```bash
python3 src/lofi_youtube/upload_short.py \
  --video output/short_20s_vertical_9x16.mp4
```

Notes:
- Upload order: YouTube Shorts → TikTok → Instagram Reels.
- Instagram publishes only if your Instagram account is connected in Boring.
- If Instagram returns a photo/image-type post, the script retries automatically.
