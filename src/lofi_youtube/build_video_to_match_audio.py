#!/usr/bin/env python3
"""Loop a video (with optional crossfade loop) to match the duration of an audio file.

This is for the common workflow:
- Generate a short Veo clip (ideally loopable)
- Have a target music track of known duration
- Produce a final MP4 that is exactly the same duration as the music

Usage:
  python3 src/lofi_youtube/build_video_to_match_audio.py \
    --video output/loop-segment.mp4 \
    --audio resources/music/track.mp3 \
    --out output/final.mp4 \
    --xfade 1.5

Notes:
- If --xfade > 0, we build a crossfaded loop unit first.
- We force CFR fps=24 for xfade stability.
- Video is encoded (libx264). Audio is AAC.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile


def run(cmd: list[str]) -> None:
    p = subprocess.run(cmd)
    if p.returncode != 0:
        raise RuntimeError(f"Command failed ({p.returncode}): {' '.join(cmd)}")


def ffprobe_duration(path: str) -> float:
    p = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip())
    return float(p.stdout.strip())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--xfade", type=float, default=1.5)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--preset", default="medium")
    ap.add_argument("--fade", type=float, default=3.0)
    args = ap.parse_args()

    duration = ffprobe_duration(args.audio)
    if duration <= 1:
        raise ValueError("Audio duration too short")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    # Audio filter: loudnorm + fade in/out
    fade_out_st = max(0.0, duration - args.fade)
    afilter = (
        f"loudnorm=I=-16:TP=-1.5:LRA=11,"
        f"afade=t=in:st=0:d={args.fade},"
        f"afade=t=out:st={fade_out_st}:d={args.fade}"
    )

    if args.xfade > 0:
        src_dur = ffprobe_duration(args.video)
        if src_dur <= args.xfade * 2:
            raise ValueError(f"Video too short for xfade={args.xfade}s (duration={src_dur}s)")

        d_minus = src_dur - args.xfade

        filter_complex = (
            f"[0:v]split=3[v1][v2][v3];"
            f"[v1]trim=start=0:end={d_minus},setpts=PTS-STARTPTS,fps={args.fps}[v1t];"
            f"[v2]trim=start={d_minus}:end={src_dur},setpts=PTS-STARTPTS,fps={args.fps}[v2t];"
            f"[v3]trim=start=0:end={args.xfade},setpts=PTS-STARTPTS,fps={args.fps}[v3t];"
            f"[v2t][v3t]xfade=transition=fade:duration={args.xfade}:offset=0[vx];"
            f"[v1t][vx]concat=n=2:v=1:a=0[vout]"
        )

        with tempfile.TemporaryDirectory() as td:
            loop_unit = os.path.join(td, "loop_unit.mp4")
            run([
                "ffmpeg",
                "-y",
                "-i",
                args.video,
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-an",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                args.preset,
                "-crf",
                str(args.crf),
                loop_unit,
            ])

            run([
                "ffmpeg",
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                loop_unit,
                "-i",
                args.audio,
                "-t",
                str(duration),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                args.preset,
                "-crf",
                str(args.crf),
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-af",
                afilter,
                "-shortest",
                "-movflags",
                "+faststart",
                args.out,
            ])
    else:
        run([
            "ffmpeg",
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            args.video,
            "-i",
            args.audio,
            "-t",
            str(duration),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            args.preset,
            "-crf",
            str(args.crf),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-af",
            afilter,
            "-shortest",
            "-movflags",
            "+faststart",
            args.out,
        ])

    print(f"Wrote: {args.out} (duration={duration:.3f}s)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1)
