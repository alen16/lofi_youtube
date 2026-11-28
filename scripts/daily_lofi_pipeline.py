#!/usr/bin/env python3
"""Daily lofi YouTube pipeline.

Generates a static Imagen 4 scene, builds a 1-hour video (static image + looped
music), and uploads to YouTube. Scene rotates daily (7 scenes, Mon=0..Sun=6).

Usage (from the repo root):
  python3 scripts/daily_lofi_pipeline.py
  python3 scripts/daily_lofi_pipeline.py --dry-run
  python3 scripts/daily_lofi_pipeline.py --skip-generate --source output/scene.png
  python3 scripts/daily_lofi_pipeline.py --date 2026-05-05
  python3 scripts/daily_lofi_pipeline.py --visualizer --pomodoro   # 25/5 study timer

Environment variables required:
  GOOGLE_APPLICATION_CREDENTIALS  path to GCP service account JSON
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
# Code lives in src/lofi_youtube/; this entry point lives in scripts/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src" / "lofi_youtube"))
from paths import (  # noqa: E402
    CONFIG_DIR, IMAGE_DIR, LOGO_PATH, MUSIC_DIR, OUTPUT_DIR, PROMPTS_DIR, ROOT_DIR,
    SRC_DIR, THEMES_FILE,
)
SCRIPT_DIR  = SRC_DIR    # helper scripts invoked via subprocess (generate_imagen.py, …)

# All AI calls (image + SEO text) go through Vertex AI on the LLC project via
# ADC — see scripts/vertex_common.py for project, models and fallbacks.
THEME_IMAGES_DIR  = IMAGE_DIR / "theme_images"
DAY_PROMPTS_DIR   = IMAGE_DIR / "prompts"

TARGET_MINUTES = 60
AUDIO_XFADE    = 1.5
VIDEO_XFADE    = 1.5

# ---------------------------------------------------------------------------
# Theme loading (replaces hard-coded SCENES list)
# ---------------------------------------------------------------------------

def load_themes() -> list[dict]:
    with open(THEMES_FILE, encoding="utf-8") as f:
        return json.load(f)


def pick_theme(target_date: date) -> dict:
    themes = load_themes()
    by_weekday = {t.get("weekday", i): t for i, t in enumerate(themes)}
    return by_weekday[target_date.weekday()]


def pick_prompt(theme: dict, target_date: date) -> str:
    """Rotate through the theme's prompt variants by ISO week number.

    With 4 variants this cycles: week 1 → style 0 (photorealistic),
    week 2 → style 1 (oil painting), week 3 → style 2 (watercolor),
    week 4 → style 3 (Ghibli anime), week 5 → style 0, …
    """
    prompts = theme.get("prompts") or [theme.get("prompt", "")]
    idx = target_date.isocalendar()[1] % len(prompts)
    chosen = prompts[idx]
    log.info("Prompt style %d/%d (ISO week %d): %s…",
             idx + 1, len(prompts), target_date.isocalendar()[1], chosen[:70])
    return chosen

def load_day_prompt(day_of_month: int) -> dict | None:
    """Load image/prompts/dayN.txt and return parsed fields, or None if not found.

    Fields parsed: youtube_title, youtube_description, youtube_seo_keywords, image_prompt
    """
    path = DAY_PROMPTS_DIR / f"day{day_of_month}.txt"
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    fields: dict[str, str] = {}
    current_key: str | None = None
    buf: list[str] = []
    for line in text.splitlines():
        # Lines like "key: value" or "key:" start a new field
        if line and not line.startswith(" ") and ":" in line:
            candidate_key, _, rest = line.partition(":")
            candidate_key = candidate_key.strip()
            known = {"youtube_title", "youtube_description", "youtube_seo_keywords", "image_prompt"}
            if candidate_key in known:
                if current_key:
                    fields[current_key] = "\n".join(buf).strip()
                current_key = candidate_key
                buf = [rest.strip()] if rest.strip() else []
                continue
        if current_key is not None:
            buf.append(line)
    if current_key:
        fields[current_key] = "\n".join(buf).strip()
    return fields if fields else None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def setup_logging(log_path: Path | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_path))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )


log = logging.getLogger(__name__)

# Ensure Homebrew binaries are findable when running from cron (no interactive PATH)
os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")


def run(cmd: list, check=True) -> subprocess.CompletedProcess:
    log.info("$ %s", " ".join(str(c) for c in cmd))
    p = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if p.stdout:
        for line in p.stdout.strip().splitlines():
            log.info("  %s", line)
    if check and p.returncode != 0:
        raise RuntimeError(f"Command failed (exit {p.returncode}): {' '.join(str(c) for c in cmd)}")
    return p


def probe_duration(path) -> float:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {p.stderr.strip()}")
    return float(p.stdout.strip())


def pick_scene(target_date: date) -> dict:
    return SCENES[target_date.weekday()]


# ---------------------------------------------------------------------------
# Gemini SEO: generate title + description
# ---------------------------------------------------------------------------

def load_dotenv(path: Path) -> None:
    """Minimal .env loader — sets env vars not already present in the environment."""
    if not path.exists():
        return
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def generate_seo_content(
    scene_name: str,
    date_label: str,
    fallback_description: str | None = None,
    pomodoro_timestamps: str | None = None,
) -> tuple[str, str]:
    """Call Gemini on Vertex AI to produce an SEO-optimized YouTube title and description.

    Returns (title, description). Falls back to theme description on any error.
    """
    from vertex_common import generate_text

    log.info("=== Generating SEO content via Vertex AI Gemini ===")

    if pomodoro_timestamps:
        return _generate_pomodoro_seo(scene_name, date_label, pomodoro_timestamps,
                                      fallback_description)

    prompt = (
        "You are a YouTube SEO expert for a lofi music channel.\n"
        "Generate a viral YouTube title and SEO-optimized description for a 1-hour lofi video.\n\n"
        f"Scene: {scene_name}\n"
        f"Date: {date_label}\n\n"
        "Requirements:\n"
        "- Title: catchy, algorithm-friendly, ~60 chars max. Use emojis. "
        f'Pattern like "lofi hip hop radio 🌿 {scene_name} [chill beats to study/relax/sleep]". '
        "Do NOT include the date.\n"
        "- Description: ~200 words. Start with the title. Include: use cases (studying, coding, "
        "relaxing), mood words, genre tags, timestamp block (0:00 – Scene, 60:00 – End), and a "
        "hashtag block with 15-20 relevant tags (#lofi #studymusic etc). "
        'End with: "All music is royalty-free. Visuals generated with Google Gemini."\n\n'
        'Respond ONLY with valid JSON: {"title": "...", "description": "..."}'
    )

    try:
        raw = generate_text(prompt, temperature=0.7).strip()
        raw = re.sub(r"^```json\s*", "", raw)
        raw = re.sub(r"\s*```\s*$", "", raw)

        data = json.loads(raw)
        title       = data["title"].strip()
        description = data["description"].strip()
        log.info("SEO title: %s", title)
        return title, description

    except Exception as e:
        log.warning("Gemini SEO generation failed (%s); using theme description.", e)
        return _seo_fallback(scene_name, fallback_description)


def _generate_pomodoro_seo(
    scene_name: str,
    date_label: str,
    timestamps: str,
    fallback_description: str | None = None,
) -> tuple[str, str]:
    from vertex_common import generate_text

    log.info("=== Generating Pomodoro SEO content via Vertex AI Gemini ===")
    prompt = (
        "You are a YouTube SEO expert for a lofi music channel.\n"
        "Generate a YouTube title and SEO-optimized description for a 1-hour lofi "
        "Pomodoro study-timer video: 25 minutes focus, 5 minutes break, repeated twice, "
        "with an on-screen countdown timer and a soft bell at every transition.\n\n"
        f"Scene: {scene_name}\n"
        f"Date: {date_label}\n\n"
        "Requirements:\n"
        "- Title: ~70 chars max, use 1-2 emojis, must contain \"Pomodoro\" and \"25/5\". "
        f'Pattern like "1 Hour Pomodoro 25/5 🍅 {scene_name} lofi [study timer]". '
        "Do NOT include the date.\n"
        "- Description: ~200 words. Start with the title. Explain the Pomodoro technique in "
        "one or two sentences, include use cases (studying, coding, deep work, homework), "
        "mood words, then this exact timestamp block verbatim:\n"
        f"{timestamps}\n"
        "then a hashtag block with 15-20 relevant tags (#pomodoro #studywithme #lofi "
        "#studytimer etc). "
        'End with: "All music is royalty-free. Visuals generated with Google Gemini."\n\n'
        'Respond ONLY with valid JSON: {"title": "...", "description": "..."}'
    )
    try:
        raw = generate_text(prompt, temperature=0.7).strip()
        raw = re.sub(r"^```json\s*", "", raw)
        raw = re.sub(r"\s*```\s*$", "", raw)
        data = json.loads(raw)
        title, description = data["title"].strip(), data["description"].strip()
        log.info("SEO title: %s", title)
        return title, description
    except Exception as e:
        log.warning("Gemini Pomodoro SEO generation failed (%s); using fallback.", e)
        return _pomodoro_seo_fallback(scene_name, timestamps)


def _pomodoro_seo_fallback(scene_name: str, timestamps: str) -> tuple[str, str]:
    title = f"1 Hour Pomodoro 25/5 🍅 {scene_name} lofi [study timer]"
    description = (
        f"{title}\n\n"
        "25 minutes of focus, 5 minutes of rest, twice — a lofi Pomodoro timer for "
        "studying, coding and deep work. A soft bell marks every focus and break.\n\n"
        f"{timestamps}\n\n"
        "#pomodoro #studytimer #studywithme #lofi #lofihiphop #studymusic #focusmusic "
        "#deepwork #pomodorotimer #chillbeats\n\n"
        "All music is royalty-free. Visuals generated with Google Gemini."
    )
    return title, description


def _short_scene_name(day_title: str) -> str:
    """'lofi hip hop 🏔️ big bear lake cabin • first arrival • chill beats…' → 'big bear lake cabin • first arrival'."""
    parts = [p.strip() for p in day_title.split("•")]
    head = re.sub(r"^lofi hip hop\s*", "", parts[0], flags=re.IGNORECASE)
    head = re.sub(r"^[^\w]+", "", head).strip()          # drop leading emoji
    return " • ".join(p for p in [head] + parts[1:2] if p) or day_title


def _seo_fallback(scene_name: str, description: str | None = None) -> tuple[str, str]:
    title = f"lofi hip hop radio 🌿 {scene_name} [chill beats to study/relax/sleep]"
    return title, description or title


# ---------------------------------------------------------------------------
# Step 1b: Generate thumbnail
# ---------------------------------------------------------------------------

def generate_thumbnail(bg_path: Path, out_path: Path, title: str, dry_run: bool) -> Path:
    log.info("=== Step 1b: Generating thumbnail ===")

    if dry_run:
        log.info("[dry-run] Skipping thumbnail generation.")
        return out_path

    if not bg_path.exists():
        log.warning("Background image not found for thumbnail: %s", bg_path)
        return out_path

    thumb_script = SCRIPT_DIR / "generate_thumbnail.py"
    if not thumb_script.exists():
        log.warning("generate_thumbnail.py not found; skipping thumbnail.")
        return out_path

    cmd = [
        sys.executable, str(thumb_script),
        "--bg", str(bg_path),
        "--out", str(out_path),
        "--title", title,
    ]
    if LOGO_PATH.exists():
        cmd += ["--logo", str(LOGO_PATH)]

    run(cmd)
    if out_path.exists():
        log.info("Thumbnail saved: %s (%.0f KB)", out_path, out_path.stat().st_size / 1024)
    return out_path


# ---------------------------------------------------------------------------
# Step 1: Generate Veo clip
# ---------------------------------------------------------------------------

def generate_imagen(prompt_source: "str | Path", out_path: Path, dry_run: bool) -> Path:
    """prompt_source: inline prompt string, or Path to a .txt prompt file."""
    log.info("=== Step 1: Generating Gemini image scene ===")

    if dry_run:
        log.info("[dry-run] Skipping image generation.")
        return out_path

    gen_script = SCRIPT_DIR / "generate_imagen.py"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if isinstance(prompt_source, str):
        log.info("Prompt (inline): %s…", prompt_source[:80])
        prompt_arg = ["--prompt", prompt_source]
    else:
        log.info("Prompt file: %s", prompt_source)
        prompt_arg = ["--prompt-file", str(prompt_source)]

    run([sys.executable, str(gen_script)]
        + prompt_arg
        + ["--out", str(out_path), "--aspect-ratio", "16:9"])

    log.info("Image saved: %s (%.0f KB)", out_path, out_path.stat().st_size / 1024)
    return out_path


# ---------------------------------------------------------------------------
# Step 2: Build 60-min audio mix from random music tracks
# ---------------------------------------------------------------------------

def build_60min_audio(
    out_path: Path,
    dry_run: bool,
    target_minutes: float = TARGET_MINUTES,
    music_files: "list[str] | None" = None,
) -> Path:
    log.info("=== Step 2: Building %g-min audio mix ===", target_minutes)

    if dry_run:
        log.info("[dry-run] Skipping audio build.")
        return out_path

    if music_files:
        # Resolve curated filenames against MUSIC_DIR; skip any that were moved out
        all_mp3s = []
        missing = []
        for fname in music_files:
            p = MUSIC_DIR / fname
            if p.exists():
                all_mp3s.append(str(p))
            else:
                missing.append(fname)
        if missing:
            log.warning("Theme music not found (excluded?): %s", ", ".join(missing))
        log.info("Theme pool: %d tracks from curated list (%d missing)", len(all_mp3s), len(missing))
    else:
        # Fallback: glob every MP3 directly in MUSIC_DIR (excluded/ subfolders excluded)
        all_mp3s = glob.glob(str(MUSIC_DIR / "*.mp3"))
        all_mp3s = sorted(set(all_mp3s))
        log.info("Music dir: %s  (%d tracks found)", MUSIC_DIR, len(all_mp3s))

    if not all_mp3s:
        raise RuntimeError(f"No MP3 files found for this theme in {MUSIC_DIR}")

    random.shuffle(all_mp3s)
    target_secs = target_minutes * 60
    selected, durations, total = [], [], 0.0
    for mp3 in all_mp3s:
        try:
            dur = probe_duration(mp3)
        except Exception as e:
            log.warning("Skipping %s: %s", mp3, e)
            continue
        if dur < 10:
            continue
        selected.append(mp3)
        durations.append(dur)
        total += dur
        # Each crossfade overlaps AUDIO_XFADE seconds of two tracks
        if total - AUDIO_XFADE * (len(selected) - 1) >= target_secs:
            break

    if not selected:
        raise RuntimeError("No usable music tracks found")

    mixed_secs = total - AUDIO_XFADE * (len(selected) - 1)
    if mixed_secs < target_secs:
        log.warning("Theme pool too short: mix is %.1f min (< %g min target)",
                    mixed_secs / 60, target_minutes)
    log.info("Selected %d tracks (%.1f min total)", len(selected), mixed_secs / 60)
    for mp3, dur in zip(selected, durations):
        log.info("  %s  (%.0fs)", Path(mp3).name, dur)

    out_path.parent.mkdir(parents=True, exist_ok=True)

    if len(selected) == 1:
        fade_out_st = max(0.0, durations[0] - 3)
        run(["ffmpeg", "-y", "-i", selected[0],
             "-af", (f"loudnorm=I=-16:TP=-1.5:LRA=11,"
                     f"afade=t=in:st=0:d=3,"
                     f"afade=t=out:st={fade_out_st:.1f}:d=3"),
             "-c:a", "aac", "-b:a", "192k", str(out_path)])
        return out_path

    # Build filter_complex: normalize each track, then chain acrossfade
    inputs = []
    for mp3 in selected:
        inputs += ["-i", mp3]

    filters = []
    for i in range(len(selected)):
        filters.append(f"[{i}:a]loudnorm=I=-16:TP=-1.5:LRA=11[a{i}]")

    prev = "a0"
    for i in range(1, len(selected)):
        out_label = f"cf{i}"
        filters.append(
            f"[{prev}][a{i}]acrossfade=d={AUDIO_XFADE}:c1=tri:c2=tri[{out_label}]"
        )
        prev = out_label

    fade_out_st = max(0.0, mixed_secs - 3)
    filters.append(
        f"[{prev}]afade=t=in:st=0:d=3,"
        f"afade=t=out:st={fade_out_st:.1f}:d=3[aout]"
    )

    run(["ffmpeg", "-y"]
        + inputs
        + ["-filter_complex", ";".join(filters),
           "-map", "[aout]",
           "-c:a", "aac", "-b:a", "192k", str(out_path)])

    log.info("Audio ready: %s (%.1f min)", out_path, probe_duration(str(out_path)) / 60)
    return out_path


# ---------------------------------------------------------------------------
# Step 3: Build 1-hour looped video
# ---------------------------------------------------------------------------

def build_1hr_video(image: Path, audio: Path, out_path: Path, dry_run: bool) -> Path:
    log.info("=== Step 3: Building video (static image + audio) ===")

    if dry_run:
        log.info("[dry-run] Skipping video build.")
        return out_path

    audio_dur = probe_duration(str(audio))
    log.info("Audio: %.1f min | Image: %s", audio_dur / 60, image)

    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Use ffmpeg: loop the still image for exactly the audio duration
    # -loop 1: treat image as infinite loop; -t: stop at audio length
    run(["ffmpeg", "-y",
         "-loop", "1", "-i", str(image),
         "-i", str(audio),
         "-t", str(audio_dur),
         "-vf", "scale=3840:2160:force_original_aspect_ratio=decrease,"
                "pad=3840:2160:(ow-iw)/2:(oh-ih)/2:color=black,"
                "fps=1,format=yuv420p",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18",
         "-tune", "stillimage",
         "-c:a", "copy",
         "-shortest",
         "-movflags", "+faststart",
         str(out_path)])

    final_dur = probe_duration(str(out_path))
    log.info("Final video: %s (%.1f min)", out_path, final_dur / 60)
    return out_path


# ---------------------------------------------------------------------------
# Step 4: Upload to YouTube
# ---------------------------------------------------------------------------

def upload_youtube(
    video: Path,
    title: str,
    description: str,
    dry_run: bool,
    thumbnail: Path | None = None,
) -> str | None:
    """Upload to YouTube and return the public video URL, or None on dry-run/failure."""
    log.info("=== Step 4: Uploading to YouTube ===")
    log.info("Title: %s", title)

    if dry_run:
        log.info("[dry-run] Skipping upload.")
        return None

    upload_script = SCRIPT_DIR / "upload_youtube_oauth.py"
    cmd = [
        sys.executable, str(upload_script),
        "--video", str(video),
        "--title", title,
        "--desc", description,
    ]
    if thumbnail and thumbnail.exists():
        cmd += ["--thumbnail", str(thumbnail)]
        log.info("Thumbnail: %s", thumbnail)

    p = run(cmd)
    log.info("Upload complete!")

    # Parse "URL: https://www.youtube.com/watch?v=..." from upload script stdout
    for line in (p.stdout or "").splitlines():
        if line.startswith("URL: "):
            youtube_url = line[len("URL: "):].strip()
            log.info("YouTube URL: %s", youtube_url)
            return youtube_url
    return None


# ---------------------------------------------------------------------------
# Step 5: Build short portrait clip + post to Instagram Reels & TikTok
# ---------------------------------------------------------------------------

def build_short_video(source: Path, audio: Path, out: Path, dry_run: bool, duration: int = 60) -> None:
    """Build a 60s 9:16 (1080×1920) portrait reel from the landscape scene + audio.

    Scales so height = 1920 (width becomes wider than 1080), then center-crops
    to 1080px wide — keeps the most visually interesting centre of the frame.
    """
    log.info("=== Step 5a: Building short portrait clip ===")
    if dry_run:
        log.info("[dry-run] Skipping short video build.")
        return
    if out.exists():
        log.info("Short clip already exists: %s", out)
        return
    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(source),
        "-i", str(audio),
        "-vf", "scale=-2:1920,crop=1080:1920,format=yuv420p",
        "-t", str(duration),
        "-c:v", "libx264", "-preset", "fast", "-crf", "28",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", "-movflags", "+faststart",
        str(out),
    ]
    run(cmd)
    log.info("Short clip: %s (%.1f MB)", out, out.stat().st_size / 1_048_576)


# ---------------------------------------------------------------------------
# Step 5b: Post short clip to Instagram & TikTok via Boring MCP
# ---------------------------------------------------------------------------

_MCPORTER_CONFIG = "/Users/allenwu/.openclaw/workspace/config/mcporter.json"
_BORING_SERVER   = "boring"


def _mcporter_call(tool: str, args_dict: dict, *, timeout_ms: int = 120000) -> dict:
    cmd = [
        "mcporter", "--config", _MCPORTER_CONFIG,
        "call", tool,
        "--args", json.dumps(args_dict),
        "--output", "json",
        "--timeout", str(timeout_ms),
    ]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"mcporter {tool} failed: {p.stderr.strip() or p.stdout.strip()}")
    return json.loads(p.stdout)


def _ensure_boring_server() -> None:
    boring_url = os.environ.get("BORING_API_MCP_SERVER_URL", "")
    if not boring_url:
        raise RuntimeError("BORING_API_MCP_SERVER_URL not set in .env")
    p = subprocess.run(
        ["mcporter", "--config", _MCPORTER_CONFIG, "config", "get", _BORING_SERVER, "--json"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if p.returncode != 0 or not p.stdout.strip():
        subprocess.run(
            ["mcporter", "--config", _MCPORTER_CONFIG, "config", "add", _BORING_SERVER, boring_url],
            check=True,
        )


def _extract_boring_url(res: dict) -> str | None:
    for obj in [res, res.get("data") or {}, res.get("result") or {}]:
        for k in ("url", "public_url", "file_url", "media_url"):
            v = obj.get(k)
            if isinstance(v, str) and v.startswith("http"):
                return v
    return None


def _upload_image_to_boring(img_path: Path) -> str:
    """Base64-encode a local image and upload via boring_upload_file; return public URL."""
    import base64
    log.info("Uploading image via boring_upload_file ...")
    b64 = base64.b64encode(img_path.read_bytes()).decode()
    res = _mcporter_call(
        "boring.boring_upload_file",
        {"base64_content": b64, "filename": img_path.name},
        timeout_ms=60000,
    )
    if not res.get("success"):
        raise RuntimeError(f"boring_upload_file failed: {res}")
    url = _extract_boring_url(res)
    if not url:
        raise RuntimeError(f"No URL in boring_upload_file response: {res}")
    return url


def _upload_video_to_boring(video_path: Path) -> str:
    """Upload video to litterbox.catbox.moe (direct URL) → boring_upload_from_url → Boring URL."""
    try:
        import requests as req_lib
    except ImportError:
        raise RuntimeError("requests library required for video upload")

    mb = video_path.stat().st_size / 1_048_576
    log.info("Uploading short video to litterbox.catbox.moe (%.1f MB) ...", mb)
    with open(video_path, "rb") as f:
        up_r = req_lib.post(
            "https://litterbox.catbox.moe/resources/internals/api.php",
            data={"reqtype": "fileupload", "time": "1h"},
            files={"fileToUpload": (video_path.name, f, "video/mp4")},
            timeout=300,
        )
    up_r.raise_for_status()
    temp_url = up_r.text.strip()
    if not temp_url.startswith("http"):
        raise RuntimeError(f"catbox upload failed: {temp_url}")
    log.info("catbox temp URL: %s", temp_url)

    res = _mcporter_call(
        "boring.boring_upload_from_url",
        {"url": temp_url, "filename": video_path.name},
        timeout_ms=300000,
    )
    if not res.get("success"):
        raise RuntimeError(f"boring_upload_from_url failed: {res}")
    url = _extract_boring_url(res)
    if not url:
        raise RuntimeError(f"No URL in boring_upload_from_url response: {res}")
    return url


def post_social_media(
    youtube_url: str,
    title: str,
    description: str,
    short_video: Path | None,
) -> None:
    """Upload the 60s portrait clip to Boring and post to Instagram Reels + TikTok."""
    log.info("=== Step 5b: Posting short clip to Instagram & TikTok ===")

    load_dotenv(ROOT_DIR / ".env")
    boring_url = os.environ.get("BORING_API_MCP_SERVER_URL", "")
    if not boring_url:
        log.warning("BORING_API_MCP_SERVER_URL not set — skipping social post")
        return

    if not short_video or not short_video.exists():
        log.warning("Short video not found (%s) — skipping social post", short_video)
        return

    try:
        _ensure_boring_server()

        accounts_res = _mcporter_call("boring.boring_list_accounts", {})
        social_accounts = [
            a for a in (accounts_res.get("accounts") or [])
            if a.get("platform") in ("instagram", "tiktok") and a.get("is_valid")
        ]
        if not social_accounts:
            log.warning("No valid Instagram or TikTok accounts in Boring — skipping")
            return

        # Upload short video via gofile.io → Boring (video too large for base64 arg)
        media_url = _upload_video_to_boring(short_video)
        log.info("Boring video URL: %s", media_url)

        # Caption: title + full YouTube link + hashtags
        hashtag_block = ""
        m = re.search(r'((?:#\w+\s*){3,})', description)
        if m:
            hashtag_block = "\n\n" + m.group(1).strip()
        caption = f"{title}\n\nFull 1-hour version on YouTube:\n{youtube_url}{hashtag_block}"

        for acct in social_accounts:
            platform = acct["platform"]
            acct_id  = acct["account_id"]
            log.info("Posting to %s ...", platform)
            try:
                res = _mcporter_call(
                    "boring.boring_publish_post",
                    {
                        "account_id": acct_id,
                        "platform": platform,
                        "text": caption,
                        "media_urls": [media_url],
                    },
                )
                if res.get("success"):
                    log.info("Posted to %s OK", platform)
                else:
                    log.warning("Post to %s returned non-success: %s", platform, res)
            except Exception as e:
                log.error("Failed to post to %s: %s", platform, e)

    except Exception as e:
        log.error("Social media step failed: %s", e)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Daily lofi YouTube pipeline.")
    ap.add_argument("--date", default=None,
                    help="Override date for scene selection (YYYY-MM-DD)")
    ap.add_argument("--skip-generate", action="store_true",
                    help="Skip Veo generation; use --source instead")
    ap.add_argument("--source", default=None,
                    help="Pre-existing source video to use (with --skip-generate)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show plan without executing")
    ap.add_argument("--skip-upload", action="store_true",
                    help="Run all steps except YouTube upload (for Claude scheduler workflow)")
    ap.add_argument("--seed", type=int, default=None,
                    help="Random seed for music selection")
    ap.add_argument("--minutes", type=float, default=None,
                    help="Override video duration in minutes (e.g. --minutes 10)")
    ap.add_argument("--test", action="store_true",
                    help="Test mode: 2-min video using an existing clip, skip upload")
    ap.add_argument("--visualizer", action="store_true",
                    help="Use animated multi-dot waveform visualizer instead of static image")
    ap.add_argument("--pomodoro", action="store_true",
                    help="25/5 Pomodoro study timer: on-screen countdown + transition chimes "
                         "(implies --visualizer)")
    args = ap.parse_args()
    if args.pomodoro:
        args.visualizer = True

    # Date & theme
    if args.date:
        target_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        target_date = date.today()

    theme = pick_theme(target_date)
    # Keep 'scene' alias so downstream log lines still make sense
    scene = theme
    date_str = target_date.strftime("%Y-%m-%d")
    date_label = target_date.strftime("%B %-d, %Y")

    # Output directory: output/YYYY-MM-DD/
    day_dir = OUTPUT_DIR / date_str
    day_dir.mkdir(parents=True, exist_ok=True)

    # Logging
    log_path = day_dir / "pipeline.log"
    setup_logging(log_path)

    if args.seed is not None:
        random.seed(args.seed)

    if args.test:
        log.info("[TEST MODE] 2-min video, existing clip, no upload")

    log.info("=" * 60)
    log.info("Daily Lofi Pipeline  —  %s", target_date.isoformat())
    log.info("Scene: %s (%s)", scene["name"], scene["day"])
    log.info("=" * 60)

    # File paths
    source_path   = Path(args.source) if args.source else day_dir / "source.png"
    audio_path    = day_dir / "audio.m4a"
    final_path    = day_dir / "1hr.mp4"
    thumb_path    = day_dir / "thumbnail.jpg"
    short_path    = day_dir / "short.mp4"
    pomo_audio_path = day_dir / "audio_pomodoro.m4a"
    # Pick this week's prompt style variant; fall back to legacy prompt file
    prompt_source: str | Path = pick_prompt(theme, target_date) or (
        PROMPTS_DIR / theme["prompt_file"] if "prompt_file" in theme else ""
    )

    log.info("Output files:")
    log.info("  Source  : %s", source_path)
    log.info("  Audio   : %s", audio_path)
    log.info("  Final   : %s", final_path)
    log.info("  Thumb   : %s", thumb_path)
    log.info("  Log     : %s", log_path)

    start = time.time()

    # Test mode: generate real Imagen scene, shorten to 2 min, skip upload
    target_minutes = TARGET_MINUTES
    skip_generate = args.skip_generate
    skip_upload = args.dry_run
    if args.test:
        target_minutes = 2
        skip_upload = True
    if args.minutes is not None:
        target_minutes = args.minutes
    if args.skip_upload:
        skip_upload = True

    pomodoro_segments = None
    pomodoro_timestamps = None
    if args.pomodoro:
        from pomodoro import build_schedule, timestamp_block
        pomodoro_segments = build_schedule(target_minutes)
        pomodoro_timestamps = timestamp_block(pomodoro_segments)
        log.info("Pomodoro schedule:\n%s", pomodoro_timestamps)

    # Step 1: Generate scene image — day-of-month prompt takes priority
    day_prompt = load_day_prompt(target_date.day)

    if day_prompt:
        log.info("=== Step 1: Day prompt found for day %d ===", target_date.day)
        image_prompt  = day_prompt.get("image_prompt", "")
        title         = day_prompt.get("youtube_title", theme.get("title", "Lofi Beats"))
        description   = day_prompt.get("youtube_description", theme.get("description", title))
        scene_display_name = title  # use title as display name for thumbnail

        if skip_generate:
            if not source_path.exists():
                log.error("--skip-generate set but source not found: %s", source_path)
                return 1
            log.info("Reusing existing image (--skip-generate): %s", source_path)
        else:
            # Always generate fresh — delete any cached source so we don't reuse yesterday's
            if source_path.exists():
                source_path.unlink()
                log.info("Removed cached source.png to force fresh generation")
            generate_imagen(image_prompt, source_path, args.dry_run)

        log.info("Title (day prompt): %s", title)
    else:
        log.info("=== Step 1: No day prompt for day %d — using theme image rotation ===", target_date.day)
        prompts = theme.get("prompts") or [theme.get("prompt", "")]
        style_idx = target_date.isocalendar()[1] % len(prompts)
        pregenerated = OUTPUT_DIR / "theme_images" / f"{theme['id']}_style{style_idx}.png"

        weekday_num = target_date.weekday() + 1
        user_theme_matches = sorted(
            p for p in THEME_IMAGES_DIR.glob(f"theme_{weekday_num:02d}_*.png")
            if not p.name.endswith(".bak.png")
        )
        if user_theme_matches:
            rotation_idx = target_date.isocalendar()[1] % len(user_theme_matches)
            user_theme_image = user_theme_matches[rotation_idx]
        else:
            user_theme_image = None

        if user_theme_image:
            raw = "_".join(user_theme_image.stem.split("_")[2:])
            scene_display_name = raw.replace("_", " ").title()
        else:
            scene_display_name = theme["name"]

        if skip_generate:
            if not source_path.exists():
                log.error("--skip-generate set but source not found: %s", source_path)
                return 1
            log.info("Reusing existing image: %s", source_path)
        elif source_path.exists():
            log.info("Reusing existing source image: %s", source_path)
        elif user_theme_image:
            shutil.copy2(str(user_theme_image), str(source_path))
            log.info("Using theme image: %s", user_theme_image)
        elif pregenerated.exists():
            shutil.copy2(str(pregenerated), str(source_path))
            log.info("Using pre-generated image (style %d): %s", style_idx, pregenerated)
        else:
            generate_imagen(prompt_source, source_path, args.dry_run)

        if args.dry_run:
            title = theme.get("title", scene_display_name)
            description = theme.get("description", title)
            log.info("[dry-run] Using theme title: %s", title)
        else:
            title, description = generate_seo_content(
                scene_display_name, date_label,
                fallback_description=theme.get("description"),
                pomodoro_timestamps=pomodoro_timestamps,
            )

        log.info("Title: %s", title)

    if args.pomodoro and day_prompt:
        # Day prompts carry a full lofi-radio title; rebuild it as a timer title
        scene_display_name = _short_scene_name(title)
        if args.dry_run:
            title, description = _pomodoro_seo_fallback(scene_display_name, pomodoro_timestamps)
        else:
            title, description = generate_seo_content(
                scene_display_name, date_label, pomodoro_timestamps=pomodoro_timestamps)
        log.info("Title (pomodoro): %s", title)
    elif args.pomodoro and args.dry_run:
        title, description = _pomodoro_seo_fallback(scene_display_name, pomodoro_timestamps)

    # Step 1b: Generate thumbnail
    thumb_title = f"POMODORO 25/5 · {scene_display_name}" if args.pomodoro else scene_display_name
    generate_thumbnail(source_path, thumb_path, thumb_title, args.dry_run)

    # Step 2: Build audio mix from all tracks in music/
    build_60min_audio(
        audio_path, args.dry_run,
        target_minutes=target_minutes,
    )

    # Step 2b: Pomodoro — trim to the exact schedule length and add transition chimes
    video_audio_path = audio_path
    if pomodoro_segments:
        log.info("=== Step 2b: Adding Pomodoro transition chimes ===")
        if not args.dry_run:
            from pomodoro import add_chimes
            add_chimes(audio_path, pomo_audio_path, pomodoro_segments, run=run)
            log.info("Pomodoro audio: %s (%.2f min)", pomo_audio_path,
                     probe_duration(str(pomo_audio_path)) / 60)
        video_audio_path = pomo_audio_path

    # Step 3: Build video
    if args.visualizer:
        log.info("=== Step 3: Building visualizer video ===")
        if not args.dry_run:
            PYTHON = sys.executable
            viz_script = SRC_DIR / "build_visualizer_video.py"
            viz_cmd = [PYTHON, str(viz_script),
                       "--image", str(source_path),
                       "--audio", str(video_audio_path),
                       "--out",   str(final_path)]
            if pomodoro_segments:
                from pomodoro import schedule_to_spec
                viz_cmd += ["--pomodoro", schedule_to_spec(pomodoro_segments)]
            elif args.test:
                viz_cmd += ["--duration", "120"]
            run(viz_cmd)
        else:
            log.info("[dry-run] Skipping visualizer build.")
    else:
        build_1hr_video(source_path, audio_path, final_path, args.dry_run)

    # Step 4: Upload (skipped in test/dry-run mode)
    youtube_url = upload_youtube(final_path, title, description, skip_upload, thumbnail=thumb_path)

    # Step 5: Build short portrait clip + post to Instagram Reels & TikTok
    if not skip_upload and not args.dry_run and not args.test:
        build_short_video(source_path, audio_path, short_path, args.dry_run)
        if youtube_url:
            post_social_media(youtube_url, title, description, short_path)

    elapsed = time.time() - start
    log.info("=" * 60)
    log.info("Pipeline complete in %.1f min", elapsed / 60)
    log.info("=" * 60)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        log.info("Interrupted.")
        raise SystemExit(1)
    except Exception as e:
        log.exception("FATAL: %s", e)
        raise SystemExit(1)
