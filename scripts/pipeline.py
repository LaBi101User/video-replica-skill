#!/usr/bin/env python3
"""video-replica-pipeline — 真人舞蹈复刻全自动流水线（本地段）

子命令（阶段）：
  dissect   本地样本 → 硬数/逐秒量化动作轴/BPM/景别坐标/运动学基线+最长死停
  prompt    按 SOP v3 模板组装 Flow 一镜生成提示词包（浏览器段的输入）
  qc        成片 → Gate 0 帧检清单 + 运动学筛对照基线 + 逐秒检查点帧图 → QC 报告
  assemble  换原片音轨 + 精确时长 + 720x1280 输出

设计纪律（SOP v3 定版）：
- 一切子进程非交互：ffmpeg 带 -y、stdin 关闭；失败带因非零退出，绝不静默挂死。
- 每阶段起止写 <workdir>/state.json，并向流水线 PROGRESS.md 追加心跳行。
- 基线与候选同管线同口径：共用 kinematic_screen.extract/metrics 与同一 longest_dead。
- 姿态提取需要 pose_env（MediaPipe）；若当前解释器缺 mediapipe，自动 re-exec 到 pose_env。
"""
import os, sys

PIPELINE_HOME = os.path.dirname(os.path.abspath(__file__))
# 仓库根目录：环境变量 VIDEO_REPLICA_HOME 优先，未设时取 scripts/ 的上一级
REPO_HOME = os.environ.get("VIDEO_REPLICA_HOME") or os.path.dirname(PIPELINE_HOME)
# 姿态提取环境（mediapipe+opencv）的解释器：环境变量 VIDEO_REPLICA_POSE_PY 优先，
# 未设时取 <仓库根>/pose_env/bin/python（按 README 在仓库根建的 venv）
POSE_ENV_PY = os.environ.get("VIDEO_REPLICA_POSE_PY") or os.path.join(REPO_HOME, "pose_env", "bin", "python")
# 运动学筛脚本：默认与本文件同目录（scripts/kinematic_screen.py），可用 VIDEO_REPLICA_KS_PATH 覆盖
KS_PATH = os.environ.get("VIDEO_REPLICA_KS_PATH") or os.path.join(PIPELINE_HOME, "kinematic_screen.py")
DEFAULT_PROGRESS = os.path.join(REPO_HOME, "PROGRESS.md")

def _ensure_pose_env():
    try:
        import mediapipe  # noqa: F401
        import cv2  # noqa: F401
        return
    except Exception:
        pass
    if os.path.exists(POSE_ENV_PY) and os.path.realpath(sys.executable) != os.path.realpath(POSE_ENV_PY):
        os.execv(POSE_ENV_PY, [POSE_ENV_PY, os.path.abspath(__file__)] + sys.argv[1:])
    sys.stderr.write("FATAL: mediapipe/cv2 不可用，且 pose_env python 不存在: %s\n" % POSE_ENV_PY)
    sys.exit(2)

_ensure_pose_env()

import argparse, json, math, subprocess, time
import numpy as np

# ---------------- 通用工具 ----------------

def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")

def run_cmd(cmd, timeout=600, what="cmd"):
    """非交互子进程：stdin 关闭、超时杀、失败带因抛错。"""
    try:
        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{what} 超时（>{timeout}s）: {' '.join(map(str, cmd[:4]))}...")
    if p.returncode != 0:
        tail = p.stderr.decode("utf-8", "replace")[-800:]
        raise RuntimeError(f"{what} 失败 rc={p.returncode}: {tail}")
    return p.stdout

def ffprobe(path):
    out = run_cmd(["ffprobe", "-v", "error", "-print_format", "json",
                   "-show_format", "-show_streams", path], timeout=60, what="ffprobe")
    d = json.loads(out)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), None)
    def fps_of(s):
        if not s:
            return None
        num, _, den = s.get("r_frame_rate", "0/1").partition("/")
        try:
            return round(float(num) / float(den or 1), 3)
        except Exception:
            return None
    return {
        "path": os.path.abspath(path),
        "duration_s": round(float(d["format"]["duration"]), 3) if "duration" in d.get("format", {}) else None,
        "size_bytes": int(d["format"].get("size", 0)),
        "video": None if not v else {"codec": v["codec_name"], "width": v["width"],
                                     "height": v["height"], "fps": fps_of(v)},
        "audio": None if not a else {"codec": a["codec_name"]},
    }

def heartbeat(workdir, progress_path, stage, status, detail=""):
    """阶段起止记账：workdir/state.json + 流水线 PROGRESS.md 心跳行。"""
    os.makedirs(workdir, exist_ok=True)
    sp = os.path.join(workdir, "state.json")
    state = {}
    if os.path.exists(sp):
        try:
            state = json.load(open(sp))
        except Exception:
            state = {}
    state.setdefault("stages", {})[stage] = {"status": status, "at": now_str(), "detail": detail}
    state["updated_at"] = now_str()
    json.dump(state, open(sp, "w"), indent=1, ensure_ascii=False)
    if progress_path:
        line = f"- [{now_str()}] stage={stage} status={status} workdir={workdir} {detail}\n"
        with open(progress_path, "a") as f:
            f.write(line)

