#!/usr/bin/env python3
"""Daily song-driven motion lofi pipeline.

One song per day. The song title is the seed keyword for everything:

  1. Pick a song from resources/music/ that hasn't been used yet (resources/config/song_history.json)
  2. Gemini: song title -> scene name + image prompt + Veo motion prompt
  3. Gemini image: 16:9 4K seed image
  4. Veo 3.1 image-to-video: one 8 s clip (1080p, no Veo audio)
  5. Ping-pong unit: forward 8 s + reversed 8 s (seamless, no duplicate frames)
  6. Long video: unit looped for the full song length, upscaled to 4K (3840x2160)
  7. Short: one 16 s unit, center-cropped to 9:16 1080x1920, first 16 s of the song
  8. Gemini SEO: title/description for the long video and the Short
  9. Thumbnail + upload both via YouTube OAuth (public); Short links to the long video

Every step writes into output/YYYY-MM-DD/motion/ and is skipped on rerun if its
output already exists; state.json records the chosen song, prompts and upload URLs.

Usage (from the repo root):
  python3 scripts/daily_song_motion_pipeline.py                 # full run + upload
  python3 scripts/daily_song_motion_pipeline.py --skip-upload   # build only
  python3 scripts/daily_song_motion_pipeline.py --dry-run       # pick song + show plan
  python3 scripts/daily_song_motion_pipeline.py --song "Afternoon Coffee.mp3"
  python3 scripts/daily_song_motion_pipeline.py --date 2026-11-28
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # scripts/ (daily_lofi_pipeline)

# Reuse helpers from the 1-hour pipeline (also puts src/lofi_youtube on sys.path
# and sets PATH for cron/ffmpeg).
from daily_lofi_pipeline import (  # noqa: E402
    CONFIG_DIR, MUSIC_DIR, OUTPUT_DIR, SCRIPT_DIR,
    generate_thumbnail, log, probe_duration, run, setup_logging, upload_youtube,
)

HISTORY_FILE = CONFIG_DIR / "song_history.json"

VEO_MODEL = "veo-3.1-generate-001"
VEO_RESOLUTION = "1080p"   # Veo 3.1 max; upscaled to 4K by ffmpeg
CLIP_SECONDS = 8
SHORT_SECONDS = 2 * CLIP_SECONDS  # one forward + reverse unit
FPS = 24
FFMPEG_QUIET = ("-y", "-hide_banner", "-loglevel", "warning")

MOTION_STYLE = (
    "Locked-off static camera: no camera movement, no pan, no zoom, no dolly. "
    "Only the natural ambient elements move, slowly and gently; all buildings, "
    "furniture and terrain stay perfectly still. Calm, serene, cinematic, ambient lofi mood."
)
NEGATIVE_PROMPT = (
    "camera shake, camera movement, zoom, pan, people walking, text, watermark, logo, "
    "morphing architecture, warping objects, fast motion, flicker, scene cut"
)


# ---------------------------------------------------------------------------
# State / history
# ---------------------------------------------------------------------------

def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))


def pick_song(rng: random.Random) -> Path:
    """Random song not yet used; when every song has been used, start a new cycle."""
    songs = sorted(MUSIC_DIR.glob("*.mp3"))
    if not songs:
        raise SystemExit(f"No MP3s in {MUSIC_DIR}")
    used = set(load_json(HISTORY_FILE, {}).get("used", []))
    fresh = [s for s in songs if s.name not in used]
    if not fresh:
        log.info("All %d songs used once — starting a new cycle.", len(songs))
        fresh = songs
    return rng.choice(fresh)


def record_song(song: Path) -> None:
    hist = load_json(HISTORY_FILE, {"used": []})
    songs = {s.name for s in MUSIC_DIR.glob("*.mp3")}
    if songs and songs.issubset(set(hist["used"])):
        hist["used"] = []  # new cycle
    if song.name not in hist["used"]:
        hist["used"].append(song.name)
    save_json(HISTORY_FILE, hist)


def song_title(song: Path) -> str:
    return song.stem.strip()


def _parse_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```\s*$", "", raw)
    return json.loads(raw)


# ---------------------------------------------------------------------------
# Step 2: scene + prompts from the song title
# ---------------------------------------------------------------------------

def generate_scene(title: str) -> dict:
    from vertex_common import generate_text

    log.info("=== Step 2: Scene prompts from song title '%s' ===", title)
    prompt = (
        "You design visuals for a lofi music YouTube channel. Each video is a single "
        "cozy, beautiful scene with subtle looping ambient motion.\n\n"
        f'Song title (the seed keyword): "{title}"\n\n'
        "Invent one scene that evokes this title. Requirements:\n"
        "- No people facing the camera, no text, no signs, no logos.\n"
        "- The composition must keep the main subject near the horizontal CENTER of a "
        "16:9 frame (it will also be center-cropped to 9:16 for YouTube Shorts).\n"
        "- The scene must contain clear natural elements that can move gently: e.g. "
        "drifting clouds, rolling fog, rain, falling snow or leaves, steam, water ripples, "
        "swaying plants, flickering warm lights.\n\n"
        "Return ONLY JSON with keys:\n"
        '  "scene_name": short evocative name, 2-5 words,\n'
        '  "image_prompt": detailed text-to-image prompt (~80 words), photorealistic or '
        "painterly lofi aesthetic, warm cozy lighting, 16:9, highly detailed,\n"
        '  "motion_prompt": ~50 words describing ONLY what moves and how (slow, gentle, '
        "continuous), for an image-to-video model; say the camera is static."
    )
    try:
        data = _parse_json(generate_text(prompt, temperature=0.9))
        for k in ("scene_name", "image_prompt", "motion_prompt"):
            if not str(data.get(k, "")).strip():
                raise ValueError(f"missing {k}")
        log.info("Scene: %s", data["scene_name"])
        return {k: str(data[k]).strip() for k in ("scene_name", "image_prompt", "motion_prompt")}
    except Exception as e:  # noqa: BLE001
        log.warning("Scene generation failed (%s); using generic prompt.", e)
        return {
            "scene_name": title,
            "image_prompt": (
                f'A cozy lofi scene inspired by "{title}": a small warm-lit cabin by the sea at '
                "golden hour, soft clouds and drifting fog, photorealistic, cinematic, 16:9, "
                "main subject centered, highly detailed, no people, no text."
            ),
            "motion_prompt": (
                "Clouds drift slowly across the sky and soft fog rolls gently over the water; "
                "warm window lights flicker softly. Static camera."
            ),
        }


# ---------------------------------------------------------------------------
# Step 3: seed image
# ---------------------------------------------------------------------------

def generate_seed_image(image_prompt: str, out: Path) -> Path:
    log.info("=== Step 3: Seed image (4K) ===")
    run([sys.executable, str(SCRIPT_DIR / "generate_imagen.py"),
         "--prompt", image_prompt, "--out", str(out), "--aspect-ratio", "16:9"])
    return out


# ---------------------------------------------------------------------------
# Step 4: Veo clip
# ---------------------------------------------------------------------------

def generate_veo_clip(image: Path, motion_prompt: str, out: Path, attempts: int = 3) -> Path:
    from google.genai import types
    from PIL import Image
    import io
    from vertex_common import VEO_LOCATION, get_client

    log.info("=== Step 4: Veo 3.1 clip (%ds, %s) ===", CLIP_SECONDS, VEO_RESOLUTION)
    # Veo only needs 1080p input; a 4K PNG is needlessly large for the request.
    buf = io.BytesIO()
    Image.open(image).convert("RGB").resize((1920, 1080), Image.LANCZOS).save(buf, "JPEG", quality=95)

    prompt = f"{motion_prompt} {MOTION_STYLE}"
    log.info("Motion prompt: %s", prompt)
    client = get_client(VEO_LOCATION)
    last_err = None
    for attempt in range(1, attempts + 1):
        try:
            op = client.models.generate_videos(
                model=VEO_MODEL,
                prompt=prompt,
                image=types.Image(image_bytes=buf.getvalue(), mime_type="image/jpeg"),
                config=types.GenerateVideosConfig(
                    aspect_ratio="16:9",
                    duration_seconds=CLIP_SECONDS,
                    resolution=VEO_RESOLUTION,
                    generate_audio=False,
                    negative_prompt=NEGATIVE_PROMPT,
                    seed=random.randint(0, 2**31 - 1),
                ),
            )
            while not op.done:
                time.sleep(10)
                op = client.operations.get(op)
            if op.error:
                raise RuntimeError(f"Veo error: {op.error}")
            res = op.result
            if not res or not res.generated_videos:
                why = getattr(res, "rai_media_filtered_reasons", None) if res else None
                raise RuntimeError(f"Veo returned no video (filtered: {why})")
            out.write_bytes(res.generated_videos[0].video.video_bytes)
            log.info("Veo clip saved: %s (%.1f MB)", out, out.stat().st_size / 1_048_576)
            return out
        except Exception as e:  # noqa: BLE001
            last_err = e
            log.warning("Veo attempt %d/%d failed: %s", attempt, attempts, str(e)[:300])
            if attempt < attempts:
                time.sleep(30 * attempt)
    raise RuntimeError(f"Veo generation failed after {attempts} attempts: {last_err}")


# ---------------------------------------------------------------------------
# Step 5-7: ffmpeg builds
# ---------------------------------------------------------------------------

def count_frames(path: Path) -> int:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True)
    return int(p.stdout.strip())


def build_pingpong_unit(clip: Path, out: Path) -> Path:
    """forward (frames 0..N-1) + reverse (frames N-2..1): loops seamlessly, no stutter."""
    log.info("=== Step 5: Ping-pong unit (forward + reverse) ===")
    n = count_frames(clip)
    fc = (
        f"[0:v]fps={FPS},setpts=PTS-STARTPTS,split[f][r];"
        f"[r]reverse,trim=start_frame=1:end_frame={n - 1},setpts=PTS-STARTPTS[rv];"
        "[f][rv]concat=n=2:v=1:a=0,format=yuv420p[v]"
    )
    run(["ffmpeg", *FFMPEG_QUIET, "-i", str(clip), "-filter_complex", fc, "-map", "[v]", "-an",
         "-c:v", "libx264", "-preset", "slow", "-crf", "12", "-g", str(FPS), str(out)])
    return out


def build_long_video(unit: Path, song: Path, out: Path) -> Path:
    log.info("=== Step 6: Long video (4K, full song) ===")
    dur = probe_duration(song)
    fade = 2.0
    vf = (f"scale=3840:2160:flags=lanczos,fade=t=in:st=0:d=1,"
          f"fade=t=out:st={dur - fade:.3f}:d={fade},format=yuv420p")
    af = f"afade=t=in:st=0:d=1,afade=t=out:st={dur - fade:.3f}:d={fade}"
    run(["ffmpeg", *FFMPEG_QUIET, "-stream_loop", "-1", "-i", str(unit), "-i", str(song),
         "-map", "0:v", "-map", "1:a", "-t", f"{dur:.3f}",
         "-vf", vf, "-af", af,
         "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", str(FPS), "-g", str(FPS * 2),
         "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart", str(out)])
    log.info("Long video: %s (%.0f MB, %.0fs)", out, out.stat().st_size / 1_048_576, dur)
    return out


def build_short(unit: Path, song: Path, out: Path) -> Path:
    log.info("=== Step 7: Short (9:16, %ds) ===", SHORT_SECONDS)
    d = SHORT_SECONDS
    vf = "crop=ih*9/16:ih,scale=1080:1920:flags=lanczos,format=yuv420p"
    af = f"afade=t=in:st=0:d=0.5,afade=t=out:st={d - 1.5}:d=1.5"
    run(["ffmpeg", *FFMPEG_QUIET, "-i", str(unit), "-i", str(song),
         "-map", "0:v", "-map", "1:a", "-t", str(d), "-vf", vf, "-af", af,
         "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-r", str(FPS),
         "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(out)])
    return out


# ---------------------------------------------------------------------------
# Step 8: SEO
# ---------------------------------------------------------------------------

def generate_seo(title: str, scene_name: str, duration_s: float) -> dict:
    from vertex_common import generate_text

    log.info("=== Step 8: SEO content ===")
    mins, secs = divmod(int(round(duration_s)), 60)
    prompt = (
        "You are a YouTube SEO expert for a lofi music channel.\n"
        f'Song title (seed keyword): "{title}"\nVisual scene: {scene_name}\n'
        f"Video length: {mins}:{secs:02d} — one lofi song over a softly animated scene.\n\n"
        "Write metadata for TWO uploads:\n"
        "1) Long video: title ~60-80 chars, built around the song title, with 1-2 emojis and "
        'a lofi hook, e.g. "Afternoon Coffee ☕ lofi beats to study / relax / chill". '
        "Description ~150 words: start with the title line, include the song name, the mood, "
        "use cases (study, work, relax, sleep), and a block of 12-15 hashtags. "
        f'Include the line "🎵 Track: {title}". '
        'End with: "All music is royalty-free. Visuals generated with Google Gemini & Veo."\n'
        "2) YouTube Short: title under 60 chars ending with #Shorts; description 2 short "
        "lines plus 5-8 hashtags including #Shorts #lofi.\n\n"
        "Never include dates. Respond ONLY with JSON: "
        '{"title": "...", "description": "...", "short_title": "...", "short_description": "..."}'
    )
    try:
        data = _parse_json(generate_text(prompt, temperature=0.7))
        seo = {k: str(data[k]).strip() for k in ("title", "description", "short_title", "short_description")}
        if "#shorts" not in seo["short_title"].lower():
            seo["short_title"] = seo["short_title"][:90] + " #Shorts"
    except Exception as e:  # noqa: BLE001
        log.warning("SEO generation failed (%s); using fallback.", e)
        t = f"{title} 🌙 lofi beats to study / relax / chill"
        seo = {
            "title": t,
            "description": (f"{t}\n\n🎵 Track: {title}\n🖼 Scene: {scene_name}\n\n"
                            "#lofi #lofihiphop #studymusic #chillbeats #relaxingmusic\n\n"
                            "All music is royalty-free. Visuals generated with Google Gemini & Veo."),
            "short_title": f"{title} 🌙 lofi #Shorts",
            "short_description": f"{title} — {scene_name}\n#Shorts #lofi #chill #studymusic",
        }
    # YouTube limits: title 100 chars, no angle brackets anywhere.
    for k in seo:
        seo[k] = seo[k].replace("<", "").replace(">", "")
    seo["title"] = seo["title"][:100]
    seo["short_title"] = seo["short_title"][:100]
    log.info("Title: %s", seo["title"])
    log.info("Short title: %s", seo["short_title"])
    return seo


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD (output folder; default today)")
    ap.add_argument("--song", default=None, help="MP3 filename in music/ (default: random unused)")
    ap.add_argument("--seed", type=int, default=None, help="Seed for song selection")
    ap.add_argument("--skip-upload", action="store_true", help="Build everything, don't upload")
    ap.add_argument("--dry-run", action="store_true", help="Pick song and show plan only")
    args = ap.parse_args()

    day = date.fromisoformat(args.date) if args.date else date.today()
    out_dir = OUTPUT_DIR / day.isoformat() / "motion"
    setup_logging(out_dir / "pipeline.log" if not args.dry_run else None)
    state_path = out_dir / "state.json"
    state = load_json(state_path, {})

    # Step 1: song
    log.info("=== Step 1: Pick song ===")
    if args.song:
        song = MUSIC_DIR / args.song
        if not song.exists():
            raise SystemExit(f"Song not found: {song}")
    elif state.get("song"):
        song = MUSIC_DIR / state["song"]
        log.info("Reusing song from state.json")
    else:
        song = pick_song(random.Random(args.seed))
    title = song_title(song)
    duration = probe_duration(song)
    log.info("Song: %s (%d:%02d)", song.name, *divmod(int(duration), 60))

    if args.dry_run:
        log.info("[dry-run] Would build %s into %s: Veo %ds clip -> ping-pong -> 4K long "
                 "(%.0fs) + %ds Short, then upload both publicly.",
                 title, out_dir, CLIP_SECONDS, duration, SHORT_SECONDS)
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    if state.get("song") != song.name:
        state = {"song": song.name}  # different song -> start fresh state
    save_json(state_path, state)

    if "scene" not in state:
        state["scene"] = generate_scene(title)
        save_json(state_path, state)
    scene = state["scene"]

    image = out_dir / "source.png"
    if not image.exists():
        generate_seed_image(scene["image_prompt"], image)

    clip = out_dir / "veo_clip.mp4"
    if not clip.exists():
        generate_veo_clip(image, scene["motion_prompt"], clip)

    unit = out_dir / "pingpong_unit.mp4"
    if not unit.exists():
        build_pingpong_unit(clip, unit)

    long_video = out_dir / "long.mp4"
    if not long_video.exists():
        build_long_video(unit, song, long_video)

    short_video = out_dir / "short.mp4"
    if not short_video.exists():
        build_short(unit, song, short_video)

    if "seo" not in state:
        state["seo"] = generate_seo(title, scene["scene_name"], duration)
        save_json(state_path, state)
    seo = state["seo"]

    thumb = out_dir / "thumbnail.jpg"
    if not thumb.exists():
        generate_thumbnail(image, thumb, title.upper(), dry_run=False)

    record_song(song)

    if args.skip_upload:
        log.info("--skip-upload: done. Outputs in %s", out_dir)
        return 0

    if not state.get("long_url"):
        state["long_url"] = upload_youtube(long_video, seo["title"], seo["description"],
                                           dry_run=False, thumbnail=thumb)
        save_json(state_path, state)
    if not state.get("short_url"):
        desc = seo["short_description"]
        if state.get("long_url"):
            desc = f"▶ Full song: {state['long_url']}\n\n{desc}"
        state["short_url"] = upload_youtube(short_video, seo["short_title"], desc, dry_run=False)
        save_json(state_path, state)

    log.info("Long : %s", state.get("long_url"))
    log.info("Short: %s", state.get("short_url"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
