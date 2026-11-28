#!/usr/bin/env python3
"""Fetch the most recently updated video object from a GCS prefix.

Usage:
  python3 src/lofi_youtube/fetch_latest_from_gcs.py --bucket gs://.../prefix --out output/source.mp4

Notes:
- Requires `gsutil` installed + authenticated.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys


def sh(cmd: list[str]) -> str:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"Command failed ({p.returncode}): {' '.join(cmd)}\n{p.stderr.strip()}")
    return p.stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bucket", required=True, help="GCS URL prefix, e.g. gs://veo-videos-generate/videos")
    ap.add_argument("--out", required=True, help="Local output path")
    args = ap.parse_args()

    bucket = args.bucket.rstrip("/")
    out_path = args.out
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)

    # -l gives long listing; we sort by timestamp (last field group varies), so use gsutil ls -l and parse.
    # Output format: <size>  <timestamp>  <url>
    listing = sh(["gsutil", "ls", "-l", f"{bucket}/**"]).splitlines()

    candidates: list[tuple[str, str]] = []  # (timestamp, url)
    for line in listing:
        line = line.strip()
        if not line or line.startswith("TOTAL"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        size, ts, url = parts[0], parts[1], parts[2]
        if size == "0":
            continue
        lower = url.lower()
        if not (lower.endswith(".mp4") or lower.endswith(".mov") or lower.endswith(".mkv")):
            continue
        candidates.append((ts, url))

    if not candidates:
        raise RuntimeError(f"No video objects found under {bucket}")

    candidates.sort(key=lambda x: x[0])
    latest_ts, latest_url = candidates[-1]

    print(f"Latest: {latest_url} ({latest_ts})")
    print(f"Downloading -> {out_path}")
    sh(["gsutil", "cp", latest_url, out_path])

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1)