def stage_wrap(args, stage, fn):
    wd = os.path.abspath(args.workdir)
    heartbeat(wd, args.progress, stage, "start")
    t0 = time.time()
    try:
        detail = fn()
    except Exception as e:
        heartbeat(wd, args.progress, stage, "failed", f"reason={e}")
        sys.stderr.write(f"[{stage}] FAILED: {e}\n")
        sys.exit(1)
    heartbeat(wd, args.progress, stage, "done", f"elapsed={time.time()-t0:.0f}s {detail or ''}")
    print(f"[{stage}] done in {time.time()-t0:.0f}s {detail or ''}")

def load_ks():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ks", KS_PATH)
    ks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ks)
    return ks

def longest_dead(ks, P, fps):
    """最长连续死停 + 逐秒腕速（与基线提取同一实现口径，基线与候选必须同管线同读法）。"""
    def series(i):
        s = P[:, i, :].copy()
        for c in range(2):
            col = s[:, c]; n = np.isnan(col)
            if n.all():
                return np.zeros((len(col), 2))
            col[n] = np.interp(np.flatnonzero(n), np.flatnonzero(~n), col[~n]); s[:, c] = col
        return s
    wrist = (series(15) + series(16)) / 2
    x = ks.smooth(wrist[:, 0]); y = ks.smooth(wrist[:, 1])
    sp = np.hypot(np.gradient(x) * fps, np.gradient(y) * fps)
    peak = np.percentile(sp, 99) if len(sp) else 0
    dead = sp < 0.08 * peak if peak > 0 else np.ones(len(sp), bool)
    best = cur = 0; bend = 0
    for i, d in enumerate(dead):
        cur = cur + 1 if d else 0
        if cur > best:
            best, bend = cur, i
    persec = [round(float(sp[int(s * fps):int((s + 1) * fps)].mean()), 3)
              for s in range(int(len(sp) // fps))]
    return {"longest_dead_s": round(best / fps, 3) if fps else None,
            "longest_dead_span": [round((bend - best + 1) / fps, 2), round(bend / fps, 2)] if fps else None,
            "wrist_speed_persec": persec}

def framing_from_landmarks(P):
    """景别/占位坐标：鼻/踝 y 中位、横向活动域、人物占高比（基线与候选同一读法）。"""
    def med(idx_list, coord):
        vals = []
        for i in idx_list:
            col = P[:, i, coord]
            col = col[~np.isnan(col)]
            if len(col):
                vals.append(np.median(col))
        return float(np.mean(vals)) if vals else None
    nose_y = med([0], 1)
    ankle_y = med([27, 28], 1)
    head_y = med([0, 2, 5, 7, 8], 1)
    xs = P[:, :, 0]
    xs = xs[~np.isnan(xs)]
    return {
        "nose_y": round(nose_y, 3) if nose_y is not None else None,
        "ankle_y": round(ankle_y, 3) if ankle_y is not None else None,
        "person_height_frac": round(ankle_y - head_y, 3) if (ankle_y is not None and head_y is not None) else None,
        "x_range": [round(float(np.percentile(xs, 1)), 3), round(float(np.percentile(xs, 99)), 3)] if len(xs) else None,
        "x_center": round(float(np.median(xs)), 3) if len(xs) else None,
    }

# ---------------- dissect ----------------

def estimate_bpm(wav_path):
    """谱通量自相关估 BPM（与 analyze_baseline.py 同法，numpy only）。"""
    import wave
    w = wave.open(wav_path)
    sr, nf = w.getframerate(), w.getnframes()
    audio = np.frombuffer(w.readframes(nf), dtype=np.int16).astype(np.float64) / 32768.0
    if w.getnchannels() == 2:
        audio = audio.reshape(-1, 2).mean(axis=1)
    w.close()
    hop, win = 512, 2048
    nwin = (len(audio) - win) // hop
    if nwin < 16:
        return {"bpm": None, "note": "音频太短，无法估 BPM"}
    env = np.zeros(nwin); prev = None
    for i in range(nwin):
        frame = audio[i * hop:i * hop + win] * np.hanning(win)
        mag = np.abs(np.fft.rfft(frame))
        if prev is not None:
            env[i] = np.sum(np.maximum(0, mag - prev))
        prev = mag
    env -= env.mean()
    fps_env = sr / hop
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    ac /= ac[0] + 1e-12
    lo_lag, hi_lag = int(fps_env * 60 / 200), int(fps_env * 60 / 60)
    seg = ac[lo_lag:hi_lag]
    lag = lo_lag + int(np.argmax(seg))
    bpm = 60 * fps_env / lag
    top = np.argsort(seg)[-5:][::-1]
    cands = [{"bpm": round(60 * fps_env / (lo_lag + int(t)), 1), "ac": round(float(seg[t]), 3)} for t in top]
    return {"bpm": round(float(bpm), 1), "candidates": cands,
            "note": "估计口径：基频与倍频接近时按动作密度取倍频；BPM 只作分段对齐参考，禁止写进提示词（技能 §二.12 暂停项）"}

def do_dissect(args):
    wd = os.path.abspath(args.workdir)
    src = os.path.abspath(args.video)
    if not os.path.exists(src):
        raise RuntimeError(f"样本不存在: {src}")
    work_video = src
    seg_note = "整片即目标段"
    if args.t0 is not None:
        t1 = args.t1 if args.t1 is not None else args.t0 + 15.0
        seg = os.path.join(wd, "seg.mp4")
        run_cmd(["ffmpeg", "-y", "-ss", f"{args.t0}", "-i", src, "-t", f"{t1 - args.t0}",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", seg],
                timeout=args.timeout, what="ffmpeg 切段")
        work_video = seg
        seg_note = f"切段 {args.t0}–{t1}s → seg.mp4（精确重编码）"
    spec = ffprobe(work_video)
    # 音轨 → wav（BPM 用）
    wav = os.path.join(wd, "seg_audio.wav")
    if spec["audio"]:
        run_cmd(["ffmpeg", "-y", "-i", work_video, "-vn", "-ac", "1", "-ar", "44100", wav],
                timeout=args.timeout, what="ffmpeg 抽音轨")
        bpm = estimate_bpm(wav)
    else:
        bpm = {"bpm": None, "note": "样本无音轨"}
    # 姿态提取 → 基线（与 qc 同管线同口径）
    ks = load_ks()
    P, fps = ks.extract(work_video, 0.0, None)
    if len(P) < int(fps * 2):
        raise RuntimeError(f"姿态提取帧数过少: {len(P)} 帧")
    base = ks.metrics(P, fps)
    base.update(longest_dead(ks, P, fps))
    base["frames"] = int(len(P)); base["fps"] = fps
    framing = framing_from_landmarks(P)
    # 逐秒髋位（势谱量化骨架：先沉后起/最低点）
    hip = np.nanmean(np.stack([P[:, 23, 1], P[:, 24, 1]]), axis=0)
    hip_persec = [round(float(np.nanmean(hip[int(s * fps):int((s + 1) * fps)])), 3)
                  for s in range(int(len(hip) // fps))]
    # 分段点候选（全身速度局部极小；v3 仅作乐句参考，一镜路线不切分）
    wrist = np.nanmean(np.stack([P[:, 15, :], P[:, 16, :]]), axis=0)
    def fill(a):
        n = np.isnan(a)
        if n.any() and not n.all():
            a[n] = np.interp(np.flatnonzero(n), np.flatnonzero(~n), a[~n])
        return a
    wsp = np.hypot(np.gradient(ks.smooth(fill(wrist[:, 0].copy()))) * fps,
                   np.gradient(ks.smooth(fill(wrist[:, 1].copy()))) * fps)
    hsp = np.hypot(np.gradient(ks.smooth(fill(hip.copy()))) * fps, 0)
    body = ks.smooth(wsp + hsp, 7)
    minima = []
    for i in range(2, len(body) - 2):
        if body[i] == min(body[i - 2:i + 3]):
            minima.append({"t": round(i / fps, 2), "body_speed": round(float(body[i]), 3)})
    # 逐秒帧图（动作轴/势谱语义标注的看图材料）
    frames_dir = os.path.join(wd, "dissect_frames")
    os.makedirs(frames_dir, exist_ok=True)
    dur = spec["duration_s"] or 0
    for s in range(int(dur)):
        out = os.path.join(frames_dir, f"sec_{s:02d}.jpg")
        if not os.path.exists(out):
            run_cmd(["ffmpeg", "-y", "-ss", f"{s + 0.5}", "-i", work_video,
                     "-frames:v", "1", "-q:v", "4", out], timeout=120, what="ffmpeg 抽帧")
    sheet = os.path.join(wd, "dissect_sheet.jpg")
    run_cmd(["ffmpeg", "-y", "-i", work_video, "-vf",
             f"fps=1,scale=240:-1,tile={min(int(dur), 5)}x{math.ceil(int(dur) / 5)}",
             "-frames:v", "1", "-q:v", "4", sheet], timeout=300, what="ffmpeg 拼图")
    out = {
        "stage": "dissect", "at": now_str(), "source": src, "work_video": work_video,
        "segment_note": seg_note, "spec": spec, "bpm": bpm, "framing": framing,
        "baseline": base, "hip_y_persec": hip_persec,
        "phrase_minima_candidates": minima,
        "artifacts": {"frames_dir": frames_dir, "sheet": sheet, "audio_wav": wav if spec["audio"] else None},
        "todo_for_orchestrator": "逐秒动作轴与势谱五维的语义命名须由编排者看 dissect_sheet.jpg 后填入 DISSECT.md（机器只给量化骨架，不编造语义）",
    }
    json.dump(out, open(os.path.join(wd, "dissect.json"), "w"), indent=1, ensure_ascii=False)
    md = [f"# DISSECT — {os.path.basename(src)}", "",
          f"- 段：{seg_note}；时长 {spec['duration_s']}s；{spec['video']}；音轨 {spec['audio']}",
          f"- BPM（估计）：{bpm.get('bpm')}（口径见 dissect.json；禁止写进提示词）",
          f"- 景别：人物占高比 {framing['person_height_frac']}｜鼻 y {framing['nose_y']}｜踝 y {framing['ankle_y']}｜横向域 {framing['x_range']} 中心 {framing['x_center']}",
          f"- 基线：腕均速 {base['wrist_mean_speed']:.3f}｜死停比 {base['wrist_dead_frac']:.3f}｜acc p95 {base['wrist_acc_p95']:.2f}｜jerk {base['wrist_jerk_p95_norm']:.2f}｜速度峰 {base['wrist_speed_peaks']}｜腕行程 {base['wrist_y_range']:.3f}｜髋行程 {base['hip_y_range']:.3f}",
          f"- 最长连续死停（腕）：{base['longest_dead_s']}s @ {base['longest_dead_span']}（判读须结合髋动，防顿势误杀）",
          f"- 逐秒腕速：{base['wrist_speed_persec']}",
          f"- 逐秒髋 y：{hip_persec}（越低越沉；找先沉后起与最低点）",
          f"- 乐句极小点候选（仅参考）：{[(m['t'], m['body_speed']) for m in minima]}",
          "", "## 逐秒动作轴（待编排者看图填写）", "",
          "| 秒 | 动作（流经式写法） | 蓄-发-收 | 重心/被动跟随 |", "|---|---|---|---|"]
    for s in range(int(dur)):
        md.append(f"| {s}–{s + 1} |  |  |  |")
    md += ["", "## 势谱五维（待填写）", "", "- 重力接地：", "- 因果传力：", "- 变速张力：",
           "- 视线先导：", "- 从动匹配：", ""]
    open(os.path.join(wd, "DISSECT.md"), "w").write("\n".join(md))
    return f"baseline wrist={base['wrist_mean_speed']:.3f} dead={base['wrist_dead_frac']:.3f} longest_dead={base['longest_dead_s']}s bpm={bpm.get('bpm')}"

# ---------------- prompt ----------------

PROMPT_TEMPLATE = """{scene_line}
The dancer is: {character}
She performs one continuous {duration}-second dance phrase in a single unbroken take — no cuts, no pose holds, no freezing. The movement is one flowing stream driven by weight shifts: {action_flow}
Dynamics throughout: she dips and gathers before every rise and jump (down before up), her torso leads and her hands follow half a beat behind, every landing absorbs softly and rebounds straight into the next move, her long hair and skirt trail each change of direction with a slight delay and with amplitude proportional to the force of the move. Speed keeps changing — slow gathering, sharp bursts, sudden stops that still breathe with a tiny recoil — never a constant even pace. Her gaze leads each turn of the head. In the final second she is still mid-motion at full energy ({ending_clause}); she does not settle into a still pose before the end.
Negative: pose-to-pose movement, robotic stops, frozen moments, constant speed, sliding feet, floating, morphing limbs, extra fingers.
All left and right are from the viewer's perspective."""

def do_prompt(args):
    wd = os.path.abspath(args.workdir)
    dj = os.path.join(wd, "dissect.json")
    if not os.path.exists(dj):
        raise RuntimeError("缺 dissect.json：先跑 dissect 阶段")
    d = json.load(open(dj))
    if args.character_file:
        character = open(args.character_file).read().strip()
    elif args.character:
        character = args.character.strip()
    else:
        raise RuntimeError("必须给 --character-file 或 --character（人物定版描述，逐字复用、不许改写）")
    if args.actions_file:
        action_flow = open(args.actions_file).read().strip()
    elif args.actions:
        action_flow = args.actions.strip()
    else:
        raise RuntimeError("必须给 --actions-file 或 --actions（连绵动作流文本，源自 DISSECT 逐秒动作轴）")
    duration = int(round(d["spec"]["duration_s"]))
    framing = d.get("framing", {})
    height_frac = framing.get("person_height_frac")
    scene_line = args.scene or (
        "A young woman dances in one fixed wide shot, full body always in frame, camera locked off. "
        + (f"She occupies about {round(height_frac * 100)}% of the frame height. " if height_frac else ""))
    ending = args.ending or "finishing a turn with hair still swinging"
    text = PROMPT_TEMPLATE.format(scene_line=scene_line.strip(), character=character,
                                  duration=duration, action_flow=action_flow, ending_clause=ending)
    pkg = {
        "stage": "prompt", "at": now_str(),
        "route": "Google Flow / Omni 1.2 Flash（成片主路线，SOP v3）",
        "settings": {"model": "Omni 1.2 Flash", "aspect": "9:16", "duration_s": duration,
                     "takes": 1, "candidates_required": 2,
                     "note": "时长由提示词+确认卡锁定（面板无独立 15s 选项）；候选 ≥2 条，逐条下载回本地跑 qc 择优"},
        "points_estimate": {"per_candidate_720p_15s": 60, "balance_note": "以提交时确认卡为准；生成前余额不足 <2 条候选成本时停手报用户"},
        "references_to_upload": ["人物六面图（身份/服装）", "首帧图（动作中途动态帧起手，非摆拍定格）"],
        "prompt_text": text,
        "phrase_minima_reference_only": d.get("phrase_minima_candidates"),
        "phrase_note": "乐句极小点只作编舞理解参考，一镜路线禁止据此切分生成",
        "browser_segment_contract": "浏览器段照 settings 生成 candidates_required 条候选，逐条下载回样本工作区 candidates/ 后，对每条跑 qc；qc 不过按 QC 报告 diagnosis 改提示词重抽（同段同法 ≤2 次），全灭才报用户",
    }
    json.dump(pkg, open(os.path.join(wd, "prompt_package.json"), "w"), indent=1, ensure_ascii=False)
    md = ["# PROMPT PACKAGE（Flow 浏览器段输入）", "",
          f"- 路线：{pkg['route']}｜设置：{pkg['settings']}",
          f"- 积分估计：{pkg['points_estimate']}", "",
          "## 提示词原文（逐字发送，不改写）", "", text, ""]
    open(os.path.join(wd, "prompt_package.md"), "w").write("\n".join(md))
    return f"duration={duration}s chars={len(text)}"

# ---------------- qc ----------------

# v3 初始判定带（由 2026-12-09 实证锚定；明示：初始带、待已标注样本 ROC 校准后收紧，技能 §二.12）
BANDS = {
    "wrist_mean_speed_ratio": (0.75, 1.35, 0.60, 1.60),   # (pass_lo, pass_hi, warn_lo, warn_hi)
    "wrist_acc_p95_ratio": (0.55, 1.60, 0.40, 2.00),
    "wrist_jerk_p95_norm_ratio": (0.55, 1.80, 0.40, 2.20),
    "wrist_dead_frac_absdiff": 0.12,                       # 绝对差通过线；>0.18 FAIL
    "wrist_speed_peaks_absdiff": 3,
    "range_ratio": (0.60, 1.60, 0.45, 1.90),               # 腕/髋行程（景别敏感，景别差 >10% 时降为参考）
    "longest_dead_slack_s": 0.6,                           # 候选最长死停 ≤ 基线 + slack 且 ≤2.0s
    "longest_dead_hard_s": 2.0,
}

DIAGNOSIS = {
    "longest_dead": "死停过长/锚图吸附嫌疑：删该姿势的锚图与定格措辞，动作改写为「流经」，加「余势化入下一动作、不停顿」；该段同法重抽 ≤2 次",
    "ending_dead": "结尾提前收势：提示词末尾加「最后一秒仍在转身/动作中途结束、全程能量不降」，禁止以站定 pose 收尾",
    "jerk_low": "jerk 偏低＝果冻匀速：加速度反差物理语义（急停骤起、慢蓄快甩、干脆顿点），删匀速连绵类措辞的权重",
    "jerk_high": "jerk 过高＝抽搐/瞬移嫌疑：查 Gate 0 穿模融手；提示词删冲突的串行微动作罗列，动作流改粗粒度",
    "dead_frac_high": "死停比偏高：整体动作流加密（减少静态过渡），首帧改动作中途动态帧起手并写明第 0 帧初速度方向",
    "speed_low": "平均速度远低于原片＝动作缩水：强动词档加密、放大动作幅度措辞（大步幅/大幅摆臂），查景别是否过远",
    "peaks_off": "速度峰错位/缺失：对照原片逐秒腕速曲线，把爆发点写回对应秒位（物理语义，不写 BPM 数字）",
    "framing_off": "景别偏离原片：首帧重出对齐人物占高比（±5% 内），提示词写明人物占画面高度比例与固定机位",
    "gate0_visual": "Gate 0 视觉项未过：按帧号定位硬伤（穿模/融手/转身反转/滑步），该候选直接淘汰，不许修补拼接救片",
}

def _band_ratio(name, val, ref):
    if ref in (None, 0) or val is None:
        return None, "SKIP"
    r = val / ref
    plo, phi, wlo, whi = BANDS[name]
    st = "PASS" if plo <= r <= phi else ("WARN" if wlo <= r <= whi else "FAIL")
    return round(r, 3), st

def do_qc(args):
    import cv2
    wd = os.path.abspath(args.workdir)
    cand = os.path.abspath(args.video)
    if not os.path.exists(cand):
        raise RuntimeError(f"候选不存在: {cand}")
    dj = args.baseline or os.path.join(wd, "dissect.json")
    if not os.path.exists(dj):
        raise RuntimeError(f"缺基线 dissect.json: {dj}（先跑 dissect）")
    d = json.load(open(dj))
    base = d["baseline"]; orig_video = d["work_video"]
    outdir = os.path.join(wd, "qc", os.path.splitext(os.path.basename(cand))[0])
    os.makedirs(outdir, exist_ok=True)
    spec = ffprobe(cand)
    checks = []
    def add(name, status, detail):
        checks.append({"name": name, "status": status, "detail": detail})
    # ---- 规格门 ----
    dur_ref = d["spec"]["duration_s"]
    if spec["duration_s"] is None or abs(spec["duration_s"] - dur_ref) > 0.30:
        add("spec_duration", "FAIL", f"候选 {spec['duration_s']}s vs 原段 {dur_ref}s（容差 0.30s）")
    else:
        add("spec_duration", "PASS", f"{spec['duration_s']}s vs {dur_ref}s")
    # ---- Gate 0 自动子项：黑帧/冻结帧 ----
    cap = cv2.VideoCapture(cand)
    fps_c = cap.get(cv2.CAP_PROP_FPS) or 24.0
    prev = None; black = 0; total = 0; frozen_runs = []; run = 0
    gray_small = []
    while True:
        ok, img = cap.read()
        if not ok:
            break
        total += 1
        g = cv2.cvtColor(cv2.resize(img, (90, 160)), cv2.COLOR_BGR2GRAY)
        if float(g.mean()) < 6:
            black += 1
        gray_small.append(g.astype(np.float32))
        if prev is not None:
            if float(np.mean(np.abs(g.astype(np.float32) - prev))) < 0.35:
                run += 1
            else:
                if run >= int(fps_c * 0.8):
                    frozen_runs.append(round(run / fps_c, 2))
                run = 0
        prev = g.astype(np.float32)
    cap.release()
    if run >= int(fps_c * 0.8):
        frozen_runs.append(round(run / fps_c, 2))
    if black > 0:
        add("gate0_black_frames", "FAIL", f"黑帧 {black}/{total}")
    else:
        add("gate0_black_frames", "PASS", f"0 黑帧 / {total} 帧")
    if frozen_runs:
        add("gate0_frozen_runs", "FAIL", f"疑似冻结段（帧差≈0）: {frozen_runs} 秒")
    else:
        add("gate0_frozen_runs", "PASS", "无 ≥0.8s 冻结段")
    # ---- Gate 0 帧检清单（逐秒帧图，视觉项由编排者逐帧过） ----
    g0dir = os.path.join(outdir, "gate0_frames")
    os.makedirs(g0dir, exist_ok=True)
    dur = spec["duration_s"] or dur_ref
    for s in range(int(dur * 2)):
        t = s * 0.5 + 0.25
        if t >= dur:
            break
        run_cmd(["ffmpeg", "-y", "-ss", f"{t}", "-i", cand, "-frames:v", "1", "-q:v", "4",
                 os.path.join(g0dir, f"g0_{t:05.2f}.jpg")], timeout=120, what="ffmpeg Gate0 抽帧")
    sheet0 = os.path.join(outdir, "gate0_sheet.jpg")
    run_cmd(["ffmpeg", "-y", "-i", cand, "-vf", "fps=2,scale=180:-1,tile=6x6",
             "-frames:v", "1", "-q:v", "4", sheet0], timeout=300, what="ffmpeg Gate0 拼图")
    add("gate0_visual_review", "PENDING_AGENT",
        f"逐 0.5s 帧图在 {g0dir}，拼图 {sheet0}；编排者须逐帧查：穿模/融手/多指/转身反转/肢体互换/明显滑步/换脸/服装跳变——任一命中即 FAIL（diagnosis: gate0_visual）")
    # ---- 运动学筛（同管线） ----
    ks = load_ks()
    P, fps = ks.extract(cand, 0.0, None)
    m = ks.metrics(P, fps)
    m.update(longest_dead(ks, P, fps))
    m["frames"] = int(len(P)); m["fps"] = fps
    framing_c = framing_from_landmarks(P)
    framing_delta = None
    if framing_c["person_height_frac"] and d["framing"]["person_height_frac"]:
        framing_delta = round(framing_c["person_height_frac"] / d["framing"]["person_height_frac"] - 1, 3)
    diag = []
    for key, band in (("wrist_mean_speed", "wrist_mean_speed_ratio"),
                      ("wrist_acc_p95", "wrist_acc_p95_ratio"),
                      ("wrist_jerk_p95_norm", "wrist_jerk_p95_norm_ratio")):
        r, st = _band_ratio(band, m[key], base[key])
        add(f"kin_{key}", st, f"候选 {m[key]:.3f} vs 基线 {base[key]:.3f}，比值 {r}")
        if st == "FAIL":
            diag.append("jerk_low" if key == "wrist_jerk_p95_norm" and r < 1 else
                        "jerk_high" if key == "wrist_jerk_p95_norm" else
                        "speed_low" if key == "wrist_mean_speed" and r < 1 else "peaks_off")
        elif st == "WARN" and key == "wrist_jerk_p95_norm" and r < 1:
            diag.append("jerk_low")
    dd = abs(m["wrist_dead_frac"] - base["wrist_dead_frac"])
    st = "PASS" if dd <= BANDS["wrist_dead_frac_absdiff"] else ("WARN" if dd <= 0.18 else "FAIL")
    add("kin_wrist_dead_frac", st, f"候选 {m['wrist_dead_frac']:.3f} vs 基线 {base['wrist_dead_frac']:.3f}，绝对差 {dd:.3f}")
    if st != "PASS":
        diag.append("dead_frac_high")
    pd_ = abs(m["wrist_speed_peaks"] - base["wrist_speed_peaks"])
    st = "PASS" if pd_ <= BANDS["wrist_speed_peaks_absdiff"] else "WARN"
    add("kin_wrist_speed_peaks", st, f"候选 {m['wrist_speed_peaks']} vs 基线 {base['wrist_speed_peaks']}（峰数只作参考，峰位对齐看逐秒曲线）")
    range_sensitive = framing_delta is not None and abs(framing_delta) > 0.10
    for key in ("wrist_y_range", "hip_y_range"):
        r, st = _band_ratio("range_ratio", m[key], base[key])
        if range_sensitive and st != "PASS":
            st = "WARN"
        add(f"kin_{key}", st, f"候选 {m[key]:.3f} vs 基线 {base[key]:.3f}，比值 {r}" + ("（景别差 >10%，行程指标降为参考）" if range_sensitive else ""))
    ld_ok = m["longest_dead_s"] <= base["longest_dead_s"] + BANDS["longest_dead_slack_s"] and m["longest_dead_s"] <= BANDS["longest_dead_hard_s"]
    # 结尾死停专项（2026-12-09 Flow 版实证教训）
    ending_dead = (m["longest_dead_span"] and m["longest_dead_span"][1] >= dur - 0.35
                   and m["longest_dead_s"] >= 0.8)
    add("kin_longest_dead", "PASS" if ld_ok else "FAIL",
        f"候选 {m['longest_dead_s']}s @ {m['longest_dead_span']} vs 基线 {base['longest_dead_s']}s @ {base['longest_dead_span']}（判读结合髋动防顿势误杀）")
    if not ld_ok:
        diag.append("longest_dead")
    if ending_dead:
        add("kin_ending_liveness", "FAIL", f"最长死停落在结尾 {m['longest_dead_span']}（≥0.8s 且收于片尾 0.35s 内）＝提前收势")
        diag.append("ending_dead")
    else:
        add("kin_ending_liveness", "PASS", "结尾无 ≥0.8s 死停收尾")
    if framing_delta is not None:
        st = "PASS" if abs(framing_delta) <= 0.05 else ("WARN" if abs(framing_delta) <= 0.15 else "FAIL")
        add("framing_height_frac", st, f"候选人物占高比 {framing_c['person_height_frac']} vs 原片 {d['framing']['person_height_frac']}，差 {framing_delta:+.1%}")
        if st != "PASS":
            diag.append("framing_off")
    # ---- 逐秒检查点帧图（形检材料：候选 vs 原片并排） ----
    ckdir = os.path.join(outdir, "checkpoints")
    os.makedirs(ckdir, exist_ok=True)
    for s in range(int(dur)):
        for tag, path in (("cand", cand), ("orig", orig_video)):
            run_cmd(["ffmpeg", "-y", "-ss", f"{s + 0.5}", "-i", path, "-frames:v", "1",
                     "-q:v", "4", os.path.join(ckdir, f"sec_{s:02d}_{tag}.jpg")],
                    timeout=120, what="ffmpeg 检查点抽帧")
    add("form_checkpoints", "PENDING_AGENT",
        f"逐秒并排帧在 {ckdir}（sec_XX_cand/orig）；编排者按 DISSECT 逐秒动作轴核对：动作在位/时序/手形落点/朝向，结论写入 QC 报告后才许交付")
    # ---- 裁决 ----
    fails = [c for c in checks if c["status"] == "FAIL"]
    warns = [c for c in checks if c["status"] == "WARN"]
    pending = [c for c in checks if c["status"] == "PENDING_AGENT"]
    verdict = "FAIL" if fails else ("PASS_WITH_WARNINGS" if warns else "PASS")
    if pending and verdict == "PASS":
        verdict = "PASS_PENDING_VISUAL"
    report = {"stage": "qc", "at": now_str(), "candidate": cand, "spec": spec,
              "baseline_source": dj, "candidate_metrics": m, "baseline_metrics": base,
              "framing_candidate": framing_c, "checks": checks, "verdict": verdict,
              "diagnosis": [{"key": k, "advice": DIAGNOSIS[k]} for k in dict.fromkeys(diag)],
              "delivery_gate": "verdict 非 FAIL 且 Gate 0 视觉项与逐秒形检均由编排者签核后，才许 assemble+交付；未过完整品控不许交付（SOP v3 硬门）"}
    json.dump(report, open(os.path.join(outdir, "qc_report.json"), "w"), indent=1, ensure_ascii=False)
    lines = [f"# QC REPORT — {os.path.basename(cand)}", "",
             f"- 裁决：**{verdict}**（FAIL 项 {len(fails)}｜WARN 项 {len(warns)}｜待人工签核 {len(pending)}）",
             f"- 规格：{spec['video']}｜{spec['duration_s']}s｜音轨 {spec['audio']}", "",
             "| 检查项 | 结果 | 明细 |", "|---|---|---|"]
    for c in checks:
        lines.append(f"| {c['name']} | {c['status']} | {c['detail']} |")
    lines += ["", "## 候选 vs 基线（同管线）", "",
              "| 指标 | 候选 | 基线 |", "|---|---|---|"]
    for k in ("wrist_mean_speed", "wrist_dead_frac", "wrist_acc_p95", "wrist_jerk_p95_norm",
              "wrist_speed_peaks", "wrist_y_range", "hip_y_range", "longest_dead_s"):
        lines.append(f"| {k} | {m[k]} | {base[k]} |")
    lines.append(f"\n- 候选逐秒腕速：{m['wrist_speed_persec']}")
    lines.append(f"- 基线逐秒腕速：{base['wrist_speed_persec']}")
    if report["diagnosis"]:
        lines += ["", "## 诊断与重抽处方（自动处置）", ""]
        for dg in report["diagnosis"]:
            lines.append(f"- `{dg['key']}`：{dg['advice']}")
    lines += ["", f"交付门：{report['delivery_gate']}", ""]
    open(os.path.join(outdir, "QC_REPORT.md"), "w").write("\n".join(lines))
    return f"verdict={verdict} wrist={m['wrist_mean_speed']:.3f} dead={m['wrist_dead_frac']:.3f} longest_dead={m['longest_dead_s']}s report={outdir}/QC_REPORT.md"

# ---------------- assemble ----------------

def do_assemble(args):
    wd = os.path.abspath(args.workdir)
    cand = os.path.abspath(args.video)
    audio_src = os.path.abspath(args.audio_from)
    out = os.path.abspath(args.out or os.path.join(wd, "final.mp4"))
    for p, what in ((cand, "成片候选"), (audio_src, "原片音轨源")):
        if not os.path.exists(p):
            raise RuntimeError(f"{what}不存在: {p}")
    aspec = ffprobe(audio_src)
    cspec = ffprobe(cand)
    if not aspec["audio"]:
        raise RuntimeError(f"音轨源无音轨: {audio_src}")
    duration = args.duration or aspec["duration_s"]
    if duration is None:
        raise RuntimeError("无法确定目标时长")
    # 生成片段可能自带音频流：一律丢弃，只用原片音轨（技能 §二.8 画幅/音频前置纪律）
    run_cmd(["ffmpeg", "-y", "-i", cand, "-i", audio_src,
             "-map", "0:v:0", "-map", "1:a:0", "-t", f"{duration}",
             "-vf", "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
             "-c:a", "aac", "-b:a", "160k", "-shortest", out],
            timeout=args.timeout, what="ffmpeg 组装")
    fin = ffprobe(out)
    if fin["video"]["width"] != 720 or fin["video"]["height"] != 1280:
        raise RuntimeError(f"组装后规格不对: {fin['video']}")
    if abs(fin["duration_s"] - duration) > 0.10:
        raise RuntimeError(f"组装后时长偏差过大: {fin['duration_s']} vs {duration}")
    if not fin["audio"]:
        raise RuntimeError("组装后无音轨")
    json.dump({"stage": "assemble", "at": now_str(), "out": out, "spec": fin,
               "from_candidate": cand, "audio_from": audio_src},
              open(os.path.join(wd, "assemble.json"), "w"), indent=1, ensure_ascii=False)
    return f"out={out} {fin['duration_s']}s 720x1280 candidate_was={cspec['duration_s']}s"

# ---------------- main ----------------

def main():
    ap = argparse.ArgumentParser(description="真人舞蹈复刻全自动流水线（本地段）")
    ap.add_argument("--progress", default=DEFAULT_PROGRESS, help="流水线 PROGRESS.md 路径")
    sub = ap.add_subparsers(dest="stage", required=True)

    p = sub.add_parser("dissect"); p.add_argument("--video", required=True)
    p.add_argument("--workdir", required=True)
    p.add_argument("--t0", type=float, default=None); p.add_argument("--t1", type=float, default=None)
    p.add_argument("--timeout", type=int, default=1200)

    p = sub.add_parser("prompt"); p.add_argument("--workdir", required=True)
    p.add_argument("--character-file"); p.add_argument("--character")
    p.add_argument("--actions-file"); p.add_argument("--actions")
    p.add_argument("--scene"); p.add_argument("--ending")

    p = sub.add_parser("qc"); p.add_argument("--video", required=True)
    p.add_argument("--workdir", required=True); p.add_argument("--baseline")
    p.add_argument("--timeout", type=int, default=1800)

    p = sub.add_parser("assemble"); p.add_argument("--video", required=True)
    p.add_argument("--audio-from", required=True); p.add_argument("--workdir", required=True)
    p.add_argument("--out"); p.add_argument("--duration", type=float, default=None)
    p.add_argument("--timeout", type=int, default=1200)

    args = ap.parse_args()
    fn = {"dissect": do_dissect, "prompt": do_prompt, "qc": do_qc, "assemble": do_assemble}[args.stage]
    stage_wrap(args, args.stage, lambda: fn(args))

if __name__ == "__main__":
    main()
