#!/usr/bin/env python3
"""Generate a 1-hour lofi video by rotating through all images in a folder.

Each image gets equal screen time with smooth crossfade transitions. Audio is
assembled from randomly shuffled MP3s in music/ using the same loudnorm pipeline
as daily_lofi_pipeline.py.

Usage (from the repo root):
  python3 src/lofi_youtube/build_slideshow_video.py \\
      --images resources/image/Big_bear_lake \\
      --out output/big_bear_lake_1hr.mp4

  # 2-minute quick test
  python3 src/lofi_youtube/build_slideshow_video.py \\
      --images resources/image/Big_bear_lake \\
      --out output/test_slideshow.mp4 \\
      --duration 120

  # Reproducible music selection
  python3 src/lofi_youtube/build_slideshow_video.py \\
      --images resources/image/Big_bear_lake \\
      --out output/big_bear_lake_1hr.mp4 \\
      --seed 42

  # Custom crossfade and upload to YouTube after
  python3 src/lofi_youtube/build_slideshow_video.py \\
      --images resources/image/Big_bear_lake \\
      --out output/big_bear_lake_1hr.mp4 \\
      --xfade 3 \\
      --upload --title "Big Bear Lake Lofi 🏔️"

  python3 src/lofi_youtube/build_slideshow_video.py --dry-run --images resources/image/Big_bear_lake
"""

from __future__ import annotations

import argparse
import glob
import logging
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
from paths import ROOT_DIR, MUSIC_DIR, OUTPUT_DIR


TARGET_SECS  = 3600   # 1 hour default
XFADE_DUR    = 3.0    # seconds of crossfade between images
AUDIO_XFADE  = 1.5    # seconds of audio crossfade between tracks
FPS          = 24     # playback fps — must be ≥24 for smooth xfade transitions
OUT_W, OUT_H = 3840, 2160   # 4K UHD

# Ensure Homebrew ffmpeg is found when running outside an interactive shell
os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Logging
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


# ---------------------------------------------------------------------------
# Shell helpers
# ---------------------------------------------------------------------------

def run(cmd: list, check: bool = True) -> subprocess.CompletedProcess:
    log.info("$ %s", " ".join(str(c) for c in cmd))
    p = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if p.stdout:
        for line in p.stdout.strip().splitlines():
            log.info("  %s", line)
    if check and p.returncode != 0:
        raise RuntimeError(f"Command failed (exit {p.returncode}): {' '.join(str(c) for c in cmd)}")
    return p


def probe_duration(path: str | Path) -> float:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {p.stderr.strip()}")
    return float(p.stdout.strip())


# ---------------------------------------------------------------------------
# Image discovery + HEIC conversion
# ---------------------------------------------------------------------------

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".tiff", ".tif", ".bmp"}


def find_images(folder: Path) -> list[Path]:
    imgs = sorted(
        p for p in folder.iterdir()
        if p.suffix.lower() in IMAGE_EXTS and p.is_file()
    )
    if not imgs:
        raise RuntimeError(f"No images found in {folder}")
    return imgs


