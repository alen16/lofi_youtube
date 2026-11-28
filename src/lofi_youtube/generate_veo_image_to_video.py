#!/usr/bin/env python3
"""Generate a Veo 3.1 video from an input image on Vertex AI, writing the result to GCS.

Usage:
  python3 src/lofi_youtube/generate_veo_image_to_video.py \
    --image resources/image/La_Jolla.jpeg \
    --prompt-file resources/prompts/veo_la_jolla_ocean_static_v1.txt \
    --project rd-generate \
    --location us-central1 \
    --output-gcs-uri gs://veo-videos-generate/videos/

Outputs:
- Prints the resulting video GCS URI (e.g. gs://.../123/...mp4)
"""

from __future__ import annotations

import argparse
import base64
import mimetypes
import time
from pathlib import Path

from google import genai
import google.auth
from google.oauth2 import service_account
from google.genai import types


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True, help="Path to input image file")
    ap.add_argument("--prompt", help="Prompt string (overrides --prompt-file)")
    ap.add_argument("--prompt-file", help="Path to a text file with the prompt")
    ap.add_argument("--keyfile", default=None, help="Service account JSON path (default: ADC)")
    ap.add_argument("--project", default="project-244e7cbb-3c3c-4c56-80a")
    ap.add_argument("--location", default="us-central1")
    ap.add_argument("--model", default="veo-3.1-generate-preview")
    ap.add_argument("--duration", type=int, default=8)
    ap.add_argument("--output-gcs-uri", default=None, help="Optional GCS URI (gs://bucket/prefix/). If omitted, video is saved locally via --out.")
    ap.add_argument("--out", default=None, help="Local path to write the video (used when --output-gcs-uri is not set).")
    ap.add_argument("--negative-prompt", default=None, help="Elements to steer away from (e.g. 'cgi, plastic skin, doll-like').")
    ap.add_argument("--seed", type=int, default=None, help="Seed for reproducible/variant generation.")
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

    if args.output_gcs_uri and not args.output_gcs_uri.endswith("/"):
        raise SystemExit("--output-gcs-uri must end with '/' (e.g. gs://bucket/prefix/)")

    if not args.output_gcs_uri and not args.out:
        raise SystemExit("Provide --out (local path) or --output-gcs-uri (GCS bucket).")

    image_path = Path(args.image)
    if not image_path.exists():
        raise SystemExit(f"Image file not found: {args.image}")

    mime_type, _ = mimetypes.guess_type(str(image_path))
    if not mime_type:
        mime_type = "image/jpeg"

    image_bytes = image_path.read_bytes()
    image_b64 = base64.b64encode(image_bytes).decode("utf-8")

    # ADC by default (LLC project); --keyfile only as an explicit override
    if args.keyfile:
        creds = service_account.Credentials.from_service_account_file(
            args.keyfile,
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
    else:
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])

    client = genai.Client(
        vertexai=True,
        project=args.project,
        location=args.location,
        credentials=creds,
    )

    image_obj = types.Image(
        image_bytes=image_bytes,
        mime_type=mime_type,
    )

    cfg = types.GenerateVideosConfig(aspect_ratio="16:9", duration_seconds=args.duration)
    if args.output_gcs_uri:
        cfg.output_gcs_uri = args.output_gcs_uri
    if args.negative_prompt:
        cfg.negative_prompt = args.negative_prompt
    if args.seed is not None:
        cfg.seed = args.seed

    print(f"⏳ Submitting Veo image-to-video job (image: {image_path.name})...")
    op = client.models.generate_videos(
        model=args.model,
        prompt=prompt,
        image=image_obj,
        config=cfg,
    )

    print("⏳ Waiting for render...")
    while not op.done:
        time.sleep(args.poll_seconds)
        op = client.operations.get(op)

    if op.error:
        raise SystemExit(f"Veo generation failed: {op.error}")

    result = op.result
    if not result or not result.generated_videos:
        raise SystemExit("Veo returned no videos and no error — check project quota/permissions.")

    video = result.generated_videos[0].video

    if args.output_gcs_uri:
        video_uri = video.uri
        print("✅ Video written to:", video_uri)
        print(video_uri)
    else:
        import os
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "wb") as f:
            f.write(video.video_bytes)
        print("✅ Video saved to:", args.out)
        print(args.out)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
