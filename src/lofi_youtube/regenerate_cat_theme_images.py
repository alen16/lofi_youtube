#!/usr/bin/env python3
"""Regenerate the 7 user-curated theme images by inserting the owner's cat
via Gemini image editing on Vertex AI (scene + cat photo as reference images).

Each existing scene is kept as the base; the model is instructed to leave it
unchanged except for adding the cat (or swapping an existing cat in
--mask-mode foreground). Imagen edit_image isn't available on the LLC project.

Usage (from the repo root):
  python3 src/lofi_youtube/regenerate_cat_theme_images.py
  python3 src/lofi_youtube/regenerate_cat_theme_images.py --theme 3   # theme_03 only
  python3 src/lofi_youtube/regenerate_cat_theme_images.py --dry-run
"""

from __future__ import annotations

import argparse
import io
import os
import sys
from pathlib import Path

from PIL import Image

from vertex_common import IMAGE_MODELS, generate_image

# ---------------------------------------------------------------------------
# Paths (from paths.py; works regardless of CWD)
# ---------------------------------------------------------------------------
from paths import IMAGE_DIR

CAT_IMAGE  = IMAGE_DIR / "cat" / "FA557961-8A9E-4151-BBFE-FC59D81924B9.jpg"
THEME_DIR  = IMAGE_DIR / "theme_images"

UPSCALE_W, UPSCALE_H = 3840, 2160   # final 4K output
EDIT_W,    EDIT_H    = 1536,  864   # resize scene before sending to API (16:9)

# Cat description used in every prompt
CAT_DESC = (
    "a cream and peach-colored fluffy short-haired cat with warm amber-golden eyes, "
    "round face, and a soft gentle expression"
)

