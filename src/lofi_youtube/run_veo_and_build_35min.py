#!/usr/bin/env python3
"""End-to-end: generate Veo clip -> download -> loop to match music -> output final mp4.

This script:
1) Calls generate_veo_video.py to produce a new 8s clip on Vertex AI.
2) Uses gsutil to download the resulting GCS video URI.
3) Builds a looped video matching the music duration (and muxes audio) using build_video_to_match_audio.py.

Usage:
  python3 src/lofi_youtube/run_veo_and_build_35min.py \
    --prompt-file resources/prompts/veo_cozy_tokyo_bedroom.txt \
    --project rd-generate \
    --location us-central1 \
    --model veo-3.1-generate-preview \
    --output-gcs-uri gs://veo-videos-generate/videos/ \
    --music resources/music/fsm-team-escp-jazz-hop-vol-1.mp3 \
    --out output/final_35m51s.mp4

Safety:
- This will start a paid Vertex AI generation job.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys


def run(cmd: list[str]) -> str:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"Command failed ({p.returncode}): {' '.join(cmd)}\n{p.stdout}")
    return p.stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt-file", required=True)
    ap.add_argument("--keyfile", default=None, help="Service account JSON path (default: ADC)")
    ap.add_argument("--project", default="project-244e7cbb-3c3c-4c56-80a")
    ap.add_argument("--location", default="us-central1")
    ap.add_argument("--model", default="veo-3.1-generate-preview")
    ap.add_argument("--output-gcs-uri", required=True)
    ap.add_argument("--music", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--xfade", type=float, default=1.5)
    ap.add_argument("--loop-segment", default="output/loop-segment.mp4")
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.abspath(os.path.join(here, "..", ".."))  # repo root

    os.makedirs(os.path.join(root, "output"), exist_ok=True)

    # 1) Generate video
    gen_script = os.path.join(here, "generate_veo_video.py")
    out = run([
        sys.executable,
        gen_script,
        "--prompt-file",
        os.path.join(root, args.prompt_file) if not os.path.isabs(args.prompt_file) else args.prompt_file,
        *(["--keyfile", args.keyfile] if args.keyfile else []),
        "--project",
        args.project,
        "--location",
        args.location,
        "--model",
        args.model,
        "--duration",
        "8",
        "--output-gcs-uri",
        args.output_gcs_uri,
    ])

    # last line should be the uri
    video_uri = out.strip().splitlines()[-1].strip()
    if not video_uri.startswith("gs://"):
        raise RuntimeError(f"Could not parse video uri from output. Got: {video_uri}")

    print(f"Downloading generated video: {video_uri}")
    source_mp4 = os.path.join(root, "output", "source.mp4")
    run(["gsutil", "cp", video_uri, source_mp4])

    # 2) Make loop segment (use full clip length, but ensure no audio)
    make_seg = os.path.join(here, "make_loop_segment.py")
    run([
        sys.executable,
        make_seg,
        "--in",
        source_mp4,
        "--out",
        os.path.join(root, args.loop_segment),
        "--start",
        "0",
        "--duration",
        "8",
    ])

    # 3) Build final length to match music
    build = os.path.join(here, "build_video_to_match_audio.py")
    run([
        sys.executable,
        build,
        "--video",
        os.path.join(root, args.loop_segment),
        "--audio",
        os.path.abspath(os.path.join(root, args.music)) if not os.path.isabs(args.music) else args.music,
        "--out",
        os.path.abspath(os.path.join(root, args.out)) if not os.path.isabs(args.out) else args.out,
        "--xfade",
        str(args.xfade),
    ])

    print(f"✅ Done: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
