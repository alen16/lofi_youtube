#!/usr/bin/env python3
"""Generate a YouTube thumbnail from a scene image, logo, and title text.

Produces a 1280x720 JPEG with:
  - Scene image as background (center-cropped to 16:9)
  - Semi-transparent dark gradient at the bottom for text contrast
  - Title text (large, bold, white with drop shadow)
  - Logo overlaid in the bottom-right corner

Usage (from the repo root):
  python3 src/lofi_youtube/generate_thumbnail.py \
    --bg output/2026-05-03/source.png \
    --logo resources/image/icon/icon.png \
    --title "LOFI BEATS" \
    --out output/2026-05-03/thumbnail.jpg

  # Custom logo size and position
  python3 src/lofi_youtube/generate_thumbnail.py \
    --bg output/2026-05-03/source.png \
    --logo resources/image/icon/icon.png \
    --title "DEEP FOCUS LOFI" \
    --logo-size 140 \
    --out output/2026-05-03/thumbnail.jpg
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

THUMB_W, THUMB_H = 1280, 720

# Font search order — first match wins
FONT_CANDIDATES = [
    "/Library/Fonts/Impact.ttf",
    "/System/Library/Fonts/Supplemental/Impact.ttf",
    "/Library/Fonts/Arial Black.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def find_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default()


def center_crop(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Resize then center-crop to exact target dimensions."""
    src_w, src_h = img.size
    scale = max(target_w / src_w, target_h / src_h)
    new_w, new_h = int(src_w * scale), int(src_h * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))


def add_gradient_overlay(img: Image.Image, height: int = 280, opacity: int = 180) -> Image.Image:
    """Add a dark gradient from transparent (top) to semi-opaque (bottom)."""
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for i in range(height):
        alpha = int(opacity * (i / height))
        y = img.height - height + i
        draw.line([(0, y), (img.width, y)], fill=(0, 0, 0, alpha))
    return Image.alpha_composite(img.convert("RGBA"), overlay)


def text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> int:
    if hasattr(draw, "textbbox"):
        bbox = draw.textbbox((0, 0), text, font=font)
        return bbox[2] - bbox[0]
    return font.getsize(text)[0]


def text_height(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> int:
    if hasattr(draw, "textbbox"):
        bbox = draw.textbbox((0, 0), text, font=font)
        return bbox[3] - bbox[1]
    return font.getsize(text)[1]


def fit_font(draw: ImageDraw.ImageDraw, text: str, max_size: int, max_width: int) -> ImageFont.FreeTypeFont:
    """Shrink font size until text fits within max_width."""
    for size in range(max_size, 20, -4):
        font = find_font(size)
        if text_width(draw, text, font) <= max_width:
            return font
    return find_font(20)


def draw_text_with_shadow(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    center_x: int,
    center_y: int,
    text_color: tuple = (255, 255, 255, 255),
    shadow_color: tuple = (0, 0, 0, 220),
    shadow_offset: int = 4,
) -> None:
    tw = text_width(draw, text, font)
    th = text_height(draw, text, font)
    x = center_x - tw // 2
    y = center_y - th // 2
    draw.text((x + shadow_offset, y + shadow_offset), text, font=font, fill=shadow_color)
    draw.text((x, y), text, font=font, fill=text_color)


def paste_logo(
    canvas: Image.Image,
    logo_path: Path,
    size: int,
    margin: int = 30,
) -> Image.Image:
    """Resize logo and paste it in the bottom-right corner."""
    logo = Image.open(logo_path).convert("RGBA")

    # Fit logo into a square of `size` pixels, preserving aspect ratio
    logo.thumbnail((size, size), Image.LANCZOS)

    # If logo has no real alpha (fully opaque), just paste directly
    lw, lh = logo.size
    x = canvas.width - lw - margin
    y = canvas.height - lh - margin

    canvas.paste(logo, (x, y), mask=logo.split()[3] if logo.mode == "RGBA" else None)
    return canvas


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate a YouTube thumbnail.")
    ap.add_argument("--bg", required=True, help="Background scene image (PNG/JPEG)")
    ap.add_argument("--logo", required=True, help="Logo/icon image (PNG)")
    ap.add_argument("--title", required=True, help="Title text to overlay")
    ap.add_argument("--out", required=True, help="Output path (e.g. output/2026-05-03/thumbnail.jpg)")
    ap.add_argument("--logo-size", type=int, default=120, help="Logo size in pixels (default: 120)")
    ap.add_argument("--font-size", type=int, default=100, help="Title font size (default: 100)")
    args = ap.parse_args()

    bg_path = Path(args.bg)
    logo_path = Path(args.logo)
    out_path = Path(args.out)

    if not bg_path.exists():
        print(f"ERROR: background image not found: {bg_path}")
        return 1
    if not logo_path.exists():
        print(f"ERROR: logo not found: {logo_path}")
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)

    # 1. Load and crop background to 1280x720
    bg = Image.open(bg_path).convert("RGB")
    bg = center_crop(bg, THUMB_W, THUMB_H)

    # 2. Add dark gradient at bottom for text contrast
    canvas = add_gradient_overlay(bg, height=300, opacity=190)

    # 3. Draw title text — auto-fit to image width, centered
    draw = ImageDraw.Draw(canvas)
    title_text = args.title.upper()
    max_text_w = THUMB_W - 120  # 60px padding each side
    font = fit_font(draw, title_text, args.font_size, max_text_w)
    draw_text_with_shadow(
        draw,
        title_text,
        font,
        center_x=THUMB_W // 2,
        center_y=THUMB_H // 2,
        shadow_offset=5,
    )

    # 4. Overlay logo bottom-right
    canvas = paste_logo(canvas, logo_path, size=args.logo_size, margin=28)

    # 5. Save as JPEG (YouTube thumbnail format)
    canvas.convert("RGB").save(out_path, "JPEG", quality=95)
    print(f"Thumbnail saved: {out_path}  ({out_path.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
