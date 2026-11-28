#!/usr/bin/env python3
"""
Mux a silent video with a 15-min audio track into a final MP4.

Video stream is copied without re-encoding.  Audio is optionally
loudness-normalised to -16 LUFS and receives a short fade-in/out,
then encoded as AAC 192 kbps.

Requirements:
  ffmpeg (with ffprobe) in PATH

Usage:
  python3 src/lofi_youtube/mux_audio_video.py \
      --video output/final_15min_silent.mp4 \
      --audio output/audio_15min.mp3 \
      --out   output/final_15min.mp4

Optional flags:
  --fade          3      fade-in/out duration in seconds (default 3)
  --no-normalize         skip loudnorm (if audio is already normalised)
  --duration      900    override output duration; default = video duration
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


def build_audio_filter(normalize: bool, fade: float, duration: float) -> str:
    """Build filter_complex string for audio processing."""
    fade_out_st = duration - fade
    chain: list[str] = []

    src = "[1:a]"
    if normalize:
        chain.append(f"{src}loudnorm=I=-16:TP=-1.5:LRA=11[normed]")
        src = "[normed]"

    chain.append(
        f"{src}afade=t=in:st=0:d={fade},"
        f"afade=t=out:st={fade_out_st}:d={fade}[aout]"
    )
    return ";".join(chain)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Mux silent video + audio into final MP4."
    )
    parser.add_argument("--video", required=True, help="Silent video file (e.g. output/final_15min_silent.mp4)")
    parser.add_argument("--audio", required=True, help="Audio track (e.g. output/audio_15min.mp3)")
    parser.add_argument("--out", default="output/final_15min.mp4", help="Output file (default: output/final_15min.mp4)")
    parser.add_argument("--fade", type=float, default=3.0, help="Fade-in/out duration in seconds (default 3)")
    parser.add_argument("--no-normalize", action="store_true", help="Skip loudnorm (audio already normalised)")
    parser.add_argument("--duration", type=float, default=None,
                        help="Force output duration in seconds (default: video duration)")
    args = parser.parse_args()

    repo_dir = ROOT_DIR
    video_path = (repo_dir / args.video).resolve()
    audio_path = (repo_dir / args.audio).resolve()
    out_path   = (repo_dir / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    for label, p in [("video", video_path), ("audio", audio_path)]:
        if not p.exists():
            print(f"ERROR: {label} file not found: {p}", file=sys.stderr)
            sys.exit(1)

    for tool in ("ffmpeg", "ffprobe"):
        try:
            subprocess.run([tool, "-version"], capture_output=True, check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):
            print(f"ERROR: {tool} not found in PATH.", file=sys.stderr)
            sys.exit(1)

    duration = args.duration or ffprobe_duration(str(video_path))
    normalize = not args.no_normalize

    print(f"Video:     {video_path.name}  ({duration:.1f}s)")
    print(f"Audio:     {audio_path.name}")
    print(f"Normalize: {normalize}  |  Fade: {args.fade}s  |  Duration: {duration:.1f}s")
    print(f"Output:    {out_path}")

    audio_filter = build_audio_filter(normalize, args.fade, duration)

    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-i", str(audio_path),
        "-filter_complex", audio_filter,
        "-map", "0:v",       # copy video stream
        "-map", "[aout]",    # processed audio
        "-c:v", "copy",      # no video re-encode
        "-c:a", "aac",
        "-b:a", "192k",
        "-t", str(duration),
        "-movflags", "+faststart",
        str(out_path),
    ]

    print("\nRunning ffmpeg...")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print("ERROR: ffmpeg failed.", file=sys.stderr)
        sys.exit(1)

    actual = ffprobe_duration(str(out_path))
    size_mb = out_path.stat().st_size / 1_048_576
    print(f"\nDone: {out_path}  ({actual / 60:.1f} min, {size_mb:.0f} MB)")


if __name__ == "__main__":
    main()
