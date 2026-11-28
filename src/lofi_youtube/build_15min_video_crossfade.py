#!/usr/bin/env python3
"""Build a ~15 minute video by looping a clip with a seamless crossfade at each loop.

When the source clip's first/last frames don't match, a hard loop is noticeable.
This script creates a crossfaded loop using ffmpeg filter_complex, then loops
that result to target duration.

Approach:
- Take input clip (duration = D)
- Build a single "loop unit" that is (D - xfade) seconds long:
  - base segment: [0 .. D-xfade)
  - overlap: last xfade seconds crossfaded into first xfade seconds
- Then stream_loop that loop unit and trim to target duration.

Usage:
  python3 src/lofi_youtube/build_15min_video_crossfade.py \
    --video output/loop-segment.mp4 \
    --audio output/audio.mp3 \
    --out output/final_15min.mp4 \
    --minutes 15 \
    --xfade 1.5

Notes:
- Requires ffmpeg.
- Audio is treated similarly to build_15min_video.py (loudnorm + fades).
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


def probe_duration(path: str) -> float:
    # Use ffprobe to read duration in seconds.
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        path,
    ]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {p.stderr.strip()}")
    return float(p.stdout.strip())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--audio", required=False, help="Optional. If omitted, output will be silent.")
    ap.add_argument("--out", required=True)
    ap.add_argument("--minutes", type=float, default=15.0)
    ap.add_argument("--xfade", type=float, default=1.5, help="seconds to crossfade between end and start")
    ap.add_argument("--fade", type=float, default=2.0, help="audio fade in/out duration")
    args = ap.parse_args()

    duration = args.minutes * 60.0
    xfade = args.xfade
    fade = args.fade

    if xfade <= 0:
        raise ValueError("--xfade must be > 0")

    src_dur = probe_duration(args.video)
    if src_dur <= xfade * 2:
        raise ValueError(f"Video too short for xfade={xfade}s (duration={src_dur}s). Use a longer loop segment.")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        loop_unit = os.path.join(td, "loop_unit.mp4")

        # Build one crossfaded loop unit.
        # v1: [0 .. D-xfade)
        # v2: last xfade seconds
        # v3: first xfade seconds
        # xfade v2->v3 over xfade duration; then concat v1 + xfade_out
        d_minus = src_dur - xfade
        # xfade requires constant frame rate. Force CFR (24 fps default) on the trimmed streams.
        # If your clip is not 24 fps, change fps= below to match.
        filter_complex = (
            f"[0:v]split=3[v1][v2][v3];"
            f"[v1]trim=start=0:end={d_minus},setpts=PTS-STARTPTS,fps=24[v1t];"
            f"[v2]trim=start={d_minus}:end={src_dur},setpts=PTS-STARTPTS,fps=24[v2t];"
            f"[v3]trim=start=0:end={xfade},setpts=PTS-STARTPTS,fps=24[v3t];"
            f"[v2t][v3t]xfade=transition=fade:duration={xfade}:offset=0[vx];"
            f"[v1t][vx]concat=n=2:v=1:a=0[vout]"
        )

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
            "medium",
            "-crf",
            "18",
            loop_unit,
        ])

        # Now loop the unit to target duration and (optionally) mix audio.
        if args.audio:
            afilter = (
                f"loudnorm=I=-16:TP=-1.5:LRA=11,"
                f"afade=t=in:st=0:d={fade},"
                f"afade=t=out:st={max(0.0, duration-fade)}:d={fade}"
            )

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
                "medium",
                "-crf",
                "18",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-af",
                afilter,
                "-shortest",
                args.out,
            ])
        else:
            run([
                "ffmpeg",
                "-y",
                "-stream_loop",
                "-1",
                "-i",
                loop_unit,
                "-t",
                str(duration),
                "-an",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "medium",
                "-crf",
                "18",
                args.out,
            ])

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1)
