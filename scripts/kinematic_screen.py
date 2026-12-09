#!/usr/bin/env python3
"""Kinematic screen v1: compare generated dance clips against a real reference.
Metrics grounded in motion-dynamics research:
- dead-stop fraction (velocity near zero = pose holding / broken flow)
- submovement fragmentation (velocity peak count of wrist trace)
- normalized jerk p95 (teleports / morphs spike jerk)
- wrist acceleration range (aliveness cue: gravity-shaped acceleration)
- hip (COM proxy) vertical travel + jerk
All values RELATIVE to the reference clip run through the identical pipeline.

Standalone usage:
  python kinematic_screen.py '[["label", "clip.mp4", 0.0, null], ...]'
  -> prints per-clip metrics, writes ./screen_results.json
In the full pipeline, scripts/pipeline.py imports extract()/metrics() from
this file instead of using the CLI.
"""
import sys, json
import numpy as np
import cv2
import mediapipe as mp

def extract(path, t0=0.0, t1=None):
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frames = []
    pose = mp.solutions.pose.Pose(static_image_mode=False, model_complexity=1,
                                  smooth_landmarks=False, min_detection_confidence=0.5,
                                  min_tracking_confidence=0.5)
    idx = 0
    while True:
        ok, img = cap.read()
        if not ok:
            break
        t = idx / fps
        if t < t0:
            idx += 1
            continue
        if t1 is not None and t > t1:
            break
        res = pose.process(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        if res.pose_landmarks:
            lm = np.array([[p.x, p.y] for p in res.pose_landmarks.landmark], dtype=np.float64)
        else:
            lm = np.full((33, 2), np.nan)
        frames.append(lm)
        idx += 1
    cap.release()
    pose.close()
    return np.array(frames), fps

def smooth(x, w=5):
    if len(x) < w:
        return x
    k = np.ones(w) / w
    return np.convolve(x, k, mode="same")

def metrics(P, fps):
    # landmarks: 15/16 wrists, 23/24 hips, 27/28 ankles, 0 nose
    def series(i):
        s = P[:, i, :]
        # fill nan by interpolation per column
        for c in range(2):
            col = s[:, c]
            n = np.isnan(col)
            if n.all():
                return np.zeros((len(col), 2))
            col[n] = np.interp(np.flatnonzero(n), np.flatnonzero(~n), col[~n])
            s[:, c] = col
        return s
    wrist = (series(15) + series(16)) / 2
    hip = (series(23) + series(24)) / 2
    out = {}
    for name, tr in (("wrist", wrist), ("hip", hip)):
        x = smooth(tr[:, 0]); y = smooth(tr[:, 1])
        vx = np.gradient(x) * fps; vy = np.gradient(y) * fps
        speed = np.hypot(vx, vy)
        ax = np.gradient(vx) * fps; ay = np.gradient(vy) * fps
        acc = np.hypot(ax, ay)
        jx = np.gradient(ax) * fps; jy = np.gradient(ay) * fps
        jerk = np.hypot(jx, jy)
        peak = np.percentile(speed, 99) if len(speed) else 0
        out[f"{name}_mean_speed"] = float(np.mean(speed))
        out[f"{name}_dead_frac"] = float(np.mean(speed < 0.08 * peak)) if peak > 0 else 1.0
        out[f"{name}_acc_p95"] = float(np.percentile(acc, 95)) if len(acc) else 0
        # normalized jerk p95: jerk / (peak_speed * fps) dimensionless-ish
        out[f"{name}_jerk_p95_norm"] = float(np.percentile(jerk, 95) / (peak * fps)) if peak > 0 else 0
        if name == "wrist":
            # count major velocity peaks (submovement fragmentation)
            s = smooth(speed, 7)
            pk = 0
            for i in range(2, len(s) - 2):
                if s[i] == max(s[i-2:i+3]) and s[i] > 0.35 * np.max(s):
                    pk += 1
            out["wrist_speed_peaks"] = pk
            out["wrist_y_range"] = float(np.ptp(y))
    out["hip_y_range"] = float(np.ptp(smooth(hip[:, 1])))
    return out

def main():
    jobs = json.loads(sys.argv[1])
    results = {}
    for label, path, t0, t1 in jobs:
        P, fps = extract(path, t0, t1)
        m = metrics(P, fps)
        m["frames"] = int(len(P))
        m["fps"] = fps
        results[label] = m
        print(f"== {label} ({path} {t0}-{t1}) frames={len(P)}")
        for k, v in m.items():
            print(f"   {k}: {v:.4f}" if isinstance(v, float) else f"   {k}: {v}")
    with open("screen_results.json", "w") as f:
        json.dump(results, f, indent=1)

if __name__ == "__main__":
    main()
