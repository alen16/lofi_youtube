#!/usr/bin/env python3
"""Pomodoro (25/5) helpers for the daily lofi pipeline.

- build_schedule(): focus/break segments filling the video duration
- spec string <-> schedule, for passing to build_visualizer_video.py --pomodoro
- add_chimes(): trim the music mix to the exact length and lay a soft bell
  at every focus/break transition (rising = focus starts, falling = break starts)

The chime is synthesized with numpy, so no extra audio asset is needed.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Tuple

import numpy as np

FOCUS_MIN = 25
BREAK_MIN = 5
CHIME_SR  = 48000

# (kind, start_s, end_s, cycle_no)
Segment = Tuple[str, float, float, int]   # typing.Tuple: works on Python < 3.9 too


def build_schedule(total_minutes: float,
                   focus_min: float = FOCUS_MIN,
                   break_min: float = BREAK_MIN) -> list[Segment]:
    """Fill total_minutes with focus/break cycles.

    60 min → 2 × (25 focus + 5 break). Other durations keep the 5:1 ratio and
    scale the cycles to fit, so a 2-minute --test still shows every transition.
    """
    cycle = focus_min + break_min
    # Shorter-than-one-cycle runs (--test) still get 2 cycles, like the real video
    n_cycles = round(total_minutes / cycle) if total_minutes >= cycle else 2
    scale = total_minutes / (n_cycles * cycle)
    focus_s, break_s = focus_min * 60 * scale, break_min * 60 * scale

    segments: list[Segment] = []
    t = 0.0
    for n in range(1, n_cycles + 1):
        segments.append(("focus", t, t + focus_s, n))
        t += focus_s
        segments.append(("break", t, t + break_s, n))
        t += break_s
    return segments


def schedule_to_spec(segments: list[Segment]) -> str:
    """'focus:1500,break:300,...' — durations in seconds."""
    return ",".join(f"{kind}:{end - start:g}" for kind, start, end, _ in segments)


def spec_to_schedule(spec: str) -> list[Segment]:
    segments: list[Segment] = []
    t, n = 0.0, 0
    for part in spec.split(","):
        kind, dur = part.split(":")
        if kind == "focus":
            n += 1
        segments.append((kind, t, t + float(dur), max(n, 1)))
        t += float(dur)
    return segments


def format_timestamp(secs: float) -> str:
    secs = int(round(secs))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def timestamp_block(segments: list[Segment]) -> str:
    n_cycles = max(n for *_, n in segments)
    lines = []
    for kind, start, _, n in segments:
        label = "Focus" if kind == "focus" else "Break"
        lines.append(f"{format_timestamp(start)} – {label} {n}/{n_cycles}")
    lines.append(f"{format_timestamp(segments[-1][2])} – End")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Chime synthesis
# ---------------------------------------------------------------------------

def _bell(freq: float, dur: float, sr: int) -> np.ndarray:
    t = np.arange(int(dur * sr)) / sr
    # Inharmonic partials give a soft glass/bell timbre
    partials = [(1.0, 1.0, 2.2), (2.0, 0.35, 3.5), (2.76, 0.18, 5.0), (5.4, 0.06, 8.0)]
    out = sum(a * np.sin(2 * math.pi * freq * r * t) * np.exp(-d * t)
              for r, a, d in partials)
    attack = np.minimum(1.0, t / 0.008)
    return out * attack


def synth_chime(out_path: Path, kind: str, sr: int = CHIME_SR) -> Path:
    """Two-note bell: rising (A5→E6) for focus start, falling (E6→A5) for break."""
    notes = [880.0, 1318.5] if kind == "focus" else [1318.5, 880.0]
    gap, tail = 0.32, 2.6
    total = np.zeros(int((gap * (len(notes) - 1) + tail) * sr))
    for i, f in enumerate(notes):
        tone = _bell(f, tail, sr)
        start = int(i * gap * sr)
        total[start:start + len(tone)] += tone
    total *= 0.35 / np.abs(total).max()          # peak ≈ −9 dBFS, gentle over −16 LUFS music
    pcm = (np.clip(total, -1, 1) * 32767).astype(np.int16)
    stereo = np.repeat(pcm[:, None], 2, axis=1)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(stereo.tobytes())
    return out_path


def add_chimes(audio_in: Path, audio_out: Path, segments: list[Segment],
               run=None) -> Path:
    """Trim music to the schedule length, fade the ending, mix in transition chimes."""
    total = segments[-1][2]
    # A chime at every segment start except 0:00 (the video opens straight into focus)
    marks = [(kind, start) for kind, start, _, _ in segments if start > 0]

    with tempfile.TemporaryDirectory() as tmp:
        chimes = {k: synth_chime(Path(tmp) / f"chime_{k}.wav", k) for k in ("focus", "break")}

        inputs = ["-i", str(audio_in)]
        filters = [f"[0:a]aresample=48000,atrim=0:{total:.3f},asetpts=PTS-STARTPTS,"
                   f"afade=t=out:st={max(0.0, total - 4):.3f}:d=4[music]"]
        labels = ["[music]"]
        for i, (kind, start) in enumerate(marks, start=1):
            inputs += ["-i", str(chimes[kind])]
            ms = int(start * 1000)
            filters.append(f"[{i}:a]adelay={ms}|{ms}[c{i}]")
            labels.append(f"[c{i}]")
        filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:"
                       f"normalize=0[aout]")

        audio_out.parent.mkdir(parents=True, exist_ok=True)
        run = run or (lambda cmd: subprocess.run(cmd, check=True))
        run(["ffmpeg", "-y"] + inputs
            + ["-filter_complex", ";".join(filters),
               "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", str(audio_out)])
    return audio_out
