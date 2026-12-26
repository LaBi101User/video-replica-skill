#!/usr/bin/env python3
"""分层合成小工具（自研）：锁定机位空镜底图 + 程序化环境粒子层逐帧合成。
路线：底图全程不动（机位死锁），风/雪/雨/尘为独立图层按连续风场逐帧绘制，
不扭曲底图。用法：
  layer_fx.py plate.png out.mp4 --seconds 2 --fps 24 --fx snow --wind 30 --count 400
自测判据：输出帧数=seconds*fps；抽帧与底图差分只出现在粒子像素（底图零漂移）。
"""
import argparse, math, random, subprocess, sys
from PIL import Image, ImageDraw

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plate"); ap.add_argument("out")
    ap.add_argument("--seconds", type=float, default=2)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--fx", choices=["snow", "rain", "dust"], default="snow")
    ap.add_argument("--wind", type=float, default=30, help="水平风速 px/s")
    ap.add_argument("--count", type=int, default=400)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    plate = Image.open(a.plate).convert("RGB")
    W, H = plate.size
    rng = random.Random(a.seed)
    # 粒子：深度分层（近大远小、近快远慢），共享同一风场、按深度延迟响应
    parts = []
    for _ in range(a.count):
        depth = rng.random() ** 1.5            # 0 远 1 近
        parts.append(dict(x=rng.uniform(0, W), y=rng.uniform(0, H), d=depth,
                          phase=rng.uniform(0, 6.28), sway=rng.uniform(6, 22)))
    fall = {"snow": 55, "rain": 620, "dust": 14}[a.fx]
    total = round(a.seconds * a.fps)
    ff = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(a.fps), "-i", "-",
         "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", a.out],
        stdin=subprocess.PIPE)
    for f in range(total):
        t = f / a.fps
        frame = plate.copy()                    # 底图逐帧原样复用，零扭曲
        dr = ImageDraw.Draw(frame, "RGBA")
        for p in parts:
            speed = fall * (0.35 + 0.65 * p["d"])
            y = (p["y"] + speed * t) % (H + 20) - 10
            x = (p["x"] + a.wind * (0.3 + 0.7 * p["d"]) * t
                 + math.sin(t * 1.7 + p["phase"]) * p["sway"] * p["d"]) % (W + 20) - 10
            r = 0.8 + 2.6 * p["d"]
            alpha = int(70 + 160 * p["d"])
            if a.fx == "rain":
                dr.line([x, y, x - a.wind * 0.02, y - 14 - 16 * p["d"]],
                        fill=(200, 220, 240, alpha), width=max(1, round(r * 0.7)))
            elif a.fx == "dust":
                dr.ellipse([x - r, y - r, x + r, y + r], fill=(255, 240, 200, alpha // 2))
            else:
                dr.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, alpha))
        ff.stdin.write(frame.tobytes())
    ff.stdin.close(); ff.wait()
    if ff.returncode != 0:
        sys.exit(f"ffmpeg 失败 rc={ff.returncode}")
    print(f"OK {a.out} {W}x{H} {a.fps}fps {total}帧 fx={a.fx} 粒子={a.count}")

if __name__ == "__main__":
    main()
