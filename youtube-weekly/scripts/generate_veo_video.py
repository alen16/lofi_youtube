#!/usr/bin/env python3
"""Generate a short Veo 3.1 video on Vertex AI and write the result to GCS.

This uses google-genai's Vertex mode:
  client = genai.Client(vertexai=True, project=..., location=..., credentials=...)

Usage:
  python3 scripts/generate_veo_video.py \
    --prompt-file prompts/veo_cozy_tokyo_bedroom.txt \
    --keyfile ../config/rd-generate-32723c15f767.json \
    --project rd-generate \
    --location us-central1 \
    --model veo-3.1-generate-preview \
    --duration 8 \
    --output-gcs-uri gs://veo-videos-generate/videos/

Outputs:
- Prints the resulting video GCS URI (e.g. gs://.../123/...mp4)

NOTE:
- Veo generation can cost money and take time.
"""

from __future__ import annotations

import argparse
import time

from google import genai
from google.oauth2 import service_account
from google.genai.types import GenerateVideosConfig


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", help="Prompt string (overrides --prompt-file)")
    ap.add_argument("--prompt-file", help="Path to a text file with the prompt")
    ap.add_argument("--keyfile", required=True, help="Service account JSON path")
    ap.add_argument("--project", required=True)
    ap.add_argument("--location", required=True)
    ap.add_argument("--model", default="veo-3.1-generate-preview")
    ap.add_argument("--duration", type=int, default=8)
    ap.add_argument("--output-gcs-uri", required=True, help="Must end with /, e.g. gs://bucket/prefix/")
    ap.add_argument("--poll-seconds", type=int, default=5)
    args = ap.parse_args()

    if not args.prompt and not args.prompt_file:
        raise SystemExit("Provide --prompt or --prompt-file")

    prompt = args.prompt
    if args.prompt_file:
        with open(args.prompt_file, "r", encoding="utf-8") as f:
            prompt = f.read().strip()

    if not prompt:
        raise SystemExit("Prompt is empty")

    if not args.output_gcs_uri.endswith("/"):
        raise SystemExit("--output-gcs-uri must end with '/' (e.g. gs://bucket/prefix/)")

    creds = service_account.Credentials.from_service_account_file(
        args.keyfile,
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )

    client = genai.Client(
        vertexai=True,
        project=args.project,
        location=args.location,
        credentials=creds,
    )

    print("⏳ Submitting Veo job...")
    op = client.models.generate_videos(
        model=args.model,
        prompt=prompt,
        config=GenerateVideosConfig(
            aspect_ratio="16:9",
            duration_seconds=args.duration,
            output_gcs_uri=args.output_gcs_uri,
        ),
    )

    print("⏳ Waiting for render...")
    while not op.done:
        time.sleep(args.poll_seconds)
        op = client.operations.get(op)

    result = op.result
    video_uri = result.generated_videos[0].video.uri
    print("✅ Video written to:", video_uri)
    print(video_uri)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
