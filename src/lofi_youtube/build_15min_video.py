#!/usr/bin/env python3
"""Loop a short video to N minutes and mix with an audio track.

Assumptions:
- input video is a seamless loop segment
- audio track is long enough OR you already looped it externally

This script:
- loops video using -stream_loop
- trims to target duration
- mixes audio
- applies loudness normalization + fade in/out

Usage:
  python3 src/lofi_youtube/build_15min_video.py --video loop.mp4 --audio lofi.mp3 --out final.mp4 --minutes 15
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys


def run(cmd: list[str]) -> None:
    p = subprocess.run(cmd)
    if p.returncode != 0:
        raise RuntimeError(f"Command failed ({p.returncode}): {' '.join(cmd)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--audio", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--minutes", type=float, default=15.0)
    ap.add_argument("--fade", type=float, default=2.0)
    args = ap.parse_args()

    duration = args.minutes * 60.0
    fade = args.fade

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    # Audio chain: normalize to -16 LUFS (typical online video), then fade in/out.
    # Note: loudnorm is 2-pass for best results; we use 1-pass here for simplicity.
    afilter = (
        f"loudnorm=I=-16:TP=-1.5:LRA=11,"
        f"afade=t=in:st=0:d={fade},"
        f"afade=t=out:st={max(0.0, duration-fade)}:d={fade}"
    )

    cmd = [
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
    ]

    run(cmd)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1)
