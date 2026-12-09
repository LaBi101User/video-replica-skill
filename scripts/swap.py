#!/usr/bin/env python3
"""Local face swap: paste the source face onto every frame of a target video.

Uses insightface (buffalo_l for detection/recognition) + inswapper_128.onnx.
Fully local, single process, no uploads anywhere. Frames without a detected
face pass through unchanged and are counted.

Models are NOT included in this repo. Download them only from official
deepinsight sources and place them under ./models/ next to this script
(or point VIDEO_REPLICA_MODEL_DIR at your model directory):
  - buffalo_l: insightface's official model pack (auto-downloaded by
    FaceAnalysis on first run, or from the deepinsight GitHub releases)
  - inswapper_128.onnx: insightface official GitHub release (v0.7)
Expected layout:
  models/models/buffalo_l/*.onnx   (buffalo_l pack, as unpacked by insightface)
  models/inswapper_128.onnx
Progress is appended to ./run.log next to this script.
"""
import argparse
import os
import subprocess
import sys
import time

import cv2
import numpy as np
from insightface.app import FaceAnalysis
from insightface.model_zoo import get_model

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "run.log")
MODEL_DIR = os.environ.get("VIDEO_REPLICA_MODEL_DIR") or os.path.join(HERE, "models")


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a") as f:
        f.write(line + "\n")


def largest_face(faces):
    if not faces:
        return None
    return max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-frames", type=int, default=0, help="0 = all frames")
    args = ap.parse_args()

    app = FaceAnalysis(name="buffalo_l", root=MODEL_DIR,
                       providers=["CPUExecutionProvider"])
    app.prepare(ctx_id=-1, det_size=(640, 640))

    swapper_path = os.path.join(MODEL_DIR, "inswapper_128.onnx")
    swapper = get_model(swapper_path, providers=["CPUExecutionProvider"])

    src_img = cv2.imread(args.source)
    if src_img is None:
        log(f"FATAL cannot read source {args.source}")
        sys.exit(1)
    src_faces = app.get(src_img)
    src_face = largest_face(src_faces)
    if src_face is None:
        log("FATAL no face detected in source image")
        sys.exit(1)
    log(f"source face found, bbox={np.round(src_face.bbox, 1).tolist()}")

    cap = cv2.VideoCapture(args.target)
    if not cap.isOpened():
        log(f"FATAL cannot open target {args.target}")
        sys.exit(1)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if args.max_frames > 0:
        total = min(total, args.max_frames)
    log(f"target {w}x{h} fps={fps} frames_to_process={total}")

    # Encode via ffmpeg/libx264 so the output is real h264 at the same spec.
    ff = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
         "-r", str(fps), "-i", "-",
         "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
         args.out],
        stdin=subprocess.PIPE,
    )

    swapped = 0
    passthrough = 0
    idx = 0
    t0 = time.time()
    frame_times = []
    while idx < total:
        ok, frame = cap.read()
        if not ok:
            break
        tf = time.time()
        faces = app.get(frame)
        face = largest_face(faces)
        if face is not None:
            frame = swapper.get(frame, face, src_face, paste_back=True)
            swapped += 1
        else:
            passthrough += 1
        frame_times.append(time.time() - tf)
        ff.stdin.write(frame.tobytes())
        idx += 1
        if idx % 20 == 0:
            avg = float(np.mean(frame_times[-20:]))
            log(f"progress {idx}/{total} swapped={swapped} passthrough={passthrough} "
                f"avg_last20={avg:.3f}s/frame elapsed={time.time() - t0:.1f}s")
    cap.release()
    ff.stdin.close()
    ff.wait()
    elapsed = time.time() - t0
    avg_all = float(np.mean(frame_times)) if frame_times else 0.0
    log(f"DONE frames={idx} swapped={swapped} passthrough={passthrough} "
        f"avg={avg_all:.3f}s/frame total={elapsed:.1f}s out={args.out}")


if __name__ == "__main__":
    main()
