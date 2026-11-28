#!/usr/bin/env python3
"""
Download royalty-free music from freetouse.com via their public API and
record metadata in CREDITS.md.

License: Free To Use License (https://freetouse.com/license)
  Free non-commercial use with attribution. Verify terms before commercial use.

API base: https://api.freetouse.com/v3  (no key required)

Usage:
  # Search by keyword and download up to N tracks
  python3 src/lofi_youtube/download_freetouse.py --query "lofi" --limit 5

  # Download top N tracks overall
  python3 src/lofi_youtube/download_freetouse.py --limit 10 --order downloads

  # Download tracks from a specific category ID
  python3 src/lofi_youtube/download_freetouse.py --category <uuid> --limit 5

  # Download a single track by ID
  python3 src/lofi_youtube/download_freetouse.py --track-id <uuid>

  # Dry-run (print what would be downloaded, no files written)
  python3 src/lofi_youtube/download_freetouse.py --query "lofi chill" --limit 5 --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from paths import ROOT_DIR  # repo root (lofi_youtube/)

API_BASE = "https://api.freetouse.com/v3"
LICENSE_NOTE = "Free To Use License (freetouse.com/license) - free with attribution; verify commercial terms"

TABLE_HEADER = (
    "| Title | Artist | Source URL | License | Date |\n"
    "|-------|--------|------------|---------|------|\n"
)


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

def api_get(path: str, params=None) -> dict:
    url = f"{API_BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(url, headers={"User-Agent": "lofi-youtube-downloader/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def track_page_url(track: dict) -> str:
    """Build a human-readable freetouse.com page URL for a track."""
    artists = track.get("artists") or []
    artist_name = artists[0][1]["name"] if artists else "unknown"
    title = track.get("title", "unknown")
    slug_artist = urllib.parse.quote(artist_name.replace(" ", "-").lower())
    slug_title = urllib.parse.quote(title.replace(" ", "-").lower())
    return f"https://freetouse.com/music/{slug_artist}/{slug_title}"


def artist_names(track: dict) -> str:
    artists = track.get("artists") or []
    return ", ".join(a[1]["name"] for a in artists) if artists else "Unknown"


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def download_track(track: dict, out_dir: Path) -> Path:
    mp3_url = (track.get("files") or {}).get("mp3")
    if not mp3_url:
        raise ValueError(f"No MP3 URL for track {track['id']!r}")

    title = track.get("title", track["id"])
    # Sanitize filename
    safe_title = "".join(c if c.isalnum() or c in " ._-" else "_" for c in title).strip()
    dest = out_dir / f"{safe_title}.mp3"

    # Skip if already downloaded
    if dest.exists():
        print(f"  Already exists, skipping: {dest.name}")
        return dest

    print(f"  Downloading -> {dest.name}")
    req = urllib.request.Request(mp3_url, headers={"User-Agent": "lofi-youtube-downloader/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
        while chunk := resp.read(65536):
            fh.write(chunk)
    return dest


# ---------------------------------------------------------------------------
# CREDITS.md
# ---------------------------------------------------------------------------

def append_credits(credits_path: Path, entries: list[dict]) -> None:
    text = credits_path.read_text() if credits_path.exists() else ""
    if "## Music" not in text:
        text += "\n## Music\n\n" + TABLE_HEADER
    elif TABLE_HEADER.splitlines()[0] not in text:
        idx = text.index("## Music") + len("## Music")
        text = text[:idx] + "\n\n" + TABLE_HEADER + text[idx:]
    rows = "".join(
        f"| {e['title']} | {e['artist']} | {e['url']} | {e['license']} | {e['date']} |\n"
        for e in entries
    )
    credits_path.write_text(text.rstrip() + "\n" + rows)
    print(f"  Appended {len(entries)} entry/entries to {credits_path.name}")


# ---------------------------------------------------------------------------
# Fetch track lists
# ---------------------------------------------------------------------------

def fetch_tracks(args) -> list[dict]:
    """Return a list of Track objects based on CLI args."""
    if args.track_id:
        resp = api_get(f"/music/tracks/{args.track_id}")
        track = resp.get("data")
        return [track] if track else []

    params: dict = {
        "limit": args.limit or 0,
        "offset": args.offset,
        "order": args.order,
        "sort": args.sort,
    }

    if args.query:
        params["query"] = args.query
        resp = api_get("/music/tracks/search", params)
    elif args.category:
        resp = api_get(f"/music/categories/{args.category}/tracks", params)
    elif args.artist:
        resp = api_get(f"/music/artists/{args.artist}/tracks", params)
    else:
        resp = api_get("/music/tracks/all", params)

    return resp.get("data") or []


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download royalty-free music from freetouse.com."
    )
    # Source selection (mutually exclusive)
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--query", help="Search terms (matched against title, tags, artists)")
    src.add_argument("--category", metavar="UUID", help="Download tracks from a category ID")
    src.add_argument("--artist", metavar="UUID", help="Download tracks from an artist ID")
    src.add_argument("--track-id", metavar="UUID", help="Download a single track by ID")

    parser.add_argument("--limit", type=int, default=5, help="Max tracks to download (default: 5)")
    parser.add_argument("--offset", type=int, default=0, help="Offset for list results")
    parser.add_argument("--order", default="downloads",
                        choices=["release_date", "views", "plays", "downloads", "staff_order", "random"],
                        help="Sort field (default: downloads)")
    parser.add_argument("--sort", default="desc", choices=["asc", "desc"])
    parser.add_argument("--skip-premium", action="store_true", default=True,
                        help="Skip premium tracks (default: true)")
    parser.add_argument("--include-premium", dest="skip_premium", action="store_false",
                        help="Include premium tracks (files may not be downloadable)")
    parser.add_argument("--out", default="output/audio-src",
                        help="Output directory (default: output/audio-src)")
    parser.add_argument("--credits", default="CREDITS.md",
                        help="CREDITS.md path (default: CREDITS.md)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print what would be downloaded without downloading")
    args = parser.parse_args()

    repo_dir = ROOT_DIR
    out_dir = (repo_dir / args.out).resolve()
    credits_path = (repo_dir / args.credits).resolve()

    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    print("Fetching track list from freetouse.com API...")
    try:
        tracks = fetch_tracks(args)
    except Exception as exc:
        print(f"ERROR fetching tracks: {exc}", file=sys.stderr)
        sys.exit(1)

    if not tracks:
        print("No tracks found.")
        return

    if args.skip_premium:
        before = len(tracks)
        tracks = [t for t in tracks if not t.get("is_premium")]
        skipped = before - len(tracks)
        if skipped:
            print(f"Skipped {skipped} premium track(s).")

    print(f"Found {len(tracks)} track(s).")
    new_entries: list[dict] = []

    for track in tracks:
        title = track.get("title", "Unknown")
        artist = artist_names(track)
        page_url = track_page_url(track)
        duration = track.get("duration", 0)
        mins, secs = divmod(int(duration), 60)

        print(f"\n-- {title} by {artist} ({mins}:{secs:02d})")
        print(f"   {page_url}")

        if args.dry_run:
            print("   [dry-run] would download")
            continue

        try:
            download_track(track, out_dir)
            new_entries.append({
                "title": title,
                "artist": artist,
                "url": page_url,
                "license": LICENSE_NOTE,
                "date": str(date.today()),
            })
            print("   Done.")
        except Exception as exc:
            print(f"   ERROR: {exc}", file=sys.stderr)

    if new_entries:
        append_credits(credits_path, new_entries)
        print(f"\nDownloaded {len(new_entries)} track(s) -> {out_dir}")
    elif not args.dry_run:
        print("\nNo tracks downloaded.")


if __name__ == "__main__":
    main()
