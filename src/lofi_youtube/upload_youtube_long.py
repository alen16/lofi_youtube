#!/usr/bin/env python3
"""Upload a long-form YouTube video via Boring MCP (through mcporter).

Why this exists:
- scripts/upload_short.py posts to multiple platforms and assumes a Short.
- For long-form uploads we want YouTube only and a simple retry/backoff for 429.

This script:
1) Ensures mcporter server config for Boring exists.
2) Uploads local file -> GCS -> signed URL -> Boring rehost.
3) Publishes a YouTube post via boring_publish_post.

NOTE: This relies on Boring's YouTube integration; publish_post semantics are
controlled by Boring.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, Optional, Tuple

DEFAULT_MCPORTER_CONFIG = "/Users/allenwu/.openclaw/workspace/config/mcporter.json"
DEFAULT_SERVER_NAME = "boring"
DEFAULT_BORING_URL = "https://boring.aiagent-me.com/mcp/t/G3cehcQkaQa6aDVxcO8VyXIvxSRQ0rb_zZSQlXWsOcA/"



def run(cmd: list[str]) -> Tuple[int, str, str]:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return p.returncode, p.stdout, p.stderr


def mcporter_call(tool: str, args: Dict[str, Any], *, config_path: str, timeout_ms: int = 300000) -> Dict[str, Any]:
    cmd = [
        "mcporter",
        "--config",
        config_path,
        "call",
        tool,
        "--args",
        json.dumps(args),
        "--output",
        "json",
        "--timeout",
        str(timeout_ms),
    ]
    code, out, err = run(cmd)
    if code != 0:
        raise RuntimeError(f"mcporter call failed ({code}): {err.strip() or out.strip()}")
    return json.loads(out)


def ensure_server(*, config_path: str, server_name: str, boring_url: str) -> None:
    code, out, _ = run(["mcporter", "--config", config_path, "config", "get", server_name, "--json"])
    if code == 0 and out.strip():
        return
    code, out, err = run(["mcporter", "--config", config_path, "config", "add", server_name, boring_url])
    if code != 0:
        raise RuntimeError(f"Failed to add mcporter server '{server_name}': {err.strip() or out.strip()}")


def extract_url(res: Dict[str, Any]) -> Optional[str]:
    for k in ("url", "public_url", "file_url", "media_url"):
        if isinstance(res.get(k), str) and res[k].startswith("http"):
            return res[k]
    for k in ("data", "result"):
        v = res.get(k)
        if isinstance(v, dict):
            for kk in ("url", "public_url", "file_url", "media_url"):
                if isinstance(v.get(kk), str) and v[kk].startswith("http"):
                    return v[kk]
    return None


def upload_via_signed_url_then_boring(video_path: str, *, config_path: str) -> str:
    """Upload video to transfer.sh for a temp public URL, then have Boring rehost it for YouTube."""
    file_size_mb = os.path.getsize(video_path) / 1_048_576
    filename = os.path.basename(video_path)
    print(f"Uploading {video_path} ({file_size_mb:.0f} MB) to transfer.sh ...")

    # gofile.io: no auth, no size limit, returns direct download URL
    import requests as req_lib

    # Step 1: get the best available server
    srv_r = req_lib.get("https://api.gofile.io/servers", timeout=30)
    srv_r.raise_for_status()
    srv_data = srv_r.json()
    if srv_data.get("status") != "ok" or not srv_data["data"].get("servers"):
        raise RuntimeError(f"gofile.io /servers failed: {srv_data}")
    server = srv_data["data"]["servers"][0]["name"]

    # Step 2: upload the file
    print(f"Uploading to gofile.io server: {server}")
    with open(video_path, "rb") as vf:
        up_r = req_lib.post(
            f"https://{server}.gofile.io/uploadFile",
            files={"file": (filename, vf, "video/mp4")},
            timeout=1800,
        )
    up_r.raise_for_status()
    up_data = up_r.json()
    if up_data.get("status") != "ok":
        raise RuntimeError(f"gofile.io upload failed: {up_data}")

    # Direct download link
    temp_url = up_data["data"]["downloadPage"]
    # gofile.io returns a page URL; the direct file URL is in directLink (if public)
    direct = up_data["data"].get("directLink") or temp_url
    temp_url = direct
    if not temp_url.startswith("http"):
        raise RuntimeError(f"gofile.io did not return a URL: {up_data!r}")
    print(f"Temp URL: {temp_url}")

    # Have Boring download + rehost the video
    res = mcporter_call(
        "boring.boring_upload_from_url",
        {"url": temp_url, "filename": filename},
        config_path=config_path,
        timeout_ms=600000,
    )
    if not res.get("success"):
        raise RuntimeError(f"boring_upload_from_url failed: {res}")

    url = extract_url(res)
    if not url:
        raise RuntimeError(f"Rehost succeeded but URL missing in response: {res}")
    print(f"Media URL (boring-hosted): {url}")
    return url


def pick_youtube_account(accounts: list[dict]) -> dict:
    for a in accounts:
        if a.get("platform") == "youtube" and a.get("is_valid"):
            return a
    raise RuntimeError("Need a valid connected YouTube account in Boring")


def publish_youtube(account_id: str, text: str, media_url: str, *, config_path: str) -> Dict[str, Any]:
    return mcporter_call(
        "boring.boring_publish_post",
        {"account_id": account_id, "platform": "youtube", "text": text, "media_urls": [media_url]},
        config_path=config_path,
        timeout_ms=300000,
    )


def is_429(res: Dict[str, Any]) -> bool:
    s = json.dumps(res).lower()
    return "429" in s or "too many requests" in s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--config", default=DEFAULT_MCPORTER_CONFIG)
    ap.add_argument("--server", default=DEFAULT_SERVER_NAME)
    ap.add_argument("--boring-url", default=DEFAULT_BORING_URL)
    ap.add_argument("--title", required=True)
    ap.add_argument("--desc", default="#Lofi #Chill #Focus")
    ap.add_argument("--retries", type=int, default=5)
    ap.add_argument("--backoff", type=int, default=120)
    args = ap.parse_args()

    if not os.path.isfile(args.video):
        print(f"ERROR: video not found: {args.video}", file=sys.stderr)
        return 2

    ensure_server(config_path=args.config, server_name=args.server, boring_url=args.boring_url)

    accounts_res = mcporter_call("boring.boring_list_accounts", {}, config_path=args.config)
    if not accounts_res.get("success"):
        print(f"ERROR: boring_list_accounts failed: {accounts_res}", file=sys.stderr)
        return 3

    yt = pick_youtube_account(accounts_res.get("accounts") or [])

    print("Uploading video to Boring storage (via URL re-host) ...")
    media_url = upload_via_signed_url_then_boring(args.video, config_path=args.config)
    print(f"Media URL (boring-hosted): {media_url}")

    text = f"{args.title}\n\n{args.desc}"

    # Retry publish on 429
    wait = args.backoff
    last: Dict[str, Any] | None = None
    for attempt in range(1, args.retries + 1):
        print(f"Publishing to YouTube (attempt {attempt}/{args.retries})...")
        last = publish_youtube(yt["account_id"], text, media_url, config_path=args.config)
        if last.get("success") and not is_429(last):
            print(json.dumps(last, ensure_ascii=False)[:2000])
            return 0
        if not is_429(last):
            print("Publish failed (non-429):", json.dumps(last, ensure_ascii=False)[:2000])
            return 4
        print(f"Hit 429; sleeping {wait}s then retry...")
        time.sleep(wait)
        wait = min(wait * 2, 900)

    print("ERROR: still rate-limited after retries:", json.dumps(last or {}, ensure_ascii=False)[:2000], file=sys.stderr)
    return 5


if __name__ == "__main__":
    raise SystemExit(main())
