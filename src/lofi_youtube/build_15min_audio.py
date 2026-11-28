#!/usr/bin/env python3
"""
Build a ~15-minute stereo MP3 from N audio files with crossfades.

Tracks are looped/repeated as needed to fill the target duration.
Loudness is normalised to -16 LUFS (YouTube recommended) and short
fade-in / fade-out are applied.

Requirements:
  ffmpeg (with ffprobe) in PATH

Usage:
  python3 src/lofi_youtube/build_15min_audio.py \
      --audio output/audio-src/track1.mp3 output/audio-src/track2.mp3 \
      --out   output/audio_15min.mp3

Optional flags:
  --minutes  15     target duration in minutes (default 15)
  --xfade    2      crossfade overlap in seconds (default 2)
  --fade     3      fade-in / fade-out duration in seconds (default 3)
"""

import argparse
import subprocess
import sys
from pathlib import Path
from paths import ROOT_DIR  # repo root (lofi_youtube/)


def ffprobe_duration(path: str) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        capture_output=True, text=True, check=True,
    )
    return float(result.stdout.strip())


def build_playlist(files: list[str], target_secs: float, xfade: float) -> list[str]:
    """Repeat the file list until we have enough audio for target_secs."""
    durations = {f: ffprobe_duration(f) for f in set(files)}
    playlist: list[str] = []
    total = 0.0
    idx = 0
    while total < target_secs + xfade:
        f = files[idx % len(files)]
        d = durations[f]
        if d < xfade * 2:
            print(
                f"WARNING: {Path(f).name} is shorter than 2×xfade ({xfade*2}s). "
                "Crossfade may clip.",
                file=sys.stderr,
            )
        playlist.append(f)
        # Each appended track contributes (duration - xfade) to the running
        # total because the crossfade overlaps with the previous track's tail.
        total += d if len(playlist) == 1 else d - xfade
        idx += 1
    return playlist


def build_filter(n: int, xfade: float, fade: float, target_secs: float) -> tuple[str, str]:
    """
    Return (filter_complex_string, output_label).

    Chain: acrossfade × (n-1) -> loudnorm -> afade in/out
    """
    parts: list[str] = []

    if n == 1:
        prev = "[0:a]"
    else:
        prev = "[0:a]"
        for i in range(1, n):
            label = f"[cf{i}]"
            parts.append(f"{prev}[{i}:a]acrossfade=d={xfade}:o=1{label}")
            prev = label

    # Loudnorm (single-pass integrated mode) then fade in/out.
    fade_out_st = target_secs - fade
    parts.append(
        f"{prev}loudnorm=I=-16:TP=-1.5:LRA=11[normed]"
    )
    parts.append(
        f"[normed]afade=t=in:st=0:d={fade},"
        f"afade=t=out:st={fade_out_st}:d={fade}[out]"
    )

    return ";".join(parts), "[out]"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a 15-min audio track from multiple files.")
    parser.add_argument("--audio", nargs="+", required=True, help="Input audio files")
    parser.add_argument("--out", default="output/audio_15min.mp3", help="Output file (default: output/audio_15min.mp3)")
    parser.add_argument("--minutes", type=float, default=15.0, help="Target duration in minutes (default 15)")
    parser.add_argument("--xfade", type=float, default=2.0, help="Crossfade duration in seconds (default 2)")
    parser.add_argument("--fade", type=float, default=3.0, help="Fade-in/out duration in seconds (default 3)")
    args = parser.parse_args()

    repo_dir = ROOT_DIR
    out_path = (repo_dir / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    audio_files = [(repo_dir / f).resolve() for f in args.audio]
    for f in audio_files:
        if not f.exists():
            print(f"ERROR: file not found: {f}", file=sys.stderr)
            sys.exit(1)

    # Check ffmpeg/ffprobe are available.
    for tool in ("ffmpeg", "ffprobe"):
        try:
            subprocess.run([tool, "-version"], capture_output=True, check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            print(f"ERROR: {tool} not found in PATH.", file=sys.stderr)
            sys.exit(1)

    target_secs = args.minutes * 60
    str_files = [str(f) for f in audio_files]

    print(f"Building {args.minutes}-min audio from {len(audio_files)} source track(s)...")
    playlist = build_playlist(str_files, target_secs, args.xfade)
    print(f"  Playlist: {len(playlist)} segment(s) (with looping as needed)")

    filter_str, out_label = build_filter(len(playlist), args.xfade, args.fade, target_secs)

    cmd = ["ffmpeg", "-y"]
    for f in playlist:
        cmd += ["-i", f]
    cmd += [
        "-filter_complex", filter_str,
        "-map", out_label,
        "-t", str(target_secs),
        "-ac", "2",
        "-ar", "44100",
        "-b:a", "192k",
        str(out_path),
    ]

    print("  Running ffmpeg (this may take a minute)...")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print("ERROR: ffmpeg failed.", file=sys.stderr)
        sys.exit(1)

    actual = ffprobe_duration(str(out_path))
    print(f"\nDone: {out_path}  ({actual / 60:.1f} min, {actual:.0f}s)")


if __name__ == "__main__":
    main()
