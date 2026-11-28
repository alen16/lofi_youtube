# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`lofi_youtube` generates daily 1-hour "deep focus" lofi YouTube videos. Each day a scene image is sourced (user-curated, pre-generated, or live Gemini image generation on Vertex AI), a 60-minute audio mix is assembled from royalty-free MP3s, and the two are combined into a 1-hour video uploaded to YouTube via OAuth.

A secondary pipeline (older scripts) supports short-form content (YouTube Shorts / TikTok / Instagram Reels) using Veo 3.1 video clips.

## Configuration

- **All AI calls go through Vertex AI on the LLC project** `project-244e7cbb-3c3c-4c56-80a` (account allenwu.ai.llc@gmail.com) so usage and billing live in one place — no API keys, no OpenRouter, no `gen-lang-client-0030621584` service accounts (deprecated). `src/lofi_youtube/vertex_common.py` holds the project, model fallback lists and the `generate_image` / `generate_text` helpers; new AI code should use it.
- **Auth**: ADC only — `gcloud auth application-default login` (optionally `--impersonate-service-account=line-bot-vertex@project-244e7cbb-3c3c-4c56-80a.iam.gserviceaccount.com`). Service-account key creation is blocked by org policy (`iam.disableServiceAccountKeyCreation`), so there is no keyfile path.
- **Models**: Imagen is NOT available on this project (all `imagen-*` ids 404). Images use `gemini-3-pro-image` (global, native ~5.5K, `image_size="4K"`) → `gemini-3.1-flash-image` → `gemini-2.5-flash-image`; text uses `gemini-3.5-flash` → `gemini-2.5-flash`; Veo 3.1 only in `us-central1`. Use GA ids — `-preview` ids show up in `models.get` but 404 on generate. `models.list(config={"query_base": True})` shows what's callable. 429s are retried with backoff (15/45/90s) before falling back.
- **Python runtime**: `/Users/allenwu/opt/anaconda3/envs/llm_sample/bin/python3` (3.11; only env with `google-genai` installed)
- **YouTube OAuth**: `resources/config/client_secret_*.json` (several clients; the uploader picks the one matching the cached token's `client_id`); token cached to `resources/config/youtube_oauth_token.json`. First run opens a browser for Google sign-in.

## Directory Layout

Run everything from the repo root (`lofi_youtube/`).

```
lofi_youtube/
  src/lofi_youtube/    All Python modules + standalone tools (vertex_common, generate_*, build_*, upload_*, …)
    paths.py           The ONLY place that defines repo paths — import from it, never hardcode
  scripts/             Pipeline entry points (daily_song_motion_pipeline.py, daily_lofi_pipeline.py)
                       + launchers (run_pipeline_resume.command, launch_pipeline.applescript, disable_daily_cron.sh)
  resources/
    image/             icon/icon.png (logo), prompts/dayN.txt (day prompts), theme_images/, styles/, cat/, …
    music/             Royalty-free MP3s used by the pipelines
    music-unorganized/ Raw downloads, not used by pipelines
    video/             Source video clips (in subfolders)
    prompts/           Legacy Imagen/Veo prompt .txt files (standalone scripts)
    config/            themes.json (committed); OAuth client secrets, youtube_oauth_token.json,
                       song_history.json, *.env (all gitignored, never commit)
  output/              Generated files (gitignored): YYYY-MM-DD/ daily dirs, cron.log
  CREDITS.md, README.md, requirements.txt
```

Entry points in `scripts/` put `src/lofi_youtube/` on `sys.path`; modules in `src/lofi_youtube/` import each other flat (`from vertex_common import …`, `from paths import …`).

## Daily Song Motion Pipeline (`scripts/daily_song_motion_pipeline.py`) — what cron runs

One song per day; the song title (MP3 filename stem) seeds everything:
1. Pick an unused MP3 from `resources/music/` (history in `resources/config/song_history.json`; restarts the cycle when all are used)
2. Gemini: title → `scene_name`, `image_prompt` (subject centered for the 9:16 crop), `motion_prompt`
3. Gemini image → 4K `source.png`
4. Veo 3.1 (`veo-3.1-generate-001`, 1080p, no Veo audio) → 8 s `veo_clip.mp4`. Veo 3.1 tops out at 1080p.
5. Ping-pong unit: frames 0..N-1 forward + N-2..1 reversed (no duplicated frames, so the seam is invisible)
6. `long.mp4`: unit looped for the song length, lanczos-upscaled to 3840×2160
7. `short.mp4`: one 16 s unit, center-cropped to 1080×1920, first 16 s of the song
8. Gemini SEO for both, thumbnail, then both uploaded **public** via `upload_youtube_oauth.py`; the Short's description links the long video

Outputs go to `output/YYYY-MM-DD/motion/`; `state.json` makes reruns resume (song, prompts, SEO, upload URLs).

```bash
python3 scripts/daily_song_motion_pipeline.py                 # full run + upload
python3 scripts/daily_song_motion_pipeline.py --skip-upload   # build only
python3 scripts/daily_song_motion_pipeline.py --dry-run
python3 scripts/daily_song_motion_pipeline.py --song "Cold Coffee.mp3" --date 2026-11-29
```

## Daily Pipeline (`scripts/daily_lofi_pipeline.py`)

The original 1-hour pipeline (cron currently disabled in favour of the song motion pipeline).

```bash
# Full run (generates image, builds audio, builds video, uploads to YouTube)
python3 scripts/daily_lofi_pipeline.py

# 2-minute test video (real image generation, no upload)
python3 scripts/daily_lofi_pipeline.py --test

# Reuse a pre-existing image (skips the image generation call)
python3 scripts/daily_lofi_pipeline.py --skip-generate --source output/myimage.png

# Build video + audio only, skip upload (useful for Claude scheduler workflow)
python3 scripts/daily_lofi_pipeline.py --skip-upload

# Dry run (shows plan, no execution)
python3 scripts/daily_lofi_pipeline.py --dry-run

# Override date for scene selection
python3 scripts/daily_lofi_pipeline.py --date 2026-05-06

# Reproducible music selection
python3 scripts/daily_lofi_pipeline.py --seed 42

# Animated waveform visualizer instead of static image
python3 scripts/daily_lofi_pipeline.py --visualizer

# 25/5 Pomodoro study timer (implies --visualizer)
python3 scripts/daily_lofi_pipeline.py --visualizer --pomodoro
python3 scripts/daily_lofi_pipeline.py --pomodoro --test   # 2-min, 2 compressed cycles
```

### Pomodoro mode (`--pomodoro`)

60 min = 2 × (25 focus + 5 break), in the style of Lofi Girl's study timers. `src/lofi_youtube/pomodoro.py` builds the schedule (scaled for `--test`/`--minutes`), synthesizes a two-note bell (rising = focus starts, falling = break starts) and writes `audio_pomodoro.m4a` (music trimmed to the exact schedule length + chimes). `build_visualizer_video.py --pomodoro focus:1500,break:300,...` draws the top-center "FOCUS · 1/2" label, mm:ss countdown and progress bar with PIL (Homebrew ffmpeg has no `drawtext`). SEO uses a Pomodoro-specific Gemini prompt with the focus/break timestamp block; day-prompt titles are reduced to their "scene • chapter" part.

### Pipeline Steps

**Step 1 — Scene image** (priority order):
1. `--source` / `--skip-generate` override
2. Already-existing `output/YYYY-MM-DD/source.png` (idempotent reruns)
3. `resources/image/theme_images/theme_NN_*.png` — user-curated image for today's weekday
4. `output/theme_images/<theme_id>_styleN.png` — pre-generated via `pregenerate_theme_images.py`
5. Live generation via `generate_imagen.py` (name kept for callers; uses Gemini image models via `vertex_common.py`, normalized to 3840×2160)

**Step 1a — SEO content**: calls Gemini on Vertex AI (`vertex_common.generate_text`) to generate YouTube title and description. Falls back to static title from `themes.json`.

**Step 1b — Thumbnail**: `generate_thumbnail.py` → 1280×720 JPEG with title text and logo overlay.

**Step 2 — Audio mix**: each theme in `themes.json` has a curated `music` list of MP3 filenames from `resources/music/`. The pipeline shuffles the curated list, selects tracks to fill the target duration, then builds a loudnorm-normalized AAC mix with `acrossfade` crossfades via ffmpeg. Target: −16 LUFS.

**Step 3 — Video encode**: `ffmpeg -loop 1 -tune stillimage -fps 1` — static image + audio at 4K UHD (3840×2160), 1 fps.

**Step 4 — Upload**: `upload_youtube_oauth.py` → YouTube Data API v3 (resumable upload, 8 MB chunks) with thumbnail set via a follow-up API call.

### Theme Configuration (`resources/config/themes.json`)

7 themes (Mon–Sun), each with:
- `id`, `weekday` (0=Mon), `name`, `day`
- `prompts`: array of 4 style variants (photorealistic, oil painting, watercolor, Ghibli anime) — pipeline rotates by ISO week number
- `music`: curated list of MP3 filenames from `resources/music/` for this scene's vibe
- `title`, `description`: static SEO fallback if Gemini text generation fails

Legacy `resources/prompts/imagen_daily_*.txt` files are superseded by `themes.json` but remain for standalone `generate_imagen.py` usage.

### Crontab (system cron, not Claude CronCreate)
```
0 10 * * *  cd /Users/allenwu/git/lofi_youtube && python3 scripts/daily_song_motion_pipeline.py >> output/cron.log 2>&1
# disabled: daily_lofi_pipeline.py --visualizer --pomodoro (10am), src/lofi_youtube/cleanup_old_outputs.py (Sun 6am)
```

## Individual Scripts

```bash
# Pre-generate all 7×4 theme images (7 themes × 4 style variants)
python3 src/lofi_youtube/pregenerate_theme_images.py              # all themes, all styles
python3 src/lofi_youtube/pregenerate_theme_images.py --theme ocean_cabin_dawn --style 0
python3 src/lofi_youtube/pregenerate_theme_images.py --dry-run

# Generate a 4K scene image directly
python3 src/lofi_youtube/generate_imagen.py \
  --prompt-file resources/prompts/imagen_daily_mon.txt \
  --out output/scene.png --aspect-ratio 16:9

# Generate a thumbnail
python3 src/lofi_youtube/generate_thumbnail.py \
  --bg output/2026-05-03/source.png --logo resources/image/icon/icon.png \
  --title "DEEP FOCUS LOFI" --out output/2026-05-03/thumbnail.jpg

# Weekly cleanup (removes output files older than 7 days)
python3 src/lofi_youtube/cleanup_old_outputs.py [--dry-run] [--max-age-days 14]

# Upload a video directly to YouTube via OAuth
python3 src/lofi_youtube/upload_youtube_oauth.py \
  --video output/2026-05-03/1hr.mp4 --title "My Title" --desc "..." \
  [--thumbnail output/2026-05-03/thumbnail.jpg]

# Upload via Boring MCP (legacy; large files go through gofile.io → Boring → YouTube)
python3 src/lofi_youtube/upload_youtube_long.py --video output/final.mp4 --title "My Title"

# Short-form upload (YouTube Shorts + TikTok + Instagram Reels)
python3 src/lofi_youtube/upload_short.py --video output/short.mp4 [--dry-run]

# Compose 1-hour video from clips in resources/video/ (top level only — pass --video-dir for a subfolder)
python3 src/lofi_youtube/compose_1hr_random.py [--seed 42] [--dry-run]
```

## Audio Pipeline

`resources/music/` contains royalty-free MP3s in a flat directory. Each theme in `themes.json` has a curated `music` list ordered by thematic fit; any filenames not present in `resources/music/` are skipped. Always update `CREDITS.md` when adding new music tracks.

## Upload Architecture

**Primary**: `upload_youtube_oauth.py` uses YouTube Data API v3 with OAuth 2.0. Uploads resume automatically on interruption (resumable upload protocol). First run requires interactive browser auth; token is cached to `resources/config/youtube_oauth_token.json`.

**Legacy**: `upload_youtube_long.py` for very large files or when OAuth is unavailable: uploads to **gofile.io** → `boring_upload_from_url` (rehost to GCS) → `boring_publish_post` (YouTube via Boring MCP). Includes 5-attempt retry with exponential backoff for YouTube 429 errors.

## Key Constraints

- Veo `generate_veo_video.py` must NOT use `--output-gcs-uri` — the service account lacks `storage.objects.create` on the GCS bucket. Use `--out` to save locally via `video.video_bytes`.
- `gcloud`/`gsutil` from `deep_learning/google-cloud-sdk/` use Python 3.7 which breaks on `enum.IntFlag` — avoid that SDK path; use the Python `google-cloud-storage` library instead.
- `mcporter` 0.8.1 does not support `--args -` (stdin); always pass JSON via `--args '<json>'`.
- PATH is explicitly extended to include `/opt/homebrew/bin` in `daily_lofi_pipeline.py` so that ffmpeg is found when running under cron (no interactive PATH).
