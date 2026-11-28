#!/usr/bin/env python3
"""
Download royalty-free lofi audio and record metadata in CREDITS.md.

Supported sources (known royalty-free for YouTube):
  free-stock-music.com, freetouse.com, pixabay.com, mixkit.co,
  uppbeat.io, freemusicarchive.org, incompetech.com, bensound.com,
  YouTube Audio Library (studio.youtube.com)

For any other domain the script stops and asks for explicit confirmation
unless --confirm-license is passed.

Requirements:
  pip install yt-dlp

Usage:
  python3 src/lofi_youtube/download_lofi_audio.py <url> [<url> ...]
  python3 src/lofi_youtube/download_lofi_audio.py <url> --confirm-license
  python3 src/lofi_youtube/download_lofi_audio.py <url> --out output/audio-src
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from paths import ROOT_DIR  # repo root (lofi_youtube/)

# Known royalty-free domains: domain -> license description
KNOWN_FREE_DOMAINS: dict[str, str] = {
    "free-stock-music.com":  "Royalty-free for YouTube (free-stock-music.com)",
    "freetouse.com":         "Royalty-free for YouTube (freetouse.com)",
    "pixabay.com":           "Pixabay Content License - royalty-free",
    "mixkit.co":             "Mixkit Free Music License - royalty-free",
    "uppbeat.io":            "UppBeat Free plan - royalty-free with attribution",
    "freemusicarchive.org":  "Free Music Archive - CHECK per-track license before use",
    "incompetech.com":       "CC BY 4.0 (Kevin MacLeod) - attribution required",
    "bensound.com":          "Bensound Royalty Free - attribution required; verify plan",
    "studio.youtube.com":    "YouTube Audio Library - verify per-track license",
    "youtube.com":           "YouTube Audio Library - verify per-track license",
    "youtu.be":              "YouTube Audio Library - verify per-track license",
}

DIRECT_AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}


def get_domain(url: str) -> str:
    return urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")


def license_for_url(url: str) -> tuple[bool, str]:
    """Return (is_known_free, license_note)."""
    domain = get_domain(url)
    for known, note in KNOWN_FREE_DOMAINS.items():
        if domain == known or domain.endswith("." + known):
            return True, note
    ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
    if ext in DIRECT_AUDIO_EXTS:
        return False, "Direct audio link - license unknown; verify before YouTube use"
    return False, f"Unknown source domain '{domain}' - verify license before YouTube use"


def require_yt_dlp() -> None:
    try:
        subprocess.run(["yt-dlp", "--version"], capture_output=True, check=True)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print("ERROR: yt-dlp not found.\nInstall with:  pip install yt-dlp", file=sys.stderr)
        sys.exit(1)


def fetch_metadata(url: str) -> dict:
    result = subprocess.run(
        ["yt-dlp", "--dump-single-json", "--no-playlist", url],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout)


def download_audio(url: str, out_dir: Path) -> None:
    cmd = [
        "yt-dlp", "--extract-audio", "--audio-format", "mp3", "--audio-quality", "0",
        "--no-playlist", "--output", str(out_dir / "%(title)s.%(ext)s"), url,
    ]
    if subprocess.run(cmd).returncode != 0:
        raise RuntimeError("yt-dlp download failed (see output above).")


def download_direct(url: str, out_dir: Path) -> None:
    filename = os.path.basename(urllib.parse.urlparse(url).path) or "audio.mp3"
    dest = out_dir / filename
    print(f"  Downloading directly -> {dest.name}")
    urllib.request.urlretrieve(url, dest)


TABLE_HEADER = (
    "| Title | Artist | Source URL | License | Date |\n"
    "|-------|--------|------------|---------|------|\n"
)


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


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download royalty-free lofi audio and record credits."
    )
    parser.add_argument("urls", nargs="+", help="Source URLs to download")
    parser.add_argument("--out", default="output/audio-src", help="Output directory (default: output/audio-src)")
    parser.add_argument("--credits", default="CREDITS.md", help="CREDITS.md path (default: CREDITS.md)")
    parser.add_argument("--confirm-license", action="store_true",
                        help="Skip interactive license prompt for unknown domains")
    args = parser.parse_args()

    repo_dir = ROOT_DIR
    out_dir = (repo_dir / args.out).resolve()
    credits_path = (repo_dir / args.credits).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    require_yt_dlp()
    new_entries: list[dict] = []

    for url in args.urls:
        print(f"\n-- {url}")
        known, license_note = license_for_url(url)

        if not known:
            print(f"  WARNING: {license_note}")
            if not args.confirm_license:
                answer = input(
                    "  This domain is NOT on the known royalty-free list.\n"
                    "  Have you verified it is licensed for YouTube use? [y/N]: "
                ).strip().lower()
                if answer != "y":
                    print("  Skipping.")
                    continue

        try:
            ext = os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()
            if ext in DIRECT_AUDIO_EXTS:
                download_direct(url, out_dir)
                title = os.path.splitext(os.path.basename(urllib.parse.urlparse(url).path))[0]
                artist = "Unknown"
            else:
                print("  Fetching metadata...")
                meta = fetch_metadata(url)
                title = meta.get("title") or meta.get("id") or "Unknown"
                artist = (
                    meta.get("uploader") or meta.get("channel")
                    or meta.get("creator") or meta.get("artist") or "Unknown"
                )
                print(f"  Title:  {title}\n  Artist: {artist}")
                print("  Downloading audio...")
                download_audio(url, out_dir)

            new_entries.append({
                "title": title, "artist": artist, "url": url,
                "license": license_note, "date": str(date.today()),
            })
            print("  Done.")
        except Exception as exc:
            print(f"  ERROR: {exc}", file=sys.stderr)

    if new_entries:
        append_credits(credits_path, new_entries)
        print(f"\nDownloaded {len(new_entries)} track(s) -> {out_dir}")
    else:
        print("\nNo tracks downloaded.")


if __name__ == "__main__":
    main()
