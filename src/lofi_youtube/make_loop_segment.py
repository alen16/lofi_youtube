#!/usr/bin/env python3
"""Trim a source video into a candidate loop segment.

This is intentionally simple: you pick a segment that already looks loopable.
If you need crossfade looping, we can add that later.

Usage:
  python3 src/lofi_youtube/make_loop_segment.py --in input.mp4 --out loop.mp4 --start 0 --duration 20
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
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float, required=True)
    args = ap.parse_args()

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    # Re-encode with a standard baseline for smoother later concat.
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(args.start),
        "-t",
        str(args.duration),
        "-i",
        args.inp,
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
