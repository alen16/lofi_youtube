#!/usr/bin/env python3
"""
Randomly compose a 1-hour lofi video from multiple video clips and music tracks.

Steps:
  1. Randomly shuffle all clips from resources/video/
  2. Normalize each clip to a common resolution/fps
  3. Concatenate clips with crossfades -> master reel (~2 min)
  4. Loop master reel to fill 1 hour
  5. Randomly pick MP3 tracks until >= 60 min, concat + loudnorm
  6. Mux video + audio -> final MP4

Usage (from the repo root):
  python3 src/lofi_youtube/compose_1hr_random.py
  python3 src/lofi_youtube/compose_1hr_random.py --out output/my_1hr.mp4
  python3 src/lofi_youtube/compose_1hr_random.py --seed 42     # reproducible
  python3 src/lofi_youtube/compose_1hr_random.py --dry-run     # show selections only
  python3 src/lofi_youtube/compose_1hr_random.py --num-clips 6 # use random 6 of 12 clips
"""

from __future__ import annotations

import argparse
import glob
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path
from paths import MUSIC_DIR, OUTPUT_DIR, VIDEO_DIR


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run(cmd: list, check=True, quiet=False):
    print("  $", " ".join(str(c) for c in cmd))
    result = subprocess.run(
        cmd, check=False,
        stdout=subprocess.DEVNULL if quiet else None,
        stderr=subprocess.DEVNULL if quiet else None,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"Command failed (exit {result.returncode}): {' '.join(str(c) for c in cmd)}")
    return result


def probe_duration(path) -> float:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {p.stderr.strip()}")
    return float(p.stdout.strip())


def probe_resolution(path) -> tuple:
    """Return (width, height) of the first video stream."""
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height",
         "-of", "csv=p=0", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    w, h = p.stdout.strip().split(",")
    return int(w), int(h)


def fmt_duration(secs: float) -> str:
    h, rem = divmod(int(secs), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# Video: normalize + concatenate clips
# ---------------------------------------------------------------------------

def normalize_clip(src: str, dst: str, width: int, height: int,
                   fps: int, preset: str, crf: int):
    """Re-encode a clip to target resolution/fps, letterboxing if needed."""
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"fps={fps},setsar=1"
    )
    run(["ffmpeg", "-y", "-i", src,
         "-vf", vf,
         "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-preset", preset, "-crf", str(crf),
         "-an", dst])


def build_master_reel(clips: list, durations: list, dst: str,
                      video_xfade: float, preset: str, crf: int):
    """
    Concatenate normalized clips with xfade transitions into a single master reel.
    Falls back to simple concat for clips too short for xfade.
    """
    n = len(clips)
    if n == 1:
        # Just copy the single normalized clip
        run(["ffmpeg", "-y", "-i", clips[0], "-c", "copy", dst])
        return

    # Build filter_complex with xfade chain
    # xfade offset for clip i = sum of (dur[0]..dur[i-1]) - i * xfade
    inputs = []
    for c in clips:
        inputs += ["-i", c]

    filters = []
    prev = "[0:v]"
    running_offset = 0.0

    for i in range(1, n):
        xf = min(video_xfade, durations[i - 1] / 3, durations[i] / 3)
        xf = max(xf, 0.1)
        running_offset += durations[i - 1] - xf
        out_label = f"[xf{i}]"
        filters.append(
            f"{prev}[{i}:v]xfade=transition=fade"
            f":duration={xf:.3f}:offset={running_offset:.3f}{out_label}"
        )
        prev = out_label

    filter_complex = ";".join(filters)
    # last label has brackets already
    run(["ffmpeg", "-y"]
        + inputs
        + ["-filter_complex", filter_complex,
           "-map", prev,
           "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-preset", preset, "-crf", str(crf),
           "-an", dst])


# ---------------------------------------------------------------------------
# Audio: pick random tracks, concat + loudnorm
# ---------------------------------------------------------------------------