THEMES = [
    {
        "num": 1,
        "file": "theme_01_tropical_bedroom.png",
        "prompt": (
            f"{CAT_DESC} is lounging on the warm wooden floor in the foreground "
            "of the cozy tropical bedroom, relaxed and comfortable"
        ),
    },
    {
        "num": 2,
        "file": "theme_02_hifi_living_room.png",
        "prompt": (
            f"{CAT_DESC} is sitting on the carpet in the center foreground "
            "of the warm hi-fi living room, looking calm and at home"
        ),
    },
    {
        "num": 3,
        "file": "theme_03_ocean_view_bedroom.png",
        "prompt": (
            f"{CAT_DESC} is sitting on the minimalist bed, gazing peacefully "
            "through the huge floor-to-ceiling window at the dramatic stormy ocean"
        ),
    },
    {
        "num": 4,
        "file": "theme_04_modern_lounge.png",
        "prompt": (
            f"{CAT_DESC} is curled up on the warm sofa, "
            "bathed in the orange ambient glow of the modern lounge"
        ),
    },
    {
        "num": 5,
        "file": "theme_05_rainy_gaming_room.png",
        "prompt": (
            f"{CAT_DESC} is sitting on the gaming desk near the keyboard, "
            "lit by the cyan monitor glow in the dark rainy gaming room"
        ),
    },
    {
        "num": 6,
        "file": "theme_06_city_night_study.png",
        "prompt": (
            f"{CAT_DESC} is curled up on the cozy reading sofa under the warm "
            "arc lamp in the library, with the glowing city skyline visible behind"
        ),
    },
    {
        "num": 7,
        "file": "theme_07_penthouse_skyline.png",
        "prompt": (
            f"{CAT_DESC} is sitting on the balcony furniture, looking out at "
            "the glittering city skyline at night from the penthouse"
        ),
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def pil_to_bytes(img: Image.Image, mime: str = "image/png") -> bytes:
    fmt = "JPEG" if mime == "image/jpeg" else "PNG"
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def process_theme(
    theme: dict,
    cat_img: Image.Image,
    *,
    dry_run: bool,
    use_backup: bool = False,
    mask_mode: str = "background",
) -> None:
    path   = THEME_DIR / theme["file"]
    backup = path.with_name(path.stem + ".bak.png")

    # Decide which file to use as the input scene
    if use_backup:
        src = backup if backup.exists() else path
        print(f"\n  Theme {theme['num']}/7: {theme['file']} (from {'backup' if src == backup else 'current'})")
    else:
        src = path
        print(f"\n  Theme {theme['num']}/7: {theme['file']}")

    print(f"  Mask   : {mask_mode}")
    print(f"  Prompt : {theme['prompt'][:100]}...")

    if dry_run:
        print("  [dry-run] Skipping API call.")
        return

    if not src.exists():
        print(f"  WARNING: source image not found: {src}")
        return

    # Load + resize scene image for the edit API
    scene_img = Image.open(src).convert("RGB")
    scene_resized = scene_img.resize((EDIT_W, EDIT_H), Image.LANCZOS)

    placement = (
        "Add the cat into an empty, natural spot in the scene."
        if mask_mode == "background"
        else "Replace any existing cat or animal in the scene with this cat."
    )
    prompt = (
        "Image 1 is a scene; image 2 is a photo of a specific cat. "
        f"Edit image 1: {theme['prompt']}. The cat must look exactly like the cat in image 2 "
        f"({CAT_DESC}). {placement} Keep everything else in image 1 unchanged — same "
        "composition, lighting, colors and style. Photorealistic, 16:9."
    )

    try:
        result_img, model = generate_image(
            prompt,
            aspect_ratio="16:9",
            image_size="4K",
            reference_images=[scene_resized, cat_img],
        )
    except Exception as exc:
        print(f"  ERROR generating edited image: {exc}")
        return

    print(f"  Model  : {model}")
    result_img   = result_img.convert("RGB")
    native_size  = result_img.size

    # Upscale to 4K with Lanczos
    result_4k = result_img.resize((UPSCALE_W, UPSCALE_H), Image.LANCZOS)

    # Back up the original once (idempotent)
    backup = path.with_name(path.stem + ".bak.png")
    if not backup.exists():
        scene_img.save(str(backup), format="PNG", compress_level=1)
        print(f"  Backed up original → {backup.name}")

    result_4k.save(str(path), format="PNG", compress_level=1)
    size_kb = path.stat().st_size / 1024
    print(
        f"  Saved  {path.name}  "
        f"(native {native_size[0]}×{native_size[1]} → 4K {UPSCALE_W}×{UPSCALE_H}, "
        f"{size_kb:.0f} KB)"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Regenerate theme images with the owner's cat.")
    ap.add_argument("--theme", type=int, default=None,
                    help="Only regenerate a specific theme number (1–7)")
    ap.add_argument("--use-backup", action="store_true",
                    help="Use the .bak.png original as the input scene instead of the current file")
    ap.add_argument("--mask-mode", default="background",
                    choices=["background", "foreground"],
                    help="Auto-mask mode: 'background' inserts cat into empty areas; "
                         "'foreground' replaces existing foreground subject (e.g. swap a generic cat)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print plan without calling the API")
    args = ap.parse_args()

    # Validate paths
    if not CAT_IMAGE.exists():
        print(f"ERROR: cat image not found: {CAT_IMAGE}", file=sys.stderr)
        return 1
    if not THEME_DIR.exists():
        print(f"ERROR: theme_images dir not found: {THEME_DIR}", file=sys.stderr)
        return 1

    themes = THEMES
    if args.theme is not None:
        themes = [t for t in THEMES if t["num"] == args.theme]
        if not themes:
            print(f"ERROR: no theme with number {args.theme}", file=sys.stderr)
            return 1

    print(f"Cat image  : {CAT_IMAGE}")
    print(f"Theme dir  : {THEME_DIR}")
    print(f"Edit models: {[m for m, _ in IMAGE_MODELS]}")
    print(f"Themes     : {[t['file'] for t in themes]}")
    print(f"Dry run    : {args.dry_run}")

    # Load cat reference bytes once
    cat_img = Image.open(CAT_IMAGE).convert("RGB")
    cat_img.thumbnail((1024, 1024), Image.LANCZOS)
    print(f"\nCat reference loaded ({cat_img.size[0]}×{cat_img.size[1]})")

    print(f"\nProcessing {len(themes)} theme(s)...")
    for theme in themes:
        process_theme(
            theme, cat_img,
            dry_run=args.dry_run,
            use_backup=args.use_backup,
            mask_mode=args.mask_mode,
        )

    print("\nDone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
