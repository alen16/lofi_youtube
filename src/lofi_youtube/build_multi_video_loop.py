#!/usr/bin/env python3
"""Combine multiple videos with smooth crossfade transitions, loop for a target duration,
and mix in lofi audio.

Workflow:
  1. Normalize all input videos to the same resolution/fps/codec.
  2. Concatenate them with xfade transitions between each clip.
  3. Build a single "reel" (the concatenated result).
  4. Loop that reel (with crossfade at the loop seam) to fill target duration.
  5. Mix in audio with loudnorm + fade-in/out.

Usage:
  python3 src/lofi_youtube/build_multi_video_loop.py \
    --videos output/clip1.mp4 output/clip2.mp4 output/clip3.mp4 \
    --audio resources/music/long/track.mp3 \
    --out output/final_1hr.mp4 \
    --minutes 60 \
    --xfade 1.5

Options:
  --videos       One or more input video files (at least 1 required).
  --audio        Optional lofi audio track. If omitted, output is silent.
  --out          Output file path.
  --minutes      Target duration in minutes (default: 60).
  --xfade        Crossfade duration in seconds between clips and at loop seam (default: 1.5).
  --fps          Output frame rate (default: 24).
  --crf          libx264 CRF (default: 18).
  --preset       libx264 preset (default: medium).
  --fade         Audio fade-in/out duration in seconds (default: 3.0).
  --transition   xfade transition type (default: fade). See ffmpeg xfade docs for options.
  --width        Output width in pixels (default: 1920).
  --height       Output height in pixels (default: 1080).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile


def run(cmd: list[str]) -> None:
    print(f"+ {' '.join(cmd)}", flush=True)
    p = subprocess.run(cmd)
    if p.returncode != 0:
        raise RuntimeError(f"Command failed ({p.returncode}): {' '.join(cmd)}")


def ffprobe_duration(path: str) -> float:
    p = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {p.stderr.strip()}")
    return float(p.stdout.strip())


def normalize_video(src: str, dst: str, width: int, height: int, fps: int, crf: int, preset: str) -> None:
    """Re-encode a video to standard resolution/fps, strip audio."""
    run([
        "ffmpeg", "-y",
        "-i", src,
        "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
               f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
               f"fps={fps},format=yuv420p",
        "-an",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", preset,
        "-crf", str(crf),
        dst,
    ])


def build_reel(normalized: list[str], xfade: float, fps: int, transition: str,
               crf: int, preset: str, out: str) -> None:
    """Concatenate multiple clips with xfade transitions into a single reel.

    For N clips we need N-1 xfade filters chained together.
    Each xfade consumes `xfade` seconds from both clips so each clip after the
    first starts `xfade` seconds earlier in the timeline.
    """
    if len(normalized) == 1:
        # Nothing to concatenate; just copy.
        run([
            "ffmpeg", "-y",
            "-i", normalized[0],
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", preset,
            "-crf", str(crf),
            out,
        ])
        return

    durations = [ffprobe_duration(v) for v in normalized]

    # Build filter_complex for N clips with N-1 xfades.
    # Each clip contributes (duration - xfade) seconds to the running offset,
    # except the last clip.
    inputs = "".join(f"-i {v} " for v in normalized)  # used only for logging

    filter_parts: list[str] = []
    # Label all inputs
    labels = [f"[{i}:v]" for i in range(len(normalized))]

    # Chain xfades: [v0][v1] -> [x01], [x01][v2] -> [x012], ...
    offset = 0.0
    prev_label = labels[0]
    for i in range(1, len(normalized)):
        offset += durations[i - 1] - xfade
        out_label = f"[x{i}]"
        filter_parts.append(
            f"{prev_label}{labels[i]}xfade=transition={transition}:"
            f"duration={xfade}:offset={offset}{out_label}"
        )
        prev_label = out_label

    filter_complex = ";".join(filter_parts)
    final_label = prev_label  # e.g. [x3]

    cmd = ["ffmpeg", "-y"]
    for v in normalized:
        cmd += ["-i", v]
    cmd += [
        "-filter_complex", filter_complex,
        "-map", final_label,
        "-an",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", preset,
        "-crf", str(crf),
        out,
    ]
    run(cmd)


def build_crossfade_loop_unit(src: str, xfade: float, fps: int, crf: int, preset: str,
                               transition: str, out: str) -> None:
    """Build a single seamless loop unit from the reel using xfade at the seam."""
    src_dur = ffprobe_duration(src)
    if src_dur <= xfade * 2:
        raise ValueError(
            f"Reel too short ({src_dur:.1f}s) for xfade={xfade}s. "
            "Use shorter --xfade or longer/more clips."
        )
    d_minus = src_dur - xfade
    filter_complex = (
        f"[0:v]split=3[v1][v2][v3];"
        f"[v1]trim=start=0:end={d_minus},setpts=PTS-STARTPTS,fps={fps}[v1t];"
        f"[v2]trim=start={d_minus}:end={src_dur},setpts=PTS-STARTPTS,fps={fps}[v2t];"
        f"[v3]trim=start=0:end={xfade},setpts=PTS-STARTPTS,fps={fps}[v3t];"
        f"[v2t][v3t]xfade=transition={transition}:duration={xfade}:offset=0[vx];"
        f"[v1t][vx]concat=n=2:v=1:a=0[vout]"
    )
    run([
        "ffmpeg", "-y",
        "-i", src,
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-an",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", preset,
        "-crf", str(crf),
        out,
    ])


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Combine multiple videos with crossfade transitions and loop for target duration."
    )
    ap.add_argument("--videos", nargs="+", required=True, help="Input video files (1 or more)")
    ap.add_argument("--audio", help="Optional lofi audio track; if omitted output is silent")
    ap.add_argument("--out", required=True, help="Output MP4 path")
    ap.add_argument("--minutes", type=float, default=60.0, help="Target duration in minutes (default: 60)")
    ap.add_argument("--xfade", type=float, default=1.5, help="Crossfade duration in seconds (default: 1.5)")
    ap.add_argument("--fps", type=int, default=24, help="Output frame rate (default: 24)")
    ap.add_argument("--crf", type=int, default=18, help="libx264 CRF quality (default: 18)")
    ap.add_argument("--preset", default="medium", help="libx264 preset (default: medium)")
    ap.add_argument("--fade", type=float, default=3.0, help="Audio fade in/out seconds (default: 3.0)")
    ap.add_argument("--transition", default="fade", help="xfade transition type (default: fade)")
    ap.add_argument("--width", type=int, default=1920, help="Output width (default: 1920)")
    ap.add_argument("--height", type=int, default=1080, help="Output height (default: 1080)")
    args = ap.parse_args()

    for v in args.videos:
        if not os.path.isfile(v):
            print(f"ERROR: Video file not found: {v}", file=sys.stderr)
            return 1
    if args.audio and not os.path.isfile(args.audio):
        print(f"ERROR: Audio file not found: {args.audio}", file=sys.stderr)
        return 1

    target_duration = args.minutes * 60.0
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        # Step 1: Normalize all input videos.
        print(f"\n[1/4] Normalizing {len(args.videos)} video(s) to {args.width}x{args.height} @ {args.fps}fps...")
        normalized: list[str] = []
        for i, v in enumerate(args.videos):
            dst = os.path.join(td, f"norm_{i:02d}.mp4")
            normalize_video(v, dst, args.width, args.height, args.fps, args.crf, args.preset)
            normalized.append(dst)

        # Step 2: Build the reel (all clips concatenated with xfade transitions).
        print(f"\n[2/4] Building reel ({len(normalized)} clips with {args.xfade}s xfade transitions)...")
        reel = os.path.join(td, "reel.mp4")
        build_reel(normalized, args.xfade, args.fps, args.transition, args.crf, args.preset, reel)

        reel_dur = ffprobe_duration(reel)
        print(f"      Reel duration: {reel_dur:.2f}s")

        # Step 3: Build a seamless loop unit from the reel.
        print(f"\n[3/4] Building seamless loop unit (xfade at loop seam)...")
        loop_unit = os.path.join(td, "loop_unit.mp4")
        build_crossfade_loop_unit(
            reel, args.xfade, args.fps, args.crf, args.preset, args.transition, loop_unit
        )

        loop_unit_dur = ffprobe_duration(loop_unit)
        loops_needed = int(target_duration / loop_unit_dur) + 2
        print(f"      Loop unit duration: {loop_unit_dur:.2f}s → ~{loops_needed} loops needed for {args.minutes}min")

        # Step 4: Stream-loop the unit to target duration and mux audio.
        print(f"\n[4/4] Looping to {target_duration:.0f}s and muxing audio...")

        if args.audio:
            fade_out_st = max(0.0, target_duration - args.fade)
            afilter = (
                f"loudnorm=I=-16:TP=-1.5:LRA=11,"
                f"afade=t=in:st=0:d={args.fade},"
                f"afade=t=out:st={fade_out_st}:d={args.fade}"
            )
            run([
                "ffmpeg", "-y",
                "-stream_loop", "-1",
                "-i", loop_unit,
                "-i", args.audio,
                "-t", str(target_duration),
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-preset", args.preset,
                "-crf", str(args.crf),
                "-c:a", "aac",
                "-b:a", "192k",
                "-af", afilter,
                "-shortest",
                "-movflags", "+faststart",
                args.out,
            ])
        else:
            run([
                "ffmpeg", "-y",
                "-stream_loop", "-1",
                "-i", loop_unit,
                "-t", str(target_duration),
                "-an",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-preset", args.preset,
                "-crf", str(args.crf),
                "-movflags", "+faststart",
                args.out,
            ])

    actual_dur = ffprobe_duration(args.out)
    print(f"\nDone! Output: {args.out} ({actual_dur/60:.2f} min)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1)