def convert_heic(src: Path, dest_dir: Path) -> Path:
    """Convert a HEIC file to PNG using macOS sips. Returns the PNG path."""
    dest = dest_dir / (src.stem + ".png")
    if dest.exists():
        return dest
    p = subprocess.run(
        ["sips", "-s", "format", "png", str(src), "--out", str(dest)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"sips HEIC conversion failed for {src}: {p.stderr.strip()}")
    return dest


def prepare_images(raw: list[Path], tmp_dir: Path) -> list[Path]:
    """Convert HEIC files; return list of ready-to-use image paths."""
    ready = []
    for p in raw:
        if p.suffix.lower() == ".heic":
            log.info("Converting HEIC → PNG: %s", p.name)
            ready.append(convert_heic(p, tmp_dir))
        else:
            ready.append(p)
    return ready


# ---------------------------------------------------------------------------
# Audio mix (same logic as daily_lofi_pipeline.py)
# ---------------------------------------------------------------------------

def build_audio(out_path: Path, target_secs: float, seed: int | None) -> Path:
    log.info("=== Building audio mix (%.0f min) ===", target_secs / 60)

    all_mp3s = sorted(glob.glob(str(MUSIC_DIR / "*.mp3")))
    if not all_mp3s:
        raise RuntimeError(f"No MP3 files found in {MUSIC_DIR}")

    rng = random.Random(seed)
    rng.shuffle(all_mp3s)

    selected, durations, total = [], [], 0.0
    for mp3 in all_mp3s:
        try:
            dur = probe_duration(mp3)
        except Exception as exc:
            log.warning("Skipping %s: %s", mp3, exc)
            continue
        if dur < 10:
            continue
        selected.append(mp3)
        durations.append(dur)
        total += dur
        if total >= target_secs:
            break

    if not selected:
        raise RuntimeError("No usable music tracks found")

    log.info("Selected %d tracks (%.1f min)", len(selected), total / 60)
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

    fade_out_st = max(0.0, total - 3)
    filters.append(
        f"[{prev}]afade=t=in:st=0:d=3,"
        f"afade=t=out:st={fade_out_st:.1f}:d=3[aout]"
    )

    run(["ffmpeg", "-y"]
        + inputs
        + ["-filter_complex", ";".join(filters),
           "-map", "[aout]",
           "-c:a", "aac", "-b:a", "192k", str(out_path)])

    log.info("Audio ready: %s (%.1f min)", out_path, probe_duration(out_path) / 60)
    return out_path


# ---------------------------------------------------------------------------
# Slideshow video (images + xfade)
# ---------------------------------------------------------------------------

def build_slideshow(
    images: list[Path],
    audio: Path,
    out_path: Path,
    target_secs: float,
    xfade: float,
    fps: int = FPS,
    ken_burns: bool = False,
    fill_mode: str = "crop",
) -> Path:
    """Build a video that cycles through images with smooth xfade crossfades.

    fps must be ≥24 for the crossfade to have enough frames to look smooth.
    ken_burns adds a subtle slow zoom-in/out on each image for extra life.
    Note: ken_burns is CPU-intensive at 4K; use a lower --fps (e.g. 24) and
    expect longer encode times.
    """
    log.info("=== Building slideshow video ===")
    n = len(images)
    log.info("Images: %d  fps: %d  ken-burns: %s  fill: %s", n, fps, ken_burns, fill_mode)

    # Each image is shown for seg_dur seconds; crossfades overlap by xfade seconds.
    # Total duration with n slots = n * seg_dur - (n-1) * xfade  →  solve for seg_dur:
    seg_dur = (target_secs + (n - 1) * xfade) / n
    log.info("Segment duration per image: %.1f s  (xfade: %.1f s)", seg_dur, xfade)

    # Probe audio first so we know the real duration to fill.
    audio_dur = probe_duration(audio)
    log.info("Audio duration: %.1f min", audio_dur / 60)

    # How many image slots are needed to cover the full audio?
    # n slots fill:  n * (seg_dur - xfade) + xfade  seconds
    # Solve for n:   n = ceil((audio_dur - xfade) / (seg_dur - xfade))
    n_total = max(n, math.ceil((audio_dur - xfade) / (seg_dur - xfade)))
    if n_total > n:
        log.info("Looping images: need %d slots to cover audio (%.0f cycles)",
                 n_total, n_total / n)
    images_seq = [images[i % n] for i in range(n_total)]

    # ffmpeg inputs: each image looped for exactly seg_dur seconds
    cmd_inputs = []
    for img in images_seq:
        cmd_inputs += ["-loop", "1", "-t", f"{seg_dur:.3f}", "-i", str(img)]

    # Build per-image filter chain
    # Ken Burns: alternate slow zoom-in (even) and zoom-out (odd) per image.
    filters = []
    for i, img in enumerate(images_seq):
        if fill_mode == "crop":
            # Scale to fill the frame, then center-crop to exact output size.
            # No black bars; trims a small portion off the longer edges.
            base = (
                f"scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,"
                f"crop={OUT_W}:{OUT_H}"
            )
        elif fill_mode == "blur":
            # Background: scale to fill → blur heavily → slightly darken.
            # Foreground: scale to fit (preserves full image).
            # Overlay foreground centered on blurred background.
            bg = (
                f"[{i}:v]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase,"
                f"crop={OUT_W}:{OUT_H},"
                f"gblur=sigma=40,"
                f"eq=brightness=-0.15[blur{i}]"
            )
            fg = (
                f"[{i}:v]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease"
                f"[fit{i}]"
            )
            filters.append(bg)
            filters.append(fg)
            if ken_burns:
                d = int(seg_dur * fps)
                z_expr = (f"min(1+(0.05*on/{d}),1.05)" if i % 2 == 0
                          else f"max(1.05-(0.05*on/{d}),1.00)")
                kb = (
                    f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                    f":d={d}:s={OUT_W}x{OUT_H}:fps={fps}"
                )
                filters.append(f"[blur{i}][fit{i}]overlay=(W-w)/2:(H-h)/2,{kb},format=yuv420p[v{i}]")
            else:
                filters.append(
                    f"[blur{i}][fit{i}]overlay=(W-w)/2:(H-h)/2,"
                    f"fps={fps},format=yuv420p[v{i}]"
                )
            continue  # filter already appended above, skip the common append below
        else:  # pad (default)
            # Scale to fit, letterbox/pillarbox with black bars.
            base = (
                f"scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease,"
                f"pad={OUT_W}:{OUT_H}:(ow-iw)/2:(oh-ih)/2:color=black"
            )

        if ken_burns:
            d = int(seg_dur * fps)
            z_expr = (f"min(1+(0.05*on/{d}),1.05)" if i % 2 == 0
                      else f"max(1.05-(0.05*on/{d}),1.00)")
            kb = (
                f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                f":d={d}:s={OUT_W}x{OUT_H}:fps={fps}"
            )
            per_img = f"{base},{kb},format=yuv420p"
        else:
            per_img = f"{base},fps={fps},format=yuv420p"

        filters.append(f"[{i}:v]{per_img}[v{i}]")

    # Chain xfade dissolves between successive image slots
    if n_total == 1:
        video_map = "[v0]"
    else:
        prev = "v0"
        for i in range(1, n_total):
            offset = i * (seg_dur - xfade)
            out_label = f"xf{i}"
            filters.append(
                f"[{prev}][v{i}]xfade=transition=fade:duration={xfade:.3f}"
                f":offset={offset:.3f}[{out_label}]"
            )
            prev = out_label
        video_map = f"[{prev}]"

    out_path.parent.mkdir(parents=True, exist_ok=True)

    run(["ffmpeg", "-y"]
        + cmd_inputs
        + ["-i", str(audio),
           "-filter_complex", ";".join(filters),
           "-map", video_map,
           "-map", f"{n_total}:a",  # audio is the last input (after all image slots)
           "-t", str(audio_dur),   # trim to actual audio length
           "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-c:a", "copy",
           "-movflags", "+faststart",
           str(out_path)])

    final_dur = probe_duration(out_path)
    size_mb = out_path.stat().st_size / 1_048_576
    log.info("Video ready: %s  (%.1f min, %.0f MB)", out_path, final_dur / 60, size_mb)
    return out_path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Build a 1-hour lofi slideshow video from a folder of images."
    )
    ap.add_argument("--images", required=True,
                    help="Folder containing images (HEIC, JPG, PNG, …)")
    ap.add_argument("--out", default=None,
                    help="Output MP4 path (default: output/<folder_name>_1hr.mp4)")
    ap.add_argument("--duration", type=float, default=TARGET_SECS,
                    help="Target video length in seconds (default: 3600 = 1 hour)")
    ap.add_argument("--xfade", type=float, default=XFADE_DUR,
                    help="Crossfade duration between images in seconds (default: 3)")
    ap.add_argument("--fps", type=int, default=FPS,
                    help="Video frame rate (default: 24; lower = faster encode, "
                         "but <24 makes crossfades look choppy)")
    ap.add_argument("--ken-burns", action="store_true",
                    help="Add subtle slow zoom-in/out on each image (slower encode, "
                         "especially at 4K — test with --duration 120 first)")
    ap.add_argument("--fill-mode", default="crop",
                    choices=["crop", "blur", "pad"],
                    help="How to fit images into 16:9 frame: "
                         "'crop' = center-crop to fill (default, no bars), "
                         "'blur' = blurred image fills the bars, "
                         "'pad' = black bars")
    ap.add_argument("--seed", type=int, default=None,
                    help="Random seed for reproducible music selection")
    ap.add_argument("--upload", action="store_true",
                    help="Upload to YouTube via OAuth after building")
    ap.add_argument("--title", default=None,
                    help="YouTube title (required with --upload)")
    ap.add_argument("--desc", default="Lofi music for studying and relaxing. All music is royalty-free.",
                    help="YouTube description (used with --upload)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show plan without executing")
    args = ap.parse_args()

    images_dir = Path(args.images).expanduser().resolve()
    if not images_dir.is_dir():
        log.error("Images folder not found: %s", images_dir)
        return 1

    folder_name = images_dir.name
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
    else:
        out_path = OUTPUT_DIR / f"{folder_name}_1hr.mp4"

    audio_path = out_path.with_suffix("").parent / (out_path.stem.replace("_1hr", "") + "_audio.m4a")

    setup_logging(out_path.with_suffix(".log"))

    log.info("=" * 60)
    log.info("Lofi Slideshow Builder")
    log.info("  Images  : %s", images_dir)
    log.info("  Output  : %s", out_path)
    log.info("  Duration  : %.0f min", args.duration / 60)
    log.info("  Xfade     : %.1f s", args.xfade)
    log.info("  FPS       : %d", args.fps)
    log.info("  Fill mode : %s", args.fill_mode)
    log.info("  Ken Burns : %s", args.ken_burns)
    log.info("  Seed      : %s", args.seed)
    log.info("=" * 60)

    if args.dry_run:
        raw_images = find_images(images_dir)
        log.info("[dry-run] Found %d images:", len(raw_images))
        for img in raw_images:
            log.info("  %s", img.name)
        n = len(raw_images)
        seg_dur = (args.duration + (n - 1) * args.xfade) / n
        log.info("[dry-run] Segment duration per image: %.1f s", seg_dur)
        log.info("[dry-run] No files written.")
        return 0

    start = time.time()

    with tempfile.TemporaryDirectory(prefix="slideshow_heic_") as tmp:
        tmp_dir = Path(tmp)

        # Step 1: Discover + convert images
        raw_images = find_images(images_dir)
        log.info("Found %d images in %s", len(raw_images), images_dir)
        images = prepare_images(raw_images, tmp_dir)

        # Step 2: Build audio
        build_audio(audio_path, args.duration, args.seed)

        # Step 3: Build slideshow video
        build_slideshow(
            images, audio_path, out_path,
            args.duration, args.xfade,
            fps=args.fps, ken_burns=args.ken_burns,
            fill_mode=args.fill_mode,
        )

    # Step 4: Optional YouTube upload
    if args.upload:
        if not args.title:
            log.error("--title is required when using --upload")
            return 1
        upload_script = _HERE / "upload_youtube_oauth.py"
        run([sys.executable, str(upload_script),
             "--video", str(out_path),
             "--title", args.title,
             "--desc", args.desc])

    elapsed = time.time() - start
    log.info("=" * 60)
    log.info("Done in %.1f min → %s", elapsed / 60, out_path)
    log.info("=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
