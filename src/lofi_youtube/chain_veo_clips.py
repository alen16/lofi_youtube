#!/usr/bin/env python3
"""Chain Veo 3.1 image-to-video generations into one long continuous sequence.

Each shot's prompt is generated using the previous clip's last frame as the
starting image, so the same subjects/setting carry through across clips.
Progress is logged line-by-line to <out-dir>/chain.log so it can be tailed
or watched. Safe to re-run: already-generated clips are skipped.

Usage:
  python3 src/lofi_youtube/chain_veo_clips.py \
    --shots output/peace_in_the_garden/shots.json \
    --start-video output/peace_in_the_garden/clip3_family.mp4 \
    --out-dir output/peace_in_the_garden \
    # Uses ADC on the LLC project by default (--keyfile/--project/--location optional)
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

STYLE_SUFFIX = (
    " Candid documentary-style footage, shot on a mirrorless camera with a 35mm lens, "
    "natural available light, continuing directly from the previous shot with the same "
    "woman, her husband, and their two children (young girl in a yellow dress, young boy "
    "in a green shirt), same wardrobe and garden setting throughout. Genuine unposed "
    "expressions, visible skin texture, natural imperfect features, no makeup filter, "
    "casual everyday clothing. Handheld camera drift, shallow depth of field, warm "
    "natural color grading, lush greenery and flowers, realistic human proportions and "
    "movement, no text overlays, 16:9."
)

NEGATIVE_PROMPT = (
    "cgi, 3d render, plastic skin, airbrushed, glossy skin, doll-like, video game "
    "character, mannequin, overly symmetrical face, glamour model, beauty filter, "
    "studio lighting, artificial"
)

SEED = 42


def log(log_path: Path, msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def extract_last_frame(video_path: Path, out_jpg: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-sseof", "-0.2", "-i", str(video_path),
         "-vframes", "1", "-q:v", "2", str(out_jpg)],
        check=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", required=True, help="JSON file: list of {id, section, action}")
    ap.add_argument("--start-video", required=True, help="Existing clip whose last frame seeds shot list[0]")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--keyfile", default=None, help="Service account JSON path (default: ADC)")
    ap.add_argument("--project", default="project-244e7cbb-3c3c-4c56-80a")
    ap.add_argument("--location", default="us-central1")
    ap.add_argument("--model", default="veo-3.1-generate-001")
    ap.add_argument("--duration", type=int, default=8)
    ap.add_argument("--poll-seconds", type=int, default=10)
    ap.add_argument("--max-retries", type=int, default=2)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    frames_dir = out_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "chain.log"

    shots = json.loads(Path(args.shots).read_text())
    script_dir = Path(__file__).resolve().parent
    i2v_script = script_dir / "generate_veo_image_to_video.py"

    prev_video = Path(args.start_video).resolve()
    log(log_path, f"Starting chain of {len(shots)} shots from {prev_video.name}")

    for shot in shots:
        sid = shot["id"]
        clip_path = out_dir / f"clip{sid}.mp4"
        frame_path = frames_dir / f"seed_{sid}.jpg"

        if clip_path.exists():
            log(log_path, f"shot {sid}: already exists, skipping")
            prev_video = clip_path
            continue

        extract_last_frame(prev_video, frame_path)

        prompt = shot["action"] + STYLE_SUFFIX
        prompt_file = frames_dir / f"prompt_{sid}.txt"
        prompt_file.write_text(prompt, encoding="utf-8")

        log(log_path, f"shot {sid} ({shot['section']}): generating -> {clip_path.name}")

        attempt = 0
        while True:
            attempt += 1
            result = subprocess.run(
                [sys.executable, str(i2v_script),
                 "--image", str(frame_path),
                 "--prompt-file", str(prompt_file),
                 *(["--keyfile", args.keyfile] if args.keyfile else []),
                 "--project", args.project,
                 "--location", args.location,
                 "--model", args.model,
                 "--duration", str(args.duration),
                 "--negative-prompt", NEGATIVE_PROMPT,
                 "--seed", str(SEED),
                 "--out", str(clip_path),
                 "--poll-seconds", str(args.poll_seconds)],
                capture_output=True, text=True,
            )
            if result.returncode == 0 and clip_path.exists():
                break
            log(log_path, f"shot {sid}: attempt {attempt} FAILED: {result.stderr.strip()[-500:]}")
            if attempt >= args.max_retries:
                log(log_path, f"shot {sid}: giving up after {attempt} attempts. STOPPING CHAIN.")
                log(log_path, "CHAIN_ERROR")
                return 1
            time.sleep(15)

        log(log_path, f"shot {sid}: done")
        prev_video = clip_path

    log(log_path, "CHAIN_DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
