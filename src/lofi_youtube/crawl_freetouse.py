#!/usr/bin/env python3
"""
Bulk-crawl all free tracks from freetouse.com and download their MP3 files.

Polite crawling behaviour:
  - PAGE_SIZE=50 requests per API call (reduces API round-trips)
  - DELAY_API seconds between each API page fetch
  - DELAY_DL seconds between each MP3 download
  - Exponential back-off (up to MAX_RETRIES) on HTTP errors
  - Skips files that already exist on disk
  - Writes a per-run log file (crawl.log) so you can resume or audit

Usage:
  cd lofi_youtube
  python3 src/lofi_youtube/crawl_freetouse.py                     # download everything
  python3 src/lofi_youtube/crawl_freetouse.py --out output/music  # custom output dir
  python3 src/lofi_youtube/crawl_freetouse.py --dry-run           # list only, no files
  python3 src/lofi_youtube/crawl_freetouse.py --query "lofi"      # keyword filter
  python3 src/lofi_youtube/crawl_freetouse.py --max 100           # stop after N tracks
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from paths import ROOT_DIR  # repo root (lofi_youtube/)

# ---------------------------------------------------------------------------
# Politeness settings — tweak here, not scattered through the code
# ---------------------------------------------------------------------------
PAGE_SIZE   = 50      # tracks per API page (max sensible ~100)
DELAY_API   = 1.5     # seconds between API list requests
DELAY_DL    = 2.0     # seconds between MP3 downloads
MAX_RETRIES = 4       # per-request retry limit
BACKOFF_BASE = 3      # seconds; doubles each retry

API_BASE     = "https://api.freetouse.com/v3"
LICENSE_NOTE = "Free To Use License (freetouse.com/license) - free with attribution"

TABLE_HEADER = (
    "| Title | Artist | Source URL | License | Date |\n"
    "|-------|--------|------------|---------|------|\n"
)

# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _request(url: str, timeout: int = 30) -> bytes:
    """GET url with retry / back-off.  Returns raw bytes."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "lofi-youtube-crawler/1.0 (polite; see freetouse.com/license)"}
    )
    delay = BACKOFF_BASE
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and attempt < MAX_RETRIES:
                wait = delay * (2 ** (attempt - 1))
                logging.warning("HTTP %s — back-off %.0fs (attempt %d/%d)",
                                exc.code, wait, attempt, MAX_RETRIES)
                time.sleep(wait)
            else:
                raise
        except urllib.error.URLError as exc:
            if attempt < MAX_RETRIES:
                wait = delay * (2 ** (attempt - 1))
                logging.warning("URLError %s — retry in %.0fs", exc.reason, wait)
                time.sleep(wait)
            else:
                raise
    raise RuntimeError(f"Failed after {MAX_RETRIES} attempts: {url}")


def api_get(path: str, params=None) -> dict:
    url = f"{API_BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    logging.debug("API GET %s", url)
    return json.loads(_request(url))


# ---------------------------------------------------------------------------
# Track helpers
# ---------------------------------------------------------------------------

def artist_names(track: dict) -> str:
    artists = track.get("artists") or []
    return ", ".join(a[1]["name"] for a in artists) if artists else "Unknown"


def track_page_url(track: dict) -> str:
    artists = track.get("artists") or []
    artist_name = artists[0][1]["name"] if artists else "unknown"
    title = track.get("title", "unknown")
    slug_a = urllib.parse.quote(artist_name.replace(" ", "-").lower())
    slug_t = urllib.parse.quote(title.replace(" ", "-").lower())
    return f"https://freetouse.com/music/{slug_a}/{slug_t}"


def safe_filename(title: str) -> str:
    return "".join(c if c.isalnum() or c in " ._-" else "_" for c in title).strip()


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

