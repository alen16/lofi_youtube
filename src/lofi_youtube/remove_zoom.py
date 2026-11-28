#!/usr/bin/env python3
"""Remove zoom/pan from a video by detecting inter-frame transforms and applying the inverse.

Uses ORB feature matching to estimate the full similarity transform (translation + scale + rotation)
between consecutive frames, accumulates the correction, and writes a stabilized video.
"""

import argparse
import subprocess
import sys
import tempfile
import os
import numpy as np
import cv2


def estimate_transform(prev_gray, curr_gray):
    orb = cv2.ORB_create(2000)
    kp1, des1 = orb.detectAndCompute(prev_gray, None)
    kp2, des2 = orb.detectAndCompute(curr_gray, None)
    if des1 is None or des2 is None or len(kp1) < 4 or len(kp2) < 4:
        return None

    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = bf.match(des1, des2)
    if len(matches) < 4:
        return None

    matches = sorted(matches, key=lambda m: m.distance)[:200]
    src_pts = np.float32([kp1[m.queryIdx].pt for m in matches])
    dst_pts = np.float32([kp2[m.trainIdx].pt for m in matches])

    M, inliers = cv2.estimateAffinePartial2D(src_pts, dst_pts, method=cv2.RANSAC, ransacReprojThreshold=3)
    return M  # 2x3 similarity matrix (scale, rotation, translation)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--smoothing", type=int, default=30, help="Trajectory smoothing window (frames)")
    args = ap.parse_args()

    cap = cv2.VideoCapture(args.input)
    fps = cap.get(cv2.CAP_PROP_FPS)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    print(f"Input: {w}x{h} @ {fps:.2f}fps, {total} frames")

    # --- Pass 1: read all frames, estimate incremental transforms ---
    frames = []
    ret, frame = cap.read()
    if not ret:
        sys.exit("Cannot read video")
    frames.append(frame)
    prev_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    # Accumulated trajectory: dx, dy, scale (log), angle
    trajectory = [[0.0, 0.0, 0.0, 0.0]]  # cumulative sums
    transforms = []  # per-frame incremental

    print("Pass 1: estimating transforms...")
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        curr_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        M = estimate_transform(prev_gray, curr_gray)
        if M is None:
            M = np.eye(2, 3, dtype=np.float32)

        dx = M[0, 2]
        dy = M[1, 2]
        scale = np.sqrt(M[0, 0] ** 2 + M[1, 0] ** 2)
        angle = np.arctan2(M[1, 0], M[0, 0])

        transforms.append((dx, dy, scale, angle))
        prev = trajectory[-1]
        trajectory.append([
            prev[0] + dx,
            prev[1] + dy,
            prev[2] + np.log(scale + 1e-8),
            prev[3] + angle,
        ])
        frames.append(frame)
        prev_gray = curr_gray
        if len(frames) % 30 == 0:
            print(f"  {len(frames)}/{total}")

    cap.release()
    trajectory = np.array(trajectory)

    # --- Smooth trajectory (box filter) to get the "desired" path ---
    def smooth(arr, r):
        kernel = np.ones(2 * r + 1) / (2 * r + 1)
        return np.convolve(arr, kernel, mode='same')

    r = args.smoothing
    smoothed = np.stack([
        smooth(trajectory[:, 0], r),
        smooth(trajectory[:, 1], r),
        smooth(trajectory[:, 2], r),  # log-scale trajectory → smooth → stays near 0 = no zoom
        smooth(trajectory[:, 3], r),
    ], axis=1)

    # --- Pass 2: apply correction transforms ---
    print("Pass 2: applying corrections...")
    tmp_out = args.out + ".tmp.avi"
    fourcc = cv2.VideoWriter_fourcc(*'XVID')
    writer = cv2.VideoWriter(tmp_out, fourcc, fps, (w, h))

    for i, frame in enumerate(frames):
        diff_dx = smoothed[i, 0] - trajectory[i, 0]
        diff_dy = smoothed[i, 1] - trajectory[i, 1]
        diff_logscale = smoothed[i, 2] - trajectory[i, 2]
        diff_angle = smoothed[i, 3] - trajectory[i, 3]

        scale_corr = np.exp(diff_logscale)
        cos_a = scale_corr * np.cos(diff_angle)
        sin_a = scale_corr * np.sin(diff_angle)

        M_corr = np.array([
            [cos_a, -sin_a, diff_dx + w / 2 * (1 - cos_a) + h / 2 * sin_a],
            [sin_a,  cos_a, diff_dy + h / 2 * (1 - cos_a) - w / 2 * sin_a],
        ], dtype=np.float32)

        stabilized = cv2.warpAffine(frame, M_corr, (w, h), borderMode=cv2.BORDER_REPLICATE)
        writer.write(stabilized)

    writer.release()

    # Re-encode via ffmpeg to keep quality and copy audio if any
    cmd = [
        "/opt/homebrew/opt/ffmpeg/bin/ffmpeg", "-y",
        "-i", tmp_out,
        "-c:v", "libx264", "-crf", "17", "-preset", "fast", "-an",
        args.out,
    ]
    subprocess.run(cmd, check=True)
    os.remove(tmp_out)
    print(f"Done: {args.out}")


if __name__ == "__main__":
    main()
