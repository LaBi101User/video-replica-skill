#!/usr/bin/env python3
"""white_model.py — 转绘式白模工具（2.5D 剪影版）

输入一条真人舞蹈 MP4，输出三样：
  1. <name>_silhouette.mp4  白色剪影视频：人物区域纯白、背景纯色灰，
     保留原时长/帧率/分辨率。用 MediaPipe SelfieSegmentation 出人物掩膜。
  2. <name>_skeleton.mp4    骨架连线视频：黑底 + MediaPipe Pose 33 点彩色连线。
  3. <name>_landmarks.json  每帧关节点（归一化 x/y + visibility），无检测帧为 null。

定位：这是「转绘式白模」——2.5D 剪影，只保留人物轮廓与姿态投影，
没有真 3D 的体积/深度/遮挡信息，与真 3D 白模（SMPL/Blender 重建）不是一回事。
适用：作 I2V 的姿势参考帧 / 参考视频层（轮廓跟得住、动作节奏可读），
不适用于需要深度与遮挡关系的 3D 动作重定向。

用法：
  python white_model.py INPUT.mp4 [--outdir DIR] [--t1 SECONDS] [--tag NAME]
"""
import argparse, json, os, sys
import numpy as np
import cv2
import mediapipe as mp

GRAY = 128  # 背景纯色灰

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--outdir", default=".")
    ap.add_argument("--t1", type=float, default=None, help="只处理前 N 秒")
    ap.add_argument("--tag", default=None)
    args = ap.parse_args()

    tag = args.tag or os.path.splitext(os.path.basename(args.input))[0]
    os.makedirs(args.outdir, exist_ok=True)
    sil_path = os.path.join(args.outdir, f"{tag}_silhouette.mp4")
    skel_path = os.path.join(args.outdir, f"{tag}_skeleton.mp4")
    lm_path = os.path.join(args.outdir, f"{tag}_landmarks.json")
    raw_sil = os.path.join(args.outdir, f"{tag}_silhouette_raw.mp4")
    raw_skel = os.path.join(args.outdir, f"{tag}_skeleton_raw.mp4")

    cap = cv2.VideoCapture(args.input)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    max_frames = int(args.t1 * fps) if args.t1 else total
    print(f"input {W}x{H} fps={fps} frames={total} -> processing {min(max_frames, total)}")

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    sil_out = cv2.VideoWriter(raw_sil, fourcc, fps, (W, H))
    skel_out = cv2.VideoWriter(raw_skel, fourcc, fps, (W, H))

    seg = mp.solutions.selfie_segmentation.SelfieSegmentation(model_selection=1)
    pose = mp.solutions.pose.Pose(static_image_mode=False, model_complexity=1,
                                  smooth_landmarks=True,
                                  min_detection_confidence=0.5,
                                  min_tracking_confidence=0.5)
    draw = mp.solutions.drawing_utils
    conns = mp.solutions.pose.POSE_CONNECTIONS

    prev_mask = None
    frames_json = []
    n_pose_ok = 0
    idx = 0
    while idx < max_frames:
        ok, img = cap.read()
        if not ok:
            break
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)

        # --- silhouette: segmentation mask -> white person on gray ---
        sres = seg.process(rgb)
        if sres.segmentation_mask is not None:
            m = sres.segmentation_mask.astype(np.float32)
            if prev_mask is not None:
                m = 0.5 * prev_mask + 0.5 * m  # temporal smoothing, less flicker
            prev_mask = m
            # clean small holes/specks
            hard = (m > 0.5).astype(np.uint8)
            hard = cv2.morphologyEx(hard, cv2.MORPH_CLOSE,
                                    np.ones((7, 7), np.uint8))
            hard = cv2.morphologyEx(hard, cv2.MORPH_OPEN,
                                    np.ones((5, 5), np.uint8))
            alpha = cv2.GaussianBlur(hard.astype(np.float32), (5, 5), 0)
            alpha = np.clip(alpha, 0, 1)[..., None]
        else:
            alpha = np.zeros((H, W, 1), np.float32)
        sil = (alpha * 255.0 + (1 - alpha) * GRAY).astype(np.uint8)
        sil_bgr = cv2.cvtColor(sil, cv2.COLOR_GRAY2BGR)
        sil_out.write(sil_bgr)

        # --- skeleton + landmarks json ---
        pres = pose.process(rgb)
        canvas = np.zeros((H, W, 3), np.uint8)
        if pres.pose_landmarks:
            n_pose_ok += 1
            draw.draw_landmarks(canvas, pres.pose_landmarks, conns,
                                draw.DrawingSpec(color=(0, 255, 255), thickness=2, circle_radius=3),
                                draw.DrawingSpec(color=(255, 0, 255), thickness=2, circle_radius=2))
            lm = [[float(p.x), float(p.y), float(p.visibility)]
                  for p in pres.pose_landmarks.landmark]
        else:
            lm = None
        skel_out.write(canvas)
        frames_json.append({"frame": idx, "t": round(idx / fps, 4), "landmarks": lm})
        idx += 1
        if idx % 60 == 0:
            print(f"  {idx}/{min(max_frames, total)} frames, pose_ok={n_pose_ok}")

    cap.release(); sil_out.release(); skel_out.release()
    seg.close(); pose.close()

    # re-encode to h264 for compatibility
    for raw, final in ((raw_sil, sil_path), (raw_skel, skel_path)):
        rc = os.system(f"ffmpeg -y -v error -i {raw} -c:v libx264 -pix_fmt yuv420p "
                       f"-movflags +faststart {final} && rm {raw}")
        if rc != 0:
            os.rename(raw, final)

    meta = {"source": os.path.abspath(args.input), "fps": fps, "width": W, "height": H,
            "frames": idx, "duration_s": round(idx / fps, 3),
            "pose_detected_frames": n_pose_ok,
            "method": "MediaPipe SelfieSegmentation (model_selection=1) mask, "
                      "temporal smoothing 0.5/0.5, morph close+open, feathered edge; "
                      "person=white(255), background=gray(128). "
                      "Pose: MediaPipe Pose complexity=1."}
    with open(lm_path, "w") as f:
        json.dump({"meta": meta, "frames": frames_json}, f)
    print(json.dumps(meta, indent=1))
    print(f"outputs: {sil_path} | {skel_path} | {lm_path}")

if __name__ == "__main__":
    main()
