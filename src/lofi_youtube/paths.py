"""Repo layout — the single place that knows where things live.

lofi_youtube/
  src/lofi_youtube/   all Python modules + standalone tools (this file)
  scripts/            pipeline entry points (cron) + shell/AppleScript launchers
  resources/          image/, music/, music-unorganized/, video/, prompts/, config/
  output/             generated files (gitignored)
"""

from pathlib import Path

SRC_DIR       = Path(__file__).resolve().parent          # src/lofi_youtube/
ROOT_DIR      = SRC_DIR.parent.parent                   # lofi_youtube/
SCRIPTS_DIR   = ROOT_DIR / "scripts"
RESOURCES_DIR = ROOT_DIR / "resources"
OUTPUT_DIR    = ROOT_DIR / "output"

IMAGE_DIR     = RESOURCES_DIR / "image"
MUSIC_DIR     = RESOURCES_DIR / "music"
VIDEO_DIR     = RESOURCES_DIR / "video"
PROMPTS_DIR   = RESOURCES_DIR / "prompts"
CONFIG_DIR    = RESOURCES_DIR / "config"                # OAuth secrets/token, themes.json, song_history.json

THEMES_FILE   = CONFIG_DIR / "themes.json"
LOGO_PATH     = IMAGE_DIR / "icon" / "icon.png"
CREDITS_FILE  = ROOT_DIR / "CREDITS.md"
