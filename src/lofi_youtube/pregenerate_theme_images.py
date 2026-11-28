#!/usr/bin/env python3
"""Pre-generate Imagen 4 scene images for all 7 themes.

Each theme has 4 prompt style variants (photorealistic, oil painting,
watercolor, Studio Ghibli anime). This script generates one image per
theme per style, saving to:

  output/theme_images/<theme_id>_style<N>.png   (N = 0..3)

The daily pipeline rotates through styles by ISO week number so each
week's video looks visually different even for the same weekday theme.

Usage (from the repo root):
  python3 src/lofi_youtube/pregenerate_theme_images.py              # all themes, all styles
  python3 src/lofi_youtube/pregenerate_theme_images.py --force      # regenerate all
  python3 src/lofi_youtube/pregenerate_theme_images.py --theme rainy_coffee_shop
  python3 src/lofi_youtube/pregenerate_theme_images.py --style 2    # watercolor only
  python3 src/lofi_youtube/pregenerate_theme_images.py --theme ocean_cabin_dawn --style 0
  python3 src/lofi_youtube/pregenerate_theme_images.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from paths import OUTPUT_DIR as _OUT, SRC_DIR as SCRIPT_DIR, THEMES_FILE
OUTPUT_DIR  = _OUT / "theme_images"

STYLE_NAMES = ["photorealistic", "oil_painting", "watercolor", "ghibli_anime"]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger(__name__)

os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")


def generate_image(prompt: str, out_path: Path, dry_run: bool) -> bool:
    gen_script = SCRIPT_DIR / "generate_imagen.py"
    if not gen_script.exists():
        log.error("generate_imagen.py not found: %s", gen_script)
        return False

    if dry_run:
        log.info("  [dry-run] → %s", out_path.name)
        return True

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, str(gen_script),
        "--prompt", prompt,
        "--out", str(out_path),
        "--aspect-ratio", "16:9",
    ]
    log.info("  Generating → %s", out_path.name)
    result = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in (result.stdout or "").strip().splitlines():
        log.info("    %s", line)
    if result.returncode != 0:
        log.error("  Failed (exit %d)", result.returncode)
        return False
    log.info("  Saved: %.0f KB", out_path.stat().st_size / 1024)
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Pre-generate Imagen 4 images for all theme styles.")
    ap.add_argument("--theme", default=None, metavar="THEME_ID",
                    help="Generate only this theme (e.g. rainy_coffee_shop)")
    ap.add_argument("--style", type=int, default=None, metavar="N",
                    help="Generate only style index N (0=photorealistic 1=oil 2=watercolor 3=ghibli)")
    ap.add_argument("--force", action="store_true",
                    help="Regenerate even if image already exists")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would run without calling the API")
    args = ap.parse_args()

    themes: list[dict] = json.loads(THEMES_FILE.read_text(encoding="utf-8"))

    if args.theme:
        themes = [t for t in themes if t["id"] == args.theme]
        if not themes:
            log.error("Theme '%s' not found. Available: %s",
                      args.theme, ", ".join(t["id"] for t in json.loads(THEMES_FILE.read_text())))
            return 1

    style_filter = args.style  # None means all styles

    log.info("=" * 60)
    log.info("Pre-generating theme images")
    log.info("Themes: %s", ", ".join(t["id"] for t in themes))
    log.info("Styles: %s", STYLE_NAMES[style_filter] if style_filter is not None else "all 4")
    log.info("Output: %s", OUTPUT_DIR)
    log.info("=" * 60)

    ok = skipped = failed = 0

    for theme in themes:
        tid    = theme["id"]
        name   = theme["name"]
        prompts = theme.get("prompts") or [theme.get("prompt", "")]

        log.info("")
        log.info("Theme: %s  (%s)  — %d style(s)", name, tid, len(prompts))

        for i, prompt in enumerate(prompts):
            if style_filter is not None and i != style_filter:
                continue

            style_name = STYLE_NAMES[i] if i < len(STYLE_NAMES) else f"style{i}"
            out = OUTPUT_DIR / f"{tid}_style{i}.png"

            log.info("  [style %d – %s]", i, style_name)
            if not prompt:
                log.warning("    No prompt — skipping.")
                failed += 1
                continue

            if out.exists() and not args.force:
                log.info("    Already exists (%.0f KB) — skip. Use --force to regenerate.",
                         out.stat().st_size / 1024)
                skipped += 1
                continue

            log.info("    Prompt: %s…", prompt[:80])
            if generate_image(prompt, out, args.dry_run):
                ok += 1
            else:
                failed += 1

    log.info("")
    log.info("=" * 60)
    log.info("Done.  Generated: %d  Skipped: %d  Failed: %d", ok, skipped, failed)
    log.info("=" * 60)

    if ok or skipped:
        log.info("")
        log.info("The daily pipeline picks the style automatically by ISO week number.")
        log.info("  Week %% 4 == 0 → style0 (photorealistic)")
        log.info("  Week %% 4 == 1 → style1 (oil painting)")
        log.info("  Week %% 4 == 2 → style2 (watercolor)")
        log.info("  Week %% 4 == 3 → style3 (Studio Ghibli anime)")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
