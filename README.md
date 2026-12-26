# video-replica

从参考视频拆解动作、镜头与节奏，复刻成由新出演者表演的同构视频的完整产线。出演者可以是真人形象、虚拟人或动画角色。

本仓库是一个 Agent Skill（SKILL.md 规范），可被 AI 助手直接加载执行。
筛片 → 拆片 → 人物定版 → 生成 → 品控 → 组装，另带一条本地换脸后备路线。

核心理念（多条实证片打磨出的定版）：

- **势先于形**：真人感来自运动学（重心、加速度、连绵劲路），不是来自画面精致度；验收先过势、再过形
- **一镜到底优先**：最长单段连续生成，拼接同时放大卡顿感与人物不一致
- **品控是硬门**：未过完整品控（硬伤熔断＋运动学对账＋逐秒形检＋≥2 候选择优）不许交付
- **成本靠纪律**：金丝雀草稿先行、首帧实测门、单条止损线——不靠砍候选数省钱

技能正本是 [`SKILL.md`](SKILL.md)（给 AI 助手/编排者读的全流程规范），
完整 SOP 与实证复盘在 [`references/SOP_v3.md`](references/SOP_v3.md)。


## 2026-12-26 更新：从复刻产线升级为完整视频生产 SOP

技能正文重组为一条主线（195 行）：总则红线 → 输入归类与定规格 → 人物卡协议 →
爆款结构模板 → 分镜与提示词写法 → 生成 → 质检 → 复刻/逆推 → 交付。

新增能力：

- **人物卡协议**：丢一张图生成五视图定妆人物卡（锚点表含非对称标记、逐格验收、
  漂移卡不进视频），卡锁角色跨镜跨服装保持一致
- **爆款结构**：钩子 ≤1.3 秒、每 2–3 秒一变化卡重拍、约 80% 爆点、结尾定格
- **视频逆推**：任意视频 → 硬数取证/切镜/分镜表/BPM 卡点/锚点提取 → 逆推完整
  提示词 → 换人物复刻 → 逐秒对照质检（`scripts/reverse_pack.py`）
- **试片预算制**：约 6.5 秒代表性试片先确认、预算上限含返修、瑕疵只修问题段
- **分层合成互补路线**：空镜底图死锁＋雪雨尘粒子分层（`scripts/layer_fx.py`），
  不耗视频生成额度
- **提示词写法**：逐秒分镜、构图坐标、身份锚点、负面约束、音频同步点、
  自拍/POV 三件套、参考图分区授权

## 复刻流程（文字版）

```
样本链接
  │
  ▼
[筛片硬门] 单人/全身/固定机位/9:16/无贴脸滤镜/原片有势 ── 颜值终审（人）
  │
  ▼
[拆片 dissect] 硬数+BPM+景别坐标+运动学基线+逐秒帧 ──► 人工填逐秒动作轴/势谱
  │
  ▼
[人物定版] 人脸卡+全身参考+服装实测+定版描述句（逐字复用）
  │
  ▼
[首帧实测门] 占高比实测偏差 ≤±5%，不过不出图
  │
  ▼
[金丝雀草稿] 低清 1 条验景别/死停/动作在位 ── 不过 ► 改词/改首帧重打
  │
  ▼
[正式生成] 一镜到底，≥2 条候选
  │
  ▼
[品控 qc] Gate 0 硬伤熔断 → 运动学筛对账（势） → 逐秒形检（形）
  │            FAIL ► 按诊断处方改词重抽（同法 ≤2 次）
  ▼
[组装 assemble] 换原片音轨 + 720×1280 + 时长对齐 + 复验
  │
  ▼
交付三件套：成片 + QC 报告 + 残差清单

后备路线：生成通道锁不住脸时 ──► [换脸 swap.py] 定版脸逐帧贴回（纯本地）──► 回品控
```

## 目录

