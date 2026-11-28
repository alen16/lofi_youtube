#!/usr/bin/env python3
"""
Build a lofi visualizer video: static background + white equalizer bars + bouncing dot.

Style: centered white histogram bars dancing with the music (à la lofi YouTube),
with a single white dot that bounces above the center bar on the beat.

Usage:
  python3 src/lofi_youtube/build_visualizer_video.py \
    --image output/2026-05-11/source.png \
    --audio output/2026-05-11/audio.m4a \
    --out   output/2026-05-11/1hr_viz.mp4

  # Pomodoro 25/5 timer overlay (segment durations in seconds):
  python3 src/lofi_youtube/build_visualizer_video.py ... \
    --pomodoro focus:1500,break:300,focus:1500,break:300

  # Quick 2-minute test:
  python3 src/lofi_youtube/build_visualizer_video.py \
    --image output/2026-05-11/source.png \
    --audio output/2026-05-11/audio.m4a \
    --out   output/test_viz.mp4 \
    --duration 120
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from scipy.signal import stft as scipy_stft
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from pomodoro import Segment, spec_to_schedule

# ---------------------------------------------------------------------------
# Layout & style constants
# ---------------------------------------------------------------------------

WIDTH, HEIGHT   = 1920, 1080
FPS             = 24           # smoother than 10 for bar animation
N_BARS          = 40           # number of equalizer bars
BAR_WIDTH       = 5            # pixels per bar
BAR_GAP         = 3            # pixels between bars
BARS_SPAN_FRAC  = 0.38         # total bar block as fraction of frame width
BASE_Y_FRAC     = 0.88         # baseline Y (bottom of bars) as fraction of height
MAX_H_FRAC      = 0.11         # max bar height as fraction of height
DOT_R           = 5            # radius of the center bouncing dot
DOT_RISE        = 28           # max pixels the dot rises above the center bar top
GLOW_BLUR_R     = 12           # Gaussian blur radius for glow layer
BAR_ALPHA       = 150          # opacity of bar fill (0-255)
GLOW_ALPHA      = 35           # opacity of glow halo
ATTACK          = 0.35         # smoothing: weight of old value on rising edge
DECAY           = 0.82         # smoothing: weight of old value on falling edge
FLOOR_DB        = -60.0

# Pomodoro timer overlay (top-center)
TIMER_FONT      = "/System/Library/Fonts/Avenir Next.ttc"
TIMER_FONT_DIGITS = 2          # Demi Bold
TIMER_FONT_LABEL  = 2          # Demi Bold
TIMER_TOP       = 44           # px from top of frame
TIMER_BOX       = (640, 260)   # overlay region (w, h)
TIMER_DIGIT_PX  = 136
TIMER_LABEL_PX  = 32
TIMER_BAR_W     = 380
TIMER_BAR_H     = 5

# ---------------------------------------------------------------------------
# Audio loading & mel spectrogram (no librosa — uses ffmpeg + scipy + numpy)
# ---------------------------------------------------------------------------

def load_audio_ffmpeg(audio_path: Path, duration: float | None) -> tuple[np.ndarray, int]:
    probe = subprocess.run(
        ["ffprobe", "-v", "quiet", "-select_streams", "a:0",
         "-show_entries", "stream=sample_rate", "-of", "csv=p=0",
         str(audio_path)],
        capture_output=True, text=True, check=True,
    )
    sr = int(probe.stdout.strip())

    cmd = ["ffmpeg", "-i", str(audio_path),
           "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(sr)]
    if duration:
        cmd += ["-t", str(duration)]
    cmd += ["pipe:1"]

    result = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(result.stdout, dtype=np.float32), sr


def build_mel_filterbank(sr: int, n_fft: int, n_mels: int,
                         fmin: float, fmax: float) -> np.ndarray:
    n_bins = n_fft // 2 + 1
    mel  = lambda f: 2595 * np.log10(1 + f / 700)
    imel = lambda m: 700 * (10 ** (m / 2595) - 1)
    mel_pts = np.linspace(mel(fmin), mel(fmax), n_mels + 2)
    hz_pts  = imel(mel_pts)
    bins    = np.floor((n_fft + 1) * hz_pts / sr).astype(int).clip(0, n_bins - 1)
    fb = np.zeros((n_mels, n_bins))
    for m in range(1, n_mels + 1):
        lo, mid, hi = bins[m - 1], bins[m], bins[m + 1]
        if mid > lo:
            fb[m - 1, lo:mid] = (np.arange(lo, mid) - lo) / (mid - lo)
        if hi > mid:
            fb[m - 1, mid:hi] = (hi - np.arange(mid, hi)) / (hi - mid)
    return fb


def compute_mel(audio_path: Path, fps: int, n_mels: int,
                duration: float | None) -> np.ndarray:
    """Return mel amplitudes normalized to [0, 1], shape (n_mels, n_frames)."""
    y, sr = load_audio_ffmpeg(audio_path, duration)
    hop   = int(sr / fps)
    n_fft = 2048
    _, _, Zxx = scipy_stft(y, fs=sr, window="hann",
                           nperseg=n_fft, noverlap=n_fft - hop)
    D      = np.abs(Zxx)
    mel_fb = build_mel_filterbank(sr, n_fft, n_mels, fmin=40, fmax=14000)
    mel    = mel_fb @ D
    mel_db = 20 * np.log10(np.maximum(mel, 1e-10))
    mel_db -= mel_db.max()
    return np.clip((mel_db - FLOOR_DB) / (-FLOOR_DB), 0.0, 1.0)


# ---------------------------------------------------------------------------
# Frame rendering
# ---------------------------------------------------------------------------

def build_background(image_path: Path) -> Image.Image:
    bg = Image.open(str(image_path)).convert("RGBA").resize(
        (WIDTH, HEIGHT), Image.LANCZOS
    )
    # Subtle dark gradient at the very bottom so bars are always legible
    overlay = np.zeros((HEIGHT, WIDTH, 4), dtype=np.uint8)
    y_start = int(HEIGHT * 0.70)
    rows    = np.arange(y_start, HEIGHT)
    alphas  = (100 * (rows - y_start) / (HEIGHT - y_start)).astype(np.uint8)
    overlay[y_start:HEIGHT, :, 3] = alphas[:, None]
    return Image.alpha_composite(bg, Image.fromarray(overlay, "RGBA"))


def draw_frame(bg: Image.Image,
               bar_xs: np.ndarray,
               bar_amps: np.ndarray,
               base_y: int,
               max_bar_h: int,
               center_x: int,
               dot_amp: float,
               smooth: np.ndarray) -> Image.Image:
    """
    Draw one frame:
      - White equalizer bars rising from base_y
      - Soft white glow behind each bar
      - Single white dot bouncing above the center bar
    """
    glow_layer  = Image.new("RGBA", bg.size, (0, 0, 0, 0))
    bar_layer   = Image.new("RGBA", bg.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow_layer)
    bd = ImageDraw.Draw(bar_layer)

    for x, amp in zip(bar_xs, bar_amps):
        bar_h = max(2, int(amp * max_bar_h))
        top   = base_y - bar_h
        half  = BAR_WIDTH // 2

        # Glow: wider, blurry rectangle behind the bar
        gw = BAR_WIDTH + 8
        gd.rectangle([x - gw, top - 4, x + gw, base_y + 2],
                      fill=(255, 255, 255, GLOW_ALPHA))

        # Sharp bar
        bd.rectangle([x - half, top, x + half, base_y],
                      fill=(255, 255, 255, BAR_ALPHA))

    # Bouncing dot: sits above the center bar, rises with overall amplitude
    center_bar_h = max(2, int(dot_amp * max_bar_h))
    dot_y = base_y - center_bar_h - DOT_RISE - int(dot_amp * DOT_RISE)
    bd.ellipse([center_x - DOT_R, dot_y - DOT_R,
                center_x + DOT_R, dot_y + DOT_R],
               fill=(255, 255, 255, 255))
    # Dot glow
    dr = DOT_R + 8
    gd.ellipse([center_x - dr, dot_y - dr,
                center_x + dr, dot_y + dr],
               fill=(255, 255, 255, 80))

    glow_blurred = glow_layer.filter(ImageFilter.GaussianBlur(radius=GLOW_BLUR_R))
    frame = Image.alpha_composite(bg.copy(), glow_blurred)
    return Image.alpha_composite(frame, bar_layer)


def _font(index: int, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(TIMER_FONT, size, index=index)
    except OSError:
        return ImageFont.load_default(size)


class PomodoroOverlay:
    """Renders the focus/break countdown onto the background, once per second.

    Layout (à la Lofi Girl study timers): small spaced label "FOCUS · 1/2",
    large mm:ss countdown, thin progress bar for the current segment.
    """

    def __init__(self, bg: Image.Image, segments: list[Segment]):
        self.segments = segments
        self.n_cycles = max(n for *_, n in segments)
        w, h = TIMER_BOX
        self.box = ((WIDTH - w) // 2, TIMER_TOP, (WIDTH + w) // 2, TIMER_TOP + h)
        self.bg_crop = bg.crop(self.box)
        self.digit_font = _font(TIMER_FONT_DIGITS, TIMER_DIGIT_PX)
        self.label_font = _font(TIMER_FONT_LABEL, TIMER_LABEL_PX)
        # Fixed-width digit cells so the countdown doesn't jitter sideways
        self.cell_w = max(self.digit_font.getlength(d) for d in "0123456789")
        self.colon_w = self.digit_font.getlength(":")
        self._key = None
        self._img: Image.Image | None = None

    def segment_at(self, t: float) -> Segment:
        for seg in self.segments:
            if t < seg[2]:
                return seg
        return self.segments[-1]

    def render(self, t: float) -> Image.Image:
        kind, start, end, n = self.segment_at(t)
        remaining = max(0, math.ceil(end - t - 1e-6))
        key = (kind, n, remaining)
        if key != self._key:
            self._key = key
            progress = min(1.0, (t - start) / (end - start))
            self._img = self._draw(kind, n, remaining, progress)
        return self._img

    def _draw(self, kind: str, n: int, remaining: int, progress: float) -> Image.Image:
        w, h = TIMER_BOX
        fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(fg)
        white = (255, 255, 255, 235)

        label = f"{'FOCUS' if kind == 'focus' else 'BREAK'}  ·  {n}/{self.n_cycles}"
        label_w = d.textlength(label, font=self.label_font) + 6 * (len(label) - 1)
        x = (w - label_w) / 2
        for ch in label:                       # manual letter-spacing
            d.text((x, 14), ch, font=self.label_font, fill=white)
            x += d.textlength(ch, font=self.label_font) + 6

        mm, ss = divmod(remaining, 60)
        digits = f"{mm:02d}:{ss:02d}"
        total_w = 4 * self.cell_w + self.colon_w
        x = (w - total_w) / 2
        y = 48
        for ch in digits:
            cw = self.colon_w if ch == ":" else self.cell_w
            cx = x + (cw - d.textlength(ch, font=self.digit_font)) / 2
            d.text((cx, y - (8 if ch == ":" else 0)), ch, font=self.digit_font, fill=white)
            x += cw

        bx0, by0 = (w - TIMER_BAR_W) // 2, 222
        d.rounded_rectangle([bx0, by0, bx0 + TIMER_BAR_W, by0 + TIMER_BAR_H],
                            radius=TIMER_BAR_H // 2, fill=(255, 255, 255, 70))
        fill_w = int(TIMER_BAR_W * progress)
        if fill_w > TIMER_BAR_H:
            d.rounded_rectangle([bx0, by0, bx0 + fill_w, by0 + TIMER_BAR_H],
                                radius=TIMER_BAR_H // 2, fill=(255, 255, 255, 220))

        # Soft drop shadow so the timer reads over bright skies
        alpha = fg.split()[3]
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        shadow.putalpha(alpha.point(lambda a: int(a * 0.55)))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=8))

        out = Image.alpha_composite(self.bg_crop, shadow)
        return Image.alpha_composite(out, fg).convert("RGB")


# ---------------------------------------------------------------------------
# Main encode loop
# ---------------------------------------------------------------------------

def build_visualizer_video(
    image_path: Path,
    audio_path: Path,
    out_path:   Path,
    fps:        int   = FPS,
    n_bars:     int   = N_BARS,
    duration:   float | None = None,
    pomodoro:   list[Segment] | None = None,
) -> None:
    print(f"Loading audio: {audio_path}")
    mel_norm = compute_mel(audio_path, fps, n_bars, duration)
    n_frames = mel_norm.shape[1]
    print(f"Frames: {n_frames} @ {fps} fps  ({n_frames/fps/60:.1f} min)")

    print(f"Loading image: {image_path}")
    bg = build_background(image_path)

    # Bar x-positions, centered in the frame
    total_bar_w = n_bars * (BAR_WIDTH + BAR_GAP) - BAR_GAP
    x_start     = (WIDTH - total_bar_w) // 2
    bar_xs      = np.array([x_start + i * (BAR_WIDTH + BAR_GAP) + BAR_WIDTH // 2
                             for i in range(n_bars)])
    center_x    = int(bar_xs[n_bars // 2])
    base_y      = int(HEIGHT * BASE_Y_FRAC)
    max_bar_h   = int(HEIGHT * MAX_H_FRAC)

    # Only the band around the bars changes per frame — blur/composite just
    # that crop instead of the full 1080p frame (the glow blur dominates cost).
    margin  = BAR_WIDTH + 8 + 3 * GLOW_BLUR_R
    band    = (max(0, int(bar_xs[0]) - margin),
               max(0, base_y - max_bar_h - 2 * DOT_RISE - DOT_R - margin),
               min(WIDTH, int(bar_xs[-1]) + margin),
               min(HEIGHT, base_y + margin))
    band_bg = bg.crop(band)
    bx, by  = band[0], band[1]
    base_rgb = bg.convert("RGB")

    overlay = PomodoroOverlay(bg, pomodoro) if pomodoro else None
    if overlay:
        print(f"Pomodoro: {len(pomodoro)} segments, "
              f"{pomodoro[-1][2] / 60:.1f} min schedule")

    ffmpeg_cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-s", f"{WIDTH}x{HEIGHT}", "-pix_fmt", "rgb24",
        "-r", str(fps), "-i", "pipe:0",
        "-i", str(audio_path),
        "-vf", "format=yuv420p",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest", "-movflags", "+faststart",
        str(out_path),
    ]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Encoding → {out_path}")
    proc = subprocess.Popen(ffmpeg_cmd, stdin=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)

    smooth     = np.zeros(n_bars)
    dot_smooth = 0.0
    t0         = time.time()

    try:
        for fi in range(n_frames):
            raw   = mel_norm[:, fi]
            rising = raw > smooth
            smooth = np.where(rising,
                              raw * (1 - ATTACK) + smooth * ATTACK,
                              raw * (1 - DECAY)  + smooth * DECAY)

            # Dot tracks overall loudness (mean of mid-range bars)
            raw_dot    = float(raw[n_bars // 4: 3 * n_bars // 4].mean())
            dot_rising = raw_dot > dot_smooth
            dot_smooth = (raw_dot * (1 - ATTACK) + dot_smooth * ATTACK
                          if dot_rising else
                          raw_dot * (1 - DECAY) + dot_smooth * DECAY)

            band_img = draw_frame(band_bg, bar_xs - bx, smooth, base_y - by,
                                  max_bar_h, center_x - bx, dot_smooth, smooth)
            frame = base_rgb.copy()
            frame.paste(band_img.convert("RGB"), band[:2])
            if overlay:
                frame.paste(overlay.render(fi / fps), overlay.box[:2])
            proc.stdin.write(frame.tobytes())

            if fi % (fps * 10) == 0:
                elapsed = time.time() - t0
                pct     = fi / n_frames * 100
                eta_min = (elapsed / max(fi, 1)) * (n_frames - fi) / 60
                print(f"  {pct:5.1f}%  frame {fi}/{n_frames}  ETA {eta_min:.1f} min",
                      end="\r", flush=True)
    finally:
        proc.stdin.close()
        proc.wait()

    if proc.returncode != 0:
        print(f"\nFFmpeg exited with code {proc.returncode}", file=sys.stderr)
        sys.exit(1)

    elapsed = time.time() - t0
    print(f"\nDone in {elapsed/60:.1f} min: {out_path}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description="Build lofi visualizer video.")
    ap.add_argument("--image",    required=True,  type=Path)
    ap.add_argument("--audio",    required=True,  type=Path)
    ap.add_argument("--out",      required=True,  type=Path)
    ap.add_argument("--fps",      type=int,   default=FPS,
                    help=f"Output framerate (default {FPS})")
    ap.add_argument("--n-bars",   type=int,   default=N_BARS,
                    help=f"Number of equalizer bars (default {N_BARS})")
    ap.add_argument("--duration", type=float, default=None,
                    help="Encode only this many seconds (for testing)")
    ap.add_argument("--pomodoro", default=None,
                    help="Timer overlay schedule, e.g. focus:1500,break:300,focus:1500,break:300")
    args = ap.parse_args()

    for p, name in [(args.image, "--image"), (args.audio, "--audio")]:
        if not p.exists():
            ap.error(f"{name} not found: {p}")

    build_visualizer_video(
        image_path=args.image,
        audio_path=args.audio,
        out_path=args.out,
        fps=args.fps,
        n_bars=args.n_bars,
        duration=args.duration,
        pomodoro=spec_to_schedule(args.pomodoro) if args.pomodoro else None,
    )


if __name__ == "__main__":
    main()
