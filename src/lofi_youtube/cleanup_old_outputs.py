#!/usr/bin/env python3
"""Weekly cleanup: delete daily pipeline output directories older than 7 days.

Each day's outputs live in output/YYYY-MM-DD/. This script removes any such
directory whose name (parsed as a date) is older than --max-age-days.

Usage (from the repo root):
  python3 src/lofi_youtube/cleanup_old_outputs.py
  python3 src/lofi_youtube/cleanup_old_outputs.py --max-age-days 14
  python3 src/lofi_youtube/cleanup_old_outputs.py --dry-run
"""

from __future__ import annotations

import argparse
import os
import shutil
import time
from datetime import date
from pathlib import Path

from paths import OUTPUT_DIR


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-age-days", type=int, default=7,
                    help="Delete directories older than this many days (default: 7)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would be deleted without deleting")
    args = ap.parse_args()

    cutoff = time.time() - args.max_age_days * 86400
    removed, freed = 0, 0.0

    for entry in sorted(OUTPUT_DIR.iterdir()):
        if not entry.is_dir():
            continue
        # Only process directories named YYYY-MM-DD
        try:
            date.fromisoformat(entry.name)
        except ValueError:
            continue

        mtime = entry.stat().st_mtime
        if mtime >= cutoff:
            continue

        # Sum directory size
        size_mb = sum(
            f.stat().st_size for f in entry.rglob("*") if f.is_file()
        ) / 1_048_576

        if args.dry_run:
            print(f"[dry-run] would remove: {entry}  ({size_mb:.1f} MB)")
        else:
            shutil.rmtree(entry)
            print(f"Removed: {entry}  ({size_mb:.1f} MB)")
        removed += 1
        freed += size_mb

    label = "[dry-run] " if args.dry_run else ""
    print(f"\n{label}Done: {removed} director{'y' if removed == 1 else 'ies'}, {freed:.1f} MB freed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