```
SKILL.md                 技能正本（全流程规范）
scripts/
  pipeline.py            流水线驱动：dissect / prompt / qc / assemble
  kinematic_screen.py    运动学筛（姿态提取+指标；pipeline 共用）
  white_model.py         白模三件套（剪影+骨架+关节点 JSON）
  swap.py                本地换脸（insightface + inswapper）
references/
  SOP_v3.md              全自动 SOP 定版与逐节复盘
  calibration_v1.md      QC 判定带校准集 v1（8 条已标注样本实录）
  corpus_v2.md           真人参考语料方法与跨片指标区间
requirements.txt
```

## 安装

需要：Python 3.12、ffmpeg/ffprobe（系统包）、一个能跑生成通道的环境（浏览器/平台侧，不在本仓库内）。

```bash
# 姿态环境（拆片/品控用）：仓库根建 pose_env，pipeline.py 会自动 re-exec 到它
python3 -m venv pose_env
pose_env/bin/pip install -r requirements.txt

# 换脸（可选，后备路线）：可共用 pose_env，或另建 venv 装同一份 requirements
```

路径约定（脚本内无机器专属绝对路径）：

| 环境变量 | 作用 | 默认 |
|---|---|---|
| `VIDEO_REPLICA_HOME` | 仓库根 | `scripts/` 的上一级 |
| `VIDEO_REPLICA_POSE_PY` | 姿态环境解释器 | `<仓库根>/pose_env/bin/python` |
| `VIDEO_REPLICA_KS_PATH` | kinematic_screen.py 位置 | 与 pipeline.py 同目录 |
| `VIDEO_REPLICA_MODEL_DIR` | 换脸模型目录 | `scripts/models/` |

换脸模型**不随仓库分发**：只从 deepinsight 官方源下载 buffalo_l 与 inswapper_128.onnx，
放到 `scripts/models/`（布局见 `scripts/swap.py` 文件头）。

## 用法示例

```bash
PY=pose_env/bin/python
S=scripts/pipeline.py

# 1) 拆片：切 8–23s 段，产出 dissect.json / DISSECT.md / 基线 / 逐秒帧
$PY $S dissect --video sample.mp4 --workdir work/sample01 --t0 8 --t1 23

# 2) 组提示词包（人物定版句与动作流从文件读入，逐字不改写）
$PY $S prompt --workdir work/sample01 --character-file character.txt --actions-file actions.txt

# 3) 生成 ≥2 条候选后，逐条品控（基线自动读 workdir 的 dissect.json）
$PY $S qc --video work/sample01/candidates/cand_a.mp4 --workdir work/sample01

# 4) 组装：换原段音轨，输出 720×1280
$PY $S assemble --video work/sample01/candidates/cand_a.mp4 \
    --audio-from work/sample01/seg.mp4 --workdir work/sample01

# 白模三件套（参考层预处理）
$PY scripts/white_model.py sample.mp4 --outdir work/sample01/refs

# 换脸后备路线（纯本地；先 --max-frames 24 小样验脸再全程）
$PY scripts/swap.py --source source_face.png --target cand_a.mp4 --out cand_a_swapped.mp4
```

## 成本纪律（摘要，全文见 SKILL.md 第七节）

- **金丝雀门**：正式候选前先打 1 条低清草稿（约全价 1/4），只杀坏提示词与坏首帧
- **首帧实测门**：首帧人物占高比本地实测，偏差 >±5% 不许送生成（免费，防整轮返工）
- **预算封顶**：单条样本 ≈ 金丝雀 1 条＋正式候选 2 条（15s/720p 单条 60 点口径 ≈135 点）
- **止损线**：单条样本总花费 ≤180 点触顶即停，不许自行续抽
- 正式轮保留 2 条候选择优——省钱靠金丝雀与止损，不靠砍候选数

## 许可证

MIT，见仓库根目录 [LICENSE](LICENSE) 文件。
注意：`scripts/` 中换脸/姿态所依赖的第三方模型（buffalo_l、inswapper、GFPGAN 等）
各自有其许可证与使用条款，不随本仓库分发，使用前请查其官方说明。
