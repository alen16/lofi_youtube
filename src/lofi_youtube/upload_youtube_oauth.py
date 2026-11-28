#!/usr/bin/env python3
"""Upload a video directly to YouTube via OAuth 2.0 (YouTube Data API v3).

First run: opens a browser for Google sign-in and saves a token to
--token-file (default: resources/config/youtube_oauth_token.json).
Subsequent runs reuse the saved token and refresh it automatically.

Usage (from the repo root):
  python3 src/lofi_youtube/upload_youtube_oauth.py \
    --video output/2026-05-03/1hr.mp4 \
    --title "1 Hour Deep Focus Lofi • Evening Library" \
    --desc "Lofi beats for studying..." \
    --client-secret resources/config/client_secret_*.json

  # Dry run (auth + metadata only, no actual upload)
  python3 src/lofi_youtube/upload_youtube_oauth.py --video ... --title ... --dry-run
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from pathlib import Path

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from paths import CONFIG_DIR

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB resumable upload chunks


def get_credentials(client_secret: Path, token_file: Path) -> Credentials:
    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
            creds = flow.run_local_server(port=0)
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(creds.to_json())
        print(f"Token saved: {token_file}")

    return creds


def upload_video(
    youtube,
    video_path: Path,
    title: str,
    description: str,
    category_id: str = "10",   # Music
    privacy: str = "public",
) -> str:
    body = {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        resumable=True,
        chunksize=CHUNK_SIZE,
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    print(f"Uploading {video_path.name} ({video_path.stat().st_size / 1_048_576:.0f} MB) ...")
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            print(f"  {pct}% uploaded...", end="\r")

    print()
    video_id = response["id"]
    print(f"Upload complete! Video ID: {video_id}")
    print(f"URL: https://www.youtube.com/watch?v={video_id}")
    return video_id  # type: str


def main() -> int:
    ap = argparse.ArgumentParser(description="Upload video to YouTube via OAuth 2.0.")
    ap.add_argument("--video", required=True, help="Path to MP4 file")
    ap.add_argument("--title", required=True, help="YouTube video title")
    ap.add_argument("--desc", default="", help="Video description")
    ap.add_argument("--privacy", default="public", choices=["public", "unlisted", "private"])
    ap.add_argument("--client-secret", default=None,
                    help="OAuth client secret JSON (default: auto-detect in resources/config/)")
    ap.add_argument("--token-file", default=None,
                    help="Where to save/load the OAuth token (default: resources/config/youtube_oauth_token.json)")
    ap.add_argument("--thumbnail", default=None, help="Path to thumbnail JPEG (optional)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Authenticate and print metadata but do not upload")
    args = ap.parse_args()

    video_path = Path(args.video)
    if not video_path.exists():
        print(f"ERROR: video not found: {video_path}", file=sys.stderr)
        return 1

    # Auto-detect client secret
    config_dir = CONFIG_DIR
    token_file = Path(args.token_file) if args.token_file else config_dir / "youtube_oauth_token.json"
    if args.client_secret:
        client_secret = Path(args.client_secret)
    else:
        matches = sorted(config_dir.glob("client_secret_*.json"))
        if not matches:
            print(f"ERROR: no client_secret_*.json found in {config_dir}", file=sys.stderr)
            return 1
        # Several OAuth clients live in config/; prefer the one the cached token was issued to.
        client_secret = matches[0]
        try:
            token_client = json.loads(token_file.read_text()).get("client_id", "")
            client_secret = next((m for m in matches if token_client and token_client in m.name), matches[0])
        except (OSError, ValueError):
            pass
    print(f"Using client secret: {client_secret.name}")

    creds = get_credentials(client_secret, token_file)
    youtube = build("youtube", "v3", credentials=creds)

    print(f"Title    : {args.title}")
    print(f"Privacy  : {args.privacy}")
    print(f"Video    : {video_path} ({video_path.stat().st_size / 1_048_576:.0f} MB)")

    if args.dry_run:
        print("[dry-run] Skipping upload.")
        return 0

    video_id = upload_video(youtube, video_path, args.title, args.desc, privacy=args.privacy)

    # Upload thumbnail if provided
    if args.thumbnail:
        thumb_path = Path(args.thumbnail)
        if thumb_path.exists():
            print(f"Uploading thumbnail: {thumb_path.name} ...")
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg"),
            ).execute()
            print("Thumbnail uploaded.")
        else:
            print(f"WARNING: thumbnail not found: {thumb_path}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
