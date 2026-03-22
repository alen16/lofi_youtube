# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`lofi_youtube` is a pipeline for generating looping "deep focus" lofi YouTube content. It combines AI-generated video (Google Veo 3.1 via Vertex AI) with royalty-free lofi audio to produce long-form YouTube videos (15–35 min) and vertical shorts (YouTube Shorts / TikTok / Instagram Reels).

## Configuration

- `config/rd-generate-32723c15f767.json` — GCP service account credentials for the `rd-generate` project (service account: `stanley-li@rd-generate.iam.gserviceaccount.com`). Never commit changes to this file or expose its contents.
- GCS bucket: `gs://veo-videos-generate/videos/`
- Required env vars: `GEMINI_API_KEY`, `BORING_API_KEY`, `GOOGLE_PROJECT_ID=rd-generate`, `GOOGLE_LOCATION=us-central1`

For GCP auth:
```bash
export GOOGLE_APPLICATION_CREDENTIALS="$PWD/config/rd-generate-32723c15f767.json"
gcloud auth activate-service-account --key-file "$GOOGLE_APPLICATION_CREDENTIALS"
```

## Architecture

All scripts live in `youtube-weekly/scripts/`. Run them from `youtube-weekly/` as working directory. Output goes to `youtube-weekly/output/` (gitignored). Prompts for Veo are in `youtube-weekly/prompts/`. Music library is in `music/long/` and `music/short/`. Committed thumbnails are in `youtube-weekly/assets/`.

### Pipeline (in order)

**1. Generate video (Veo 3.1 on Vertex AI)**
```bash
python3 scripts/generate_veo_video.py \
  --prompt-file prompts/veo_garden_patio_morning_focus_static_v1.txt \
  --keyfile ../config/rd-generate-32723c15f767.json \
  --project rd-generate --location us-central1 \
  --output-gcs-uri gs://veo-videos-generate/videos/
```
Or run end-to-end (generates, downloads, and builds final video):
```bash
python3 scripts/run_veo_and_build_35min.py \
  --prompt-file prompts/veo_cozy_tokyo_bedroom.txt \
  --keyfile ../config/rd-generate-32723c15f767.json \
  --project rd-generate --location us-central1 \
  --music ../music/long/track.mp3 \
  --out output/final_35min.mp4
```

**2. Fetch from GCS**
```bash
python3 scripts/fetch_latest_from_gcs.py \
  --bucket gs://veo-videos-generate/videos \
  --out output/source.mp4
```

**3. Trim to loop segment (if needed)**
```bash
python3 scripts/make_loop_segment.py \
  --in output/source.mp4 --out output/loop-segment.mp4 \
  --start 0 --duration 20
```

**4. Loop video to target duration**

Hard loop (fast):
```bash
python3 scripts/build_15min_video.py \
  --video output/loop-segment.mp4 --audio output/audio.mp3 \
  --out output/final_15min.mp4 --minutes 15
```

Crossfade loop (recommended when seam is visible):
```bash
python3 scripts/build_15min_video_crossfade.py \
  --video output/loop-segment.mp4 --audio output/audio.mp3 \
  --out output/final_15min.mp4 --minutes 15 --xfade 1.5
```

Auto-match audio duration with crossfade:
```bash
python3 scripts/build_video_to_match_audio.py \
  --video output/loop-segment.mp4 --audio ../music/long/track.mp3 \
  --out output/final.mp4 --xfade 1.5
```

**5. Download & mix audio**
```bash
# Download royalty-free tracks (updates CREDITS.md automatically)
python3 scripts/download_lofi_audio.py \
  "https://free-stock-music.com/..." --out output/audio-src

# Compose into 15-min audio (-16 LUFS, crossfades, fade-in/out)
python3 scripts/build_15min_audio.py \
  --audio output/audio-src/track1.mp3 output/audio-src/track2.mp3 \
  --out output/audio_15min.mp3 --minutes 15 --xfade 2 --fade 3
```

**6. Mux audio + video (if built separately)**
```bash
python3 scripts/mux_audio_video.py \
  --video output/final_15min_silent.mp4 \
  --audio output/audio_15min.mp3 \
  --out output/final_15min.mp4
# Add --no-normalize if audio is already at -16 LUFS
```

**7. Upload**
```bash
# Short-form: publishes to YouTube Shorts, TikTok, and Instagram Reels
python3 scripts/upload_short.py --video output/short_20s_vertical_9x16.mp4
# Add --dry-run to test without actually publishing

# Long-form YouTube only (GCS → signed URL → Boring rehost → YouTube)
python3 scripts/upload_youtube_long.py --video output/final_15min.mp4
```

## Dependencies

- Python 3 + venv (`youtube-weekly/venv/`); activate with `source youtube-weekly/venv/bin/activate`
- `pip install google-genai google-auth yt-dlp` (see `youtube-weekly/requirements.txt`; `yt-dlp` not listed but required)
- `ffmpeg` + `ffprobe`
- `gcloud` + `gsutil` (authenticated)
- `mcporter` CLI (for Boring MCP uploads); config expected at `/Users/allenwu/.openclaw/workspace/config/mcporter.json`

## Key Notes

- Always update `youtube-weekly/CREDITS.md` when using new music tracks. `download_lofi_audio.py` does this automatically; manual additions must follow the existing format.
- Veo prompts must specify **static/locked-off camera** and **subtle motion only** (steam, leaves, light flicker) for seamless looping.
- Audio targets −16 LUFS (YouTube standard). `build_15min_audio.py` and `mux_audio_video.py` both apply loudnorm via ffmpeg.
- `upload_youtube_long.py` routes through GCS + signed URL because large video files exceed argv limits for direct MCP upload.
- Unknown domains in `download_lofi_audio.py` require interactive confirmation; use `--confirm-license` only after verifying the license yourself.
