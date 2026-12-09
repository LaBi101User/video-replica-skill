# PACKING_REPORT — 打包记录（2026-12-10）

本地打包＋本地 git 提交，**未推送、未上传**。提交信息：`feat: 真人舞蹈复刻全流程技能包 v1`（hash 见 `git log`）。

## 文件清单（11 个文件，仓库总大小约 0.10 MB，不含 .git）

| 文件 | 字节 | 来源/说明 |
|---|---|---|
| SKILL.md | 15,887 | 新写正本：以本机技能 `motion-dynamics-aliveness` 为内容底本，结合 SOP v3 全自动流程重组为自包含文档 |
| README.md | 5,636 | 新写：访客说明、文字流程图、安装、用法、成本纪律、MIT 占位 |
| requirements.txt | 606 | 按脚本 import 提炼，版本为本机实测口径 |
| .gitignore | 334 | 排除模型/venv/视频产物/__pycache__/运行产物 |
| scripts/pipeline.py | 35,732 | 源：产线流水线驱动（dissect/prompt/qc/assemble） |
| scripts/kinematic_screen.py | 4,359 | 源：运动学筛 |
| scripts/white_model.py | 6,017 | 源：白模三件套工具 |
| scripts/swap.py | 4,527 | 源：本地换脸 |
| references/SOP_v3.md | 16,236 | 源：SOP v3 全文（路径泛化后） |
| references/calibration_v1.md | 5,121 | 源：QC 判定带校准集说明，原样 |
| references/corpus_v2.md | 4,737 | 源：真人参考语料方法说明（源路径泛化后） |

严禁入仓项核查：无任何视频、图片、人物资产、模型文件入仓（find 全量清单已核）。

## 各脚本路径泛化明细

- **pipeline.py**：
  - `POSE_ENV_PY`：原写死本机工作区下某生产目录内的 pose_env 解释器路径（此处不落原文）→ 环境变量 `VIDEO_REPLICA_POSE_PY` 优先，未设时取 `<仓库根>/pose_env/bin/python`
  - `KS_PATH`：原写死同一生产目录内的筛脚本路径 → 默认与本文件同目录（`scripts/kinematic_screen.py`），可由 `VIDEO_REPLICA_KS_PATH` 覆盖
  - 新增 `REPO_HOME`：`VIDEO_REPLICA_HOME` 环境变量优先，未设时取 `scripts/` 上一级；`DEFAULT_PROGRESS` 随之改为 `<仓库根>/PROGRESS.md`
  - 两处内部项目名注释（原片生产目录名）改为泛化表述；流程逻辑零改动
- **kinematic_screen.py**：独立 CLI 的结果输出原写死相对路径 `v3_gen/screen_results.json`（目录不存在会崩）→ 改为当前目录 `screen_results.json`，文件头补独立用法说明；其余零改动
- **swap.py**：`MODEL_DIR` 增加 `VIDEO_REPLICA_MODEL_DIR` 环境变量覆盖（默认仍为脚本旁 `models/`）；文件头补明：需 insightface＋inswapper 官方模型、只从 deepinsight 官方源下载、模型不随仓分发、纯本地运行、预期目录布局；逻辑零改动
- **white_model.py**：无本机绝对路径硬编码，**原样未改**（其 ffmpeg 调用用 os.system 拼参数路径，为原实现，保留并在此留痕）
- **references**：SOP 中指向本机技能/流水线的家目录相对路径改为仓库相对表述；corpus 中各样本的本机源路径统一改为「本地样本文件（未随仓库附带）」

## 隐私审计结果（全仓 grep，命中必须清零项）

| 模式（此处只写类别，不落原文，避免报告本身成为命中源） | 命中 |
|---|---|
| 账号名、邮箱域名类标识（4 个指定词） | 0 |
| 本机绝对路径前缀（家目录类，含波浪号工作区路径与家目录路径一般扫描） | 0 |
| 用户人物资产文件名（定妆表/脸部特写/用户版首帧，3 个指定词） | 0（初检 1 命中：README 用法示例曾用其中一个作示例文件名，已改为中性名 source_face.png，复检 0） |
| 邮箱正则（标准邮箱地址模式） | 0 |
| 密钥/口令/令牌类字样（5 类英文关键词） | 0 |

## py_compile 结果

`scripts/` 四个脚本全部通过：pipeline.py ✅ / kinematic_screen.py ✅ / white_model.py ✅ / swap.py ✅
（仅语法验证；运行验证需按 README 建 pose_env 并备齐模型，未在打包环节执行。）

## 待裁事项（打包者未自作主张，留所有者定）

1. 本报告随 v1 一并提交（为保持仓库整洁未拆第二次提交）；如不希望报告入仓，删后 amend 即可。
2. references 中保留了公开视频的 BV 号与公开创作者昵称（属已公开发布内容、非用户隐私）；如发布前想进一步匿名化，可再做一轮替换。
3. references/calibration_v1.md 提到同名 json 数据文件与构建脚本，未随仓附带（仅作出处留痕）；是否补附由所有者定。
4. README 许可证为 MIT 占位，正式发布前须所有者确认；第三方模型（buffalo_l/inswapper 等）许可证各自独立，已在 README 注明不随仓分发。
5. git 提交身份用的是本机既有配置；推送前如需正式身份，在仓库内改 git config 后再推。