def iter_all_tracks(query, order: str, sort: str):
    """Yield every track dict from the API, page by page."""
    offset = 0
    total = None
    endpoint = "/music/tracks/search" if query else "/music/tracks/all"

    while True:
        params: dict = {"limit": PAGE_SIZE, "offset": offset, "order": order, "sort": sort}
        if query:
            params["query"] = query

        resp = api_get(endpoint, params)
        page = resp.get("data") or []

        if total is None:
            total = resp.get("pagination", {}).get("count", 0)
            logging.info("Total tracks reported by API: %d", total)

        if not page:
            break

        yield from page
        offset += len(page)

        if total and offset >= total:
            break

        time.sleep(DELAY_API)


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def download_mp3(track: dict, out_dir: Path):
    mp3_url = (track.get("files") or {}).get("mp3")
    if not mp3_url:
        logging.warning("No MP3 URL for track %s (%s)", track.get("id"), track.get("title"))
        return None

    filename = safe_filename(track.get("title", track["id"])) + ".mp3"
    dest = out_dir / filename

    if dest.exists():
        logging.info("  skip (exists): %s", filename)
        return dest

    logging.info("  downloading -> %s", filename)
    data = _request(mp3_url, timeout=120)
    dest.write_bytes(data)
    return dest


# ---------------------------------------------------------------------------
# CREDITS.md
# ---------------------------------------------------------------------------

def append_credits(credits_path: Path, entries: list[dict]) -> None:
    if not entries:
        return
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
    logging.info("Appended %d entries to %s", len(entries), credits_path.name)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Bulk-download all free tracks from freetouse.com.")
    parser.add_argument("--query", help="Keyword filter (searches title/tags/artists)")
    parser.add_argument("--order", default="release_date",
                        choices=["release_date", "views", "plays", "downloads", "staff_order", "random"])
    parser.add_argument("--sort", default="desc", choices=["asc", "desc"])
    parser.add_argument("--max", type=int, default=0, metavar="N",
                        help="Stop after N downloaded tracks (0 = unlimited)")
    parser.add_argument("--skip-premium", action="store_true", default=True)
    parser.add_argument("--include-premium", dest="skip_premium", action="store_false")
    parser.add_argument("--out", default="output/music",
                        help="Output directory (default: output/music)")
    parser.add_argument("--credits", default="CREDITS.md")
    parser.add_argument("--dry-run", action="store_true",
                        help="List tracks without downloading")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    repo_dir = ROOT_DIR
    out_dir  = (repo_dir / args.out).resolve()
    credits_path = (repo_dir / args.credits).resolve()
    log_path = out_dir / "crawl.log"

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
            *([] if args.dry_run else [logging.FileHandler(log_path, encoding="utf-8")]),
        ],
    )

    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        logging.info("Output dir: %s", out_dir)

    new_entries: list[dict] = []
    seen = skipped_premium = skipped_no_url = 0
    downloaded = 0
    errors = 0

    try:
        for track in iter_all_tracks(args.query, args.order, args.sort):
            seen += 1
            title  = track.get("title", "Unknown")
            artist = artist_names(track)
            dur    = track.get("duration", 0)
            mins, secs = divmod(int(dur), 60)

            if args.skip_premium and track.get("is_premium"):
                skipped_premium += 1
                logging.debug("  skip (premium): %s", title)
                continue

            if not (track.get("files") or {}).get("mp3"):
                skipped_no_url += 1
                logging.debug("  skip (no mp3): %s", title)
                continue

            logging.info("[%d] %s — %s (%d:%02d)", seen, title, artist, mins, secs)

            if args.dry_run:
                downloaded += 1
            else:
                try:
                    dest = download_mp3(track, out_dir)
                    if dest:
                        downloaded += 1
                        new_entries.append({
                            "title":   title,
                            "artist":  artist,
                            "url":     track_page_url(track),
                            "license": LICENSE_NOTE,
                            "date":    str(date.today()),
                        })
                        time.sleep(DELAY_DL)
                except Exception as exc:
                    errors += 1
                    logging.error("  ERROR downloading %s: %s", title, exc)

            if args.max and downloaded >= args.max:
                logging.info("Reached --max %d, stopping.", args.max)
                break

    except KeyboardInterrupt:
        logging.info("Interrupted by user.")

    # Write credits once at the end
    if not args.dry_run:
        append_credits(credits_path, new_entries)

    verb = "Would download" if args.dry_run else "Downloaded"
    logging.info(
        "\nDone. Seen=%d | %s=%d | Skipped(premium)=%d | Skipped(no-url)=%d | Errors=%d",
        seen, verb, downloaded, skipped_premium, skipped_no_url, errors,
    )


if __name__ == "__main__":
    main()