def build_audio(tracks: list, durations: list, dst: str, xfade: float):
    total = sum(durations)
    if len(tracks) == 1:
        mp3 = tracks[0]
        fade_out_st = max(0.0, durations[0] - 3)
        run(["ffmpeg", "-y", "-i", mp3,
             "-af", (f"loudnorm=I=-16:TP=-1.5:LRA=11,"
                     f"afade=t=in:st=0:d=3,"
                     f"afade=t=out:st={fade_out_st:.1f}:d=3"),
             "-c:a", "aac", "-b:a", "192k", dst])
        return

    inputs = []
    for mp3 in tracks:
        inputs += ["-i", mp3]

    filters = []
    for i in range(len(tracks)):
        filters.append(f"[{i}:a]loudnorm=I=-16:TP=-1.5:LRA=11[a{i}]")

    prev = "a0"
    for i in range(1, len(tracks)):
        out_label = f"cf{i}"
        filters.append(
            f"[{prev}][a{i}]acrossfade=d={xfade}:c1=tri:c2=tri[{out_label}]"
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
           "-c:a", "aac", "-b:a", "192k", dst])


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    music_dir  = MUSIC_DIR
    video_dir  = VIDEO_DIR
    output_dir = OUTPUT_DIR

    ap = argparse.ArgumentParser(description="Compose a random 1-hour lofi video.")
    ap.add_argument("--out", default=str(output_dir / "random_1hr.mp4"))
    ap.add_argument("--music-dir", default=str(music_dir))
    ap.add_argument("--video-dir", default=str(video_dir))
    ap.add_argument("--target-minutes", type=float, default=60)
    ap.add_argument("--num-clips", type=int, default=0,
                    help="How many video clips to use (0 = all available, shuffled)")
    ap.add_argument("--width",  type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--fps",    type=int, default=24)
    ap.add_argument("--video-xfade", type=float, default=1.0,
                    help="Crossfade between video clips in seconds (default: 1.0)")
    ap.add_argument("--audio-xfade", type=float, default=1.5,
                    help="Crossfade between audio tracks in seconds (default: 1.5)")
    ap.add_argument("--seed",  type=int, default=None)
    ap.add_argument("--crf",   type=int, default=23)
    ap.add_argument("--preset", default="fast")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.seed is not None:
        random.seed(args.seed)

    target_secs = args.target_minutes * 60

    # ------------------------------------------------------------------
    # 1. Find & shuffle video clips
    # ------------------------------------------------------------------
    exts = ["*.MOV", "*.mov", "*.mp4", "*.MP4", "*.mkv"]
    video_candidates = []
    for ext in exts:
        video_candidates.extend(glob.glob(os.path.join(args.video_dir, ext)))
    video_candidates = sorted(set(video_candidates))

    if not video_candidates:
        print(f"ERROR: No video clips found in {args.video_dir}", file=sys.stderr)
        sys.exit(1)

    random.shuffle(video_candidates)
    if args.num_clips and args.num_clips < len(video_candidates):
        video_candidates = video_candidates[:args.num_clips]

    print(f"\nVideo clips selected ({len(video_candidates)}) — play order:")
    clip_durations = []
    for v in video_candidates:
        dur = probe_duration(v)
        clip_durations.append(dur)
        print(f"  {Path(v).name}  ({fmt_duration(dur)})")
    reel_dur = sum(clip_durations)
    print(f"  Master reel duration: {fmt_duration(reel_dur)}")

    # ------------------------------------------------------------------
    # 2. Find & pick music tracks
    # ------------------------------------------------------------------
    all_mp3s = glob.glob(os.path.join(args.music_dir, "**", "*.mp3"), recursive=True)
    all_mp3s += glob.glob(os.path.join(args.music_dir, "*.mp3"))
    all_mp3s = sorted(set(all_mp3s))

    if not all_mp3s:
        print(f"ERROR: No MP3 files found in {args.music_dir}", file=sys.stderr)
        sys.exit(1)

    random.shuffle(all_mp3s)
    selected_tracks, track_durations, total_audio = [], [], 0.0

    for mp3 in all_mp3s:
        try:
            dur = probe_duration(mp3)
        except Exception as e:
            print(f"  skip (probe error): {Path(mp3).name} — {e}")
            continue
        if dur < 10:
            continue
        selected_tracks.append(mp3)
        track_durations.append(dur)
        total_audio += dur
        if total_audio >= target_secs:
            break

    print(f"\nMusic tracks selected ({len(selected_tracks)}, {fmt_duration(total_audio)} total):")
    for mp3, dur in zip(selected_tracks, track_durations):
        print(f"  {Path(mp3).name}  ({fmt_duration(dur)})")

    if args.dry_run:
        print("\n[dry-run] Done — no files written.")
        return

    # ------------------------------------------------------------------
    # 3. Build everything
    # ------------------------------------------------------------------
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        # Step 1: Normalize each clip
        print(f"\n--- Step 1/4: Normalizing {len(video_candidates)} clips to "
              f"{args.width}x{args.height} @ {args.fps}fps ---")
        norm_clips = []
        norm_durs = []
        for i, (clip, dur) in enumerate(zip(video_candidates, clip_durations)):
            dst = os.path.join(td, f"norm_{i:03d}.mp4")
            print(f"  [{i+1}/{len(video_candidates)}] {Path(clip).name}")
            normalize_clip(clip, dst, args.width, args.height, args.fps, args.preset, args.crf)
            norm_clips.append(dst)
            norm_durs.append(probe_duration(dst))

        # Step 2: Concatenate clips -> master reel
        print("\n--- Step 2/4: Concatenating clips into master reel ---")
        master_reel = os.path.join(td, "master_reel.mp4")
        build_master_reel(norm_clips, norm_durs, master_reel,
                          args.video_xfade, args.preset, args.crf)
        master_dur = probe_duration(master_reel)
        print(f"  Master reel: {fmt_duration(master_dur)}")

        # Step 3: Build audio
        print(f"\n--- Step 3/4: Building audio ({len(selected_tracks)} tracks) ---")
        concat_audio = os.path.join(td, "audio.m4a")
        build_audio(selected_tracks, track_durations, concat_audio, args.audio_xfade)
        audio_dur = probe_duration(concat_audio)
        print(f"  Audio ready: {fmt_duration(audio_dur)}")

        # Step 4: Loop master reel over audio -> final
        print("\n--- Step 4/4: Looping master reel over audio -> final MP4 ---")
        run(["ffmpeg", "-y",
             "-stream_loop", "-1", "-i", master_reel,
             "-i", concat_audio,
             "-map", "0:v", "-map", "1:a",
             "-t", str(audio_dur),
             "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-preset", args.preset, "-crf", str(args.crf),
             "-c:a", "copy",
             "-movflags", "+faststart",
             str(out_path)])

    print(f"\nDone! -> {out_path}")
    print(f"Duration : {fmt_duration(audio_dur)}")
    print(f"Clips    : {len(video_candidates)}")
    print(f"Tracks   : {len(selected_tracks)}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(1)
    except Exception as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)
