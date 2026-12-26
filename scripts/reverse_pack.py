#!/usr/bin/env python3
"""逆推打包工具（自研，零依赖，仅标准库 + ffmpeg/ffprobe）。

子命令：
  inspect <视频> <输出目录>   硬数取证：meta.json / pts.json / 逐秒拼图 / 切镜候选
  segments <meta.json> [--cuts 切点帧,逗号分隔]  按 5-8 秒生成段切分表（同镜拆分共享 8-12 帧）
  sums <目录>                 生成 SHA256SUMS 清单
  verify <目录>               校验 SHA256SUMS，逐文件核对
  budget <台账json> <上限> [记一笔说明]  生成预算计数：超上限退出码 2
"""
import hashlib
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path


def run(*args):
    return subprocess.check_output([str(a) for a in args])


def probe(src):
    streams = json.loads(run("ffprobe", "-v", "error", "-show_streams",
                             "-of", "json", src))["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    times = [float(x.split(",")[0]) for x in run(
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "frame=best_effort_timestamp_time",
        "-of", "csv=p=0", src).decode().splitlines()
        if x and x[0] in "-0123456789"]
    rate = Fraction(v["avg_frame_rate"])
    meta = {
        "width": v["width"], "height": v["height"], "fps": str(rate),
        "frames": len(times),
        "duration": float(v.get("duration", len(times) / rate)),
        "video_codec": v["codec_name"],
        "audio_codecs": [s["codec_name"] for s in streams
                         if s["codec_type"] == "audio"],
        "cfr": all(abs(t - times[0] - i / float(rate)) < 0.002
                   for i, t in enumerate(times)),
        "rotation": [s["rotation"] for s in v.get("side_data_list", [])
                     if s.get("rotation")],
        "subtitle_streams": sum(s["codec_type"] == "subtitle" for s in streams),
        "sha256": hashlib.sha256(Path(src).read_bytes()).hexdigest(),
    }
    return meta, times


def inspect(src, outdir):
    d = Path(outdir)
    d.mkdir(parents=True, exist_ok=True)
    meta, times = probe(src)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    (d / "pts.json").write_text(json.dumps(times))
    run("ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src,
        "-vf", "fps=2,scale=320:-2,tile=4x5", "-q:v", "3", d / "sheet%04d.jpg")
    cuts = run("ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src,
               "-vf", r"scale=320:-2,select=gt(scene\,0.22),metadata=print:file=-",
               "-an", "-f", "null", "-")
    (d / "cuts.txt").write_bytes(cuts)
    print(json.dumps(meta, ensure_ascii=False))
    print("拼图/切镜候选已写入", d)


def plan_segments(meta, cut_frames):
    """切分生成段：keep 无缝覆盖全帧；input 含上下文约 5-8 秒；
    同一镜头内拆分共享 10 帧（8-12 区间内），切在镜头边界不重叠。"""
    n = meta["frames"]
    fps = float(Fraction(meta["fps"]))
    lo, hi, overlap = int(5 * fps), int(8 * fps), 10
    bounds = sorted({0, n, *[c for c in cut_frames if 0 < c < n]})
    # 先按镜头边界切 keep 单元，再合并过短、拆分过长
    units = [[bounds[i], bounds[i + 1]] for i in range(len(bounds) - 1)]
    merged = []
    for u in units:
        if merged and (merged[-1][1] - merged[-1][0]) + (u[1] - u[0]) <= hi \
                and (merged[-1][1] - merged[-1][0]) < lo:
            merged[-1][1] = u[1]
        else:
            merged.append(list(u))
    keeps = []
    for a, b in merged:
        while b - a > hi:
            keeps.append([a, a + hi])
            a += hi
        keeps.append([a, b])
    # 尾段过短并入前段（仍超 hi 则均分）
    if len(keeps) > 1 and keeps[-1][1] - keeps[-1][0] < lo // 2:
        keeps[-2][1] = keeps[-1][1]
        keeps.pop()
        a, b = keeps[-1]
        if b - a > hi:
            mid = (a + b) // 2
            keeps[-1:] = [[a, mid], [mid, b]]
    segs = []
    for i, (u, v) in enumerate(keeps):
        a = u
        if i > 0 and u not in bounds:  # 同镜拆分：向前共享 overlap 帧上下文
            a = max(0, u - overlap)
        segs.append({"id": "G%02d" % (i + 1), "input": [a, v], "keep": [u, v],
                     "input_seconds": round((v - a) / fps, 3),
                     "overlap_prev": (segs[-1]["input"][1] - a) if segs else 0})
    assert keeps[0][0] == 0 and keeps[-1][1] == n
    assert all(keeps[i][1] == keeps[i + 1][0] for i in range(len(keeps) - 1))
    return segs


def sums(d):
    d = Path(d)
    files = sorted(f for f in d.rglob("*")
                   if f.is_file() and f.name != "SHA256SUMS")
    (d / "SHA256SUMS").write_text("".join(
        hashlib.sha256(f.read_bytes()).hexdigest() + "  "
        + f.relative_to(d).as_posix() + "\n" for f in files))
    print("清单", len(files), "个文件 ->", d / "SHA256SUMS")


def verify(d):
    d = Path(d)
    bad = []
    for line in (d / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        f = d / name
        if not f.exists() or hashlib.sha256(f.read_bytes()).hexdigest() != digest:
            bad.append(name)
    print("校验", "全部通过" if not bad else "失败: " + ", ".join(bad))
    return 1 if bad else 0


def budget(path, cap, note=None):
    p = Path(path)
    ledger = json.loads(p.read_text()) if p.exists() else {"cap": cap, "spent": []}
    ledger["cap"] = cap
    if note:
        if len(ledger["spent"]) >= cap:
            print(f"预算已达上限 {cap}，停手报用户")
            return 2
        ledger["spent"].append(note)
        p.write_text(json.dumps(ledger, ensure_ascii=False, indent=2))
    print(f"预算 {len(ledger['spent'])}/{cap}（含返修）")
    return 0


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "inspect":
        inspect(args[0], args[1])
    elif cmd == "segments":
        meta = json.loads(Path(args[0]).read_text())
        cuts = []
        if "--cuts" in args:
            cuts = [int(x) for x in args[args.index("--cuts") + 1].split(",") if x]
        print(json.dumps(plan_segments(meta, cuts), ensure_ascii=False, indent=2))
    elif cmd == "sums":
        sums(args[0])
    elif cmd == "verify":
        sys.exit(verify(args[0]))
    elif cmd == "budget":
        sys.exit(budget(args[0], int(args[1]), args[2] if len(args) > 2 else None))
    else:
        print(__doc__)
        sys.exit(1)
