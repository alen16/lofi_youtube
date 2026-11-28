#!/usr/bin/env python3
"""Generate a static 4K scene image with Gemini image models on Vertex AI.

(Kept the generate_imagen.py name so existing callers keep working; Imagen is
not available on the LLC project — see vertex_common.py.)

Usage (from the repo root):
  python3 src/lofi_youtube/generate_imagen.py \
    --prompt "A modern cozy cabin in the Yosemite mountains at golden hour" \
    --out output/scene.png
  python3 src/lofi_youtube/generate_imagen.py --prompt-file resources/prompts/imagen_daily_mon.txt --out output/scene.png
"""

from __future__ import annotations

import argparse
import os

from PIL import Image

from vertex_common import generate_image

# Final size — 4K UHD for 16:9
UPSCALE_W = 3840
UPSCALE_H = 2160


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--prompt', default=None)
    ap.add_argument('--prompt-file', default=None)
    ap.add_argument('--out', required=True, help='Output PNG path')
    ap.add_argument('--aspect-ratio', default='16:9')
    args = ap.parse_args()

    if not args.prompt and not args.prompt_file:
        raise SystemExit('Provide --prompt or --prompt-file')

    prompt = args.prompt
    if args.prompt_file:
        with open(args.prompt_file, encoding='utf-8') as f:
            prompt = f.read().strip()
    if not prompt:
        raise SystemExit('Prompt is empty')

    print('⏳ Generating image...')
    img, model = generate_image(prompt, aspect_ratio=args.aspect_ratio, image_size='4K')
    orig_size = img.size
    print(f'🔍 {model} native resolution: {orig_size[0]}×{orig_size[1]}')

    # Normalize to exact 4K (fallback models return ~1K, Pro returns ~4K)
    if img.size != (UPSCALE_W, UPSCALE_H):
        img = img.convert('RGB').resize((UPSCALE_W, UPSCALE_H), Image.LANCZOS)
        print(f'⬆️  Resized to: {UPSCALE_W}×{UPSCALE_H}')

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    img.save(args.out, format='PNG', compress_level=1)
    size_kb = os.path.getsize(args.out) / 1024
    print(f'✅ Image saved: {args.out} ({size_kb:.0f} KB)')
    print(args.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
