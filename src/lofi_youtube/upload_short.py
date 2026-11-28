#!/usr/bin/env python3
"""Upload a vertical short video via Boring MCP (through mcporter).

Uploads in order:
  1) YouTube Shorts (platform=youtube)
  2) TikTok (platform=tiktok)
  3) Instagram Reels (platform=instagram) — if account is connected

This script configures mcporter with the Boring MCP URL (idempotent), uploads
media (base64) to get a public URL, then publishes posts.

Notes:
- We base64-upload because the MCP server can't necessarily read local file paths.
- Instagram post_type isn't exposed in the MCP schema; we publish a video to
  instagram and retry if the response looks like a photo/image post.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from typing import Any, Dict, Optional, Tuple
import re
from paths import CONFIG_DIR

DEFAULT_MCPORTER_CONFIG = "/Users/allenwu/.openclaw/workspace/config/mcporter.json"
DEFAULT_SERVER_NAME = "boring"
DEFAULT_BORING_URL = "https://boring.aiagent-me.com/mcp/t/G3cehcQkaQa6aDVxcO8VyXIvxSRQ0rb_zZSQlXWsOcA/"


def run(cmd: list[str]) -> Tuple[int, str, str]:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return p.returncode, p.stdout, p.stderr


def mcporter_call(tool: str, args: Dict[str, Any], *, config_path: str, timeout_ms: int = 120000) -> Dict[str, Any]:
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
    # If server exists, do nothing.
    code, out, _ = run(["mcporter", "--config", config_path, "config", "get", server_name, "--json"])
    if code == 0 and out.strip():
        return
    code, out, err = run(["mcporter", "--config", config_path, "config", "add", server_name, boring_url])
    if code != 0:
        raise RuntimeError(f"Failed to add mcporter server '{server_name}': {err.strip() or out.strip()}")


def pick_account(accounts: list[dict], platform: str) -> Optional[dict]:
    for a in accounts:
        if a.get("platform") == platform and a.get("is_valid"):
            return a
    return None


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


def upload_file_base64_stream(video_path: str, *, config_path: str) -> str:
    """Upload base64 without hitting ARG_MAX.

    We stream file bytes -> base64 into mcporter stdin by using --args as stdin ("-").
    """

    prefix = "{\"base64_content\":\""
    suffix = "\",\"filename\":\"" + os.path.basename(video_path).replace("\"", "") + "\"}"

    cmd = [
        "mcporter",
        "--config",
        config_path,
        "call",
        "boring.boring_upload_file",
        "--output",
        "json",
        "--timeout",
        "300000",
        "--args",
        "-",
    ]

    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert p.stdin and p.stdout and p.stderr

    try:
        p.stdin.write(prefix)

        # stream base64 in chunks (multiple of 3 bytes helps alignment)
        with open(video_path, "rb") as f:
            while True:
                chunk = f.read(57 * 1024)
                if not chunk:
                    break
                p.stdin.write(base64.b64encode(chunk).decode("ascii"))

        p.stdin.write(suffix)
        p.stdin.close()

        out = p.stdout.read()
        err = p.stderr.read()
        code = p.wait()
        if code != 0:
            raise RuntimeError(f"mcporter upload failed ({code}): {err.strip() or out.strip()}")

        res = json.loads(out)
        if not res.get("success"):
            raise RuntimeError(f"boring_upload_file failed: {res}")

        url = extract_url(res)
        if not url:
            raise RuntimeError(f"Upload succeeded but URL missing in response: {res}")
        return url
    finally:
        try:
            if p.stdin and not p.stdin.closed:
                p.stdin.close()
        except Exception:
            pass


def publish_post(account_id: str, platform: str, text: str, media_url: str, *, config_path: str) -> Dict[str, Any]:
    return mcporter_call(
        "boring.boring_publish_post",
        {"account_id": account_id, "platform": platform, "text": text, "media_urls": [media_url]},
        config_path=config_path,
        timeout_ms=300000,
    )


def looks_like_photo_result(res: Dict[str, Any]) -> bool:
    s = json.dumps(res).lower()
    # If it mentions photo/image and does not mention video, assume wrong type.
    return ("photo" in s or "image" in s) and ("video" not in s)




def upload_via_signed_url_then_boring(video_path: str, *, config_path: str) -> str:
    """Work around argv/base64 limits by:
    1) uploading to GCS (bucket already used by this project)
    2) generating a 1h signed GET URL
    3) asking Boring to download+rehost via boring_upload_from_url

    Returns a boring-hosted public URL suitable for publish_post.
    """

    # Paths per project memory
    sa_key = str(CONFIG_DIR / "rd-generate-32723c15f767.json")
    bucket_obj = "gs://veo-videos-generate/videos/" + os.path.basename(video_path)

    # Upload to GCS
    code, out, err = run(["gsutil", "cp", video_path, bucket_obj])
    if code != 0:
        raise RuntimeError(f"gsutil cp failed: {err.strip() or out.strip()}")

    # Sign URL (1 hour)
    code, out, err = run(["gsutil", "signurl", "-d", "1h", "-m", "GET", sa_key, bucket_obj])
    if code != 0:
        raise RuntimeError(f"gsutil signurl failed: {err.strip() or out.strip()}")

    m = re.search(r"https://storage\.googleapis\.com/\S+", out)
    if not m:
        raise RuntimeError(f"Could not parse signed URL from gsutil output: {out}")
    signed_url = m.group(0)

    res = mcporter_call(
        "boring.boring_upload_from_url",
        {"url": signed_url, "filename": os.path.basename(video_path)},
        config_path=config_path,
        timeout_ms=300000,
    )
    if not res.get("success"):
        raise RuntimeError(f"boring_upload_from_url failed: {res}")

    url = extract_url(res)
    if not url:
        raise RuntimeError(f"Rehost succeeded but URL missing in response: {res}")
    return url


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--config", default=DEFAULT_MCPORTER_CONFIG)
    ap.add_argument("--server", default=DEFAULT_SERVER_NAME)
    ap.add_argument("--boring-url", default=DEFAULT_BORING_URL)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--title", default="Calm Focus Lofi")
    ap.add_argument("--desc", default="#Lofi #Chill #Focus")
    args = ap.parse_args()

    if not os.path.isfile(args.video):
        print(f"ERROR: video not found: {args.video}", file=sys.stderr)
        return 2

    ensure_server(config_path=args.config, server_name=args.server, boring_url=args.boring_url)

    accounts_res = mcporter_call("boring.boring_list_accounts", {}, config_path=args.config)
    if not accounts_res.get("success"):
        print(f"ERROR: boring_list_accounts failed: {accounts_res}", file=sys.stderr)
        return 3

    accounts = accounts_res.get("accounts") or []
    yt = pick_account(accounts, "youtube")
    tt = pick_account(accounts, "tiktok")
    ig = pick_account(accounts, "instagram")

    if not yt or not tt:
        print("ERROR: Need valid connected YouTube + TikTok accounts in Boring.")
        print(json.dumps(accounts_res, ensure_ascii=False, indent=2))
        return 4

    print("Uploading video to Boring storage (via URL re-host) ...")
    media_url = upload_via_signed_url_then_boring(args.video, config_path=args.config)
    print(f"Media URL (boring-hosted): {media_url}")

    if args.dry_run:
        print("DRY RUN: skipping publish.")
        return 0

    results: Dict[str, Any] = {}

    print("Publishing to YouTube (Short)...")
    yt_text = f"{args.title}\n\n{args.desc}"
    results["youtube"] = publish_post(yt["account_id"], "youtube", yt_text, media_url, config_path=args.config)

    print("Publishing to TikTok...")
    results["tiktok"] = publish_post(tt["account_id"], "tiktok", "#Lofi #Chill #Focus", media_url, config_path=args.config)

    if ig:
        print("Publishing to Instagram (Reels)...")
        last: Dict[str, Any] | None = None
        for attempt in range(1, 4):
            last = publish_post(ig["account_id"], "instagram", "#Lofi #Chill #Focus", media_url, config_path=args.config)
            if not looks_like_photo_result(last):
                break
            print(f"Instagram looked like photo; retrying ({attempt}/3)...")
        results["instagram"] = last
    else:
        results["instagram"] = {"success": False, "error": "No Instagram account connected in Boring"}

    def best_url(r: Dict[str, Any]) -> Optional[str]:
        return extract_url(r)

    print("\n=== URLs (best-effort) ===")
    for k in ("youtube", "tiktok", "instagram"):
        r = results.get(k) or {}
        print(f"{k}: {best_url(r) or 'N/A'}")

    # Also print full JSON (trimmed) for debugging.
    print("\n=== Raw results (trimmed) ===")
    for k in ("youtube", "tiktok", "instagram"):
        r = results.get(k)
        print(f"{k}: {json.dumps(r, ensure_ascii=False)[:1200]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
