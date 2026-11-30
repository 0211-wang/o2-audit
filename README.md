# O2 商品审核官

本项目按《O2 三人团队工程规范 v1.1》（已归档于 [docs/spec/README.md](docs/spec/README.md)）与官方协议 `1.3.1` 实现完整的五类官方命令（`build` / `infer` / `annotate` / `iterate` / `evaluate`）、B001 双版本与 60 条进阶规则判定、SOP/建设台账、版本回滚、共享能力传递依赖增量重建、评估插件隔离以及本地离线产品控制台（`app.py serve`）。

### 五类官方命令入口速查

```bash
python -B app.py build --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
python -B app.py infer --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL
python -B app.py annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
python -B app.py iterate --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
python -B app.py evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON
```

容器统一入口为 `/app/run.sh`（等价转发至 `python3 -B app.py "$@"`）。本地可操作产品控制台通过 `python -B app.py serve --workspace runs/product-ui --host 127.0.0.1 --port 8765` 启动并在浏览器访问 `http://127.0.0.1:8765`。

## 1. 安装与共享测试

团队联调使用 Python 3.11 和仓库依赖锁。仓库已内置协议 1.3.1 公开 Schema 与校验工具，五类官方命令（`build` / `infer` / `annotate` / `iterate` / `evaluate`）及 `version`、`batch-build` 无需设置 `O2_OFFICIAL_DIR` 即可独立运行；跑公开开发集与官方规则包时，设置 `O2_OFFICIAL_DIR`（或在子命令前传 `--official-dir`）即可覆盖默认协议目录并定位公开数据。容器入口见 `run.sh` 与 `Dockerfile`。

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
# 真图 OCR 抽取需安装第二套依赖（否则 B 入口会返回 ocr_not_configured）
python -m pip install -r requirements-ocr.lock
python -B tools/check_env.py --require-ocr
export O2_OFFICIAL_DIR="/绝对路径/O2_AI商品审核官_资料包"
python -B tools/check_r014_offline.py
```

`Dockerfile` 默认同时安装 `requirements.lock` 与 `requirements-ocr.lock`（含 OpenCV/ONNX 所需系统库），离线轻量构建可传 `--build-arg INSTALL_OCR=false`。运行 `python -B tools/check_env.py`（不加 `--require-ocr`）可仅检查核心协议与 61 条规则引擎状态。

Windows PowerShell 中可以执行 `py -3.11 -m venv .venv`，后续命令用 `.\.venv\Scripts\python.exe` 代替 `python`，并执行 `$env:O2_OFFICIAL_DIR = 'C:\路径\O2_AI商品审核官_资料包'`。设置该变量后运行共享测试。CLI 也接受写在子命令前的 `--official-dir`。

GitHub Actions 的 **R014 offline tests / offline-tests** 对 PR 合并后的代码运行同一命令，`main` 更新后也会运行。日志会标明是组件检查还是 A/B/C 串联检查。A 的入口进入主干后，从该主干发出的 PR 若丢失入口会失败。

```bash
# 三方联调候选必须跑 A、B、C 串联用例
python -B tools/check_r014_offline.py --require-team
```

设置 `O2_OFFICIAL_DIR` 后，同一命令也执行官方 Schema 和 `contracts.py` 的 CLI 集成检查。真图验收用第 3 节的命令。

## 2. Mock 演示

```bash
python -B prepare_r014.py --official-dir "$O2_OFFICIAL_DIR" --mode mock --out runs/mock-01
python -B app.py build --rules runs/mock-01/rules.jsonl --config runs/mock-01/config.json --out runs/mock-01/artifacts
python -B app.py infer --input runs/mock-01/audit_inputs.jsonl --artifacts runs/mock-01/artifacts --out runs/mock-01/predictions.jsonl
python -B "$O2_OFFICIAL_DIR/02_协议与评分/校验工具/validate_submission.py" --inputs runs/mock-01/audit_inputs.jsonl --predictions runs/mock-01/predictions.jsonl
```

预期有七条预测和七条 trace，其中一条是合成读图故障，校验报告 `issues`、`missing_ids` 均为空。Mock 按合成输入逐条回放。夹具中的 PNG 仅用于测试材料读取，视觉事实来自合成数据。

## 3. A、B 接入和真实图像验收

| 角色 | 接入签名 | 首轮交付 |
| --- | --- | --- |
| B | `src.evidence.ocr_extractor:extract` | 用 C 的 `read_material(material_id)` 回调读取当前材料，返回 `team-0.2` 的 BResult，含材料 ID、源页、批次号原文和状态。 |
| A | `team_a.judge(context, b_result, artifact)` | 返回 `team-0.2` 的 AResult。读取已校验的 `artifact["rule"]` 和 `artifact["config"]`，写 R014 的公历日期及流水号判定，引用 B 的证据 ID。 |

三方候选应包含表中的两个适配器。用 Python 3.11 安装 OCR 依赖，再运行公开真图验收。

```bash
python -m pip install -r requirements-ocr.lock
python -B tools/check_r014_public.py --official-dir "$O2_OFFICIAL_DIR"
```

验收命令实际执行 `build` 和 `infer`，核对四个公开单元的标签与适用性、材料源页、清单与 trace，再模拟一次同批读图失败。两次输出都检查官方校验报告。公开参考只进入验收进程，推理使用复制到临时目录的图片、任务和规则。若只想验证 B 的识别，可运行 `python -B test_stage3.py --official-dir "$O2_OFFICIAL_DIR"`。

R014 的共享入口是 `src.evidence.ocr_extractor:extract`。阶段 4 原型位于 `src/evidence/ocr_stage4.py`，Stage 7 多字段及关系提取使用 `src.evidence.ocr_stage7:extract`，由对应任务配置选择。

夹具形状为 `{name, context, b_result, a_result, expected}`。R014 在 `tests/fixtures/contracts/r014/cases.json`，通用状态在 `tests/fixtures/contracts/states.json`。正式字段及 BResult/AResult 约定参见《O2 三人团队工程规范 v1.1》的 `04_接口契约与字段映射.md`。

需要手动逐步排查时，可保留以下运行文件。

```bash
python -B prepare_r014.py --official-dir "$O2_OFFICIAL_DIR" --mode public --out runs/r014-01
python -B app.py build --rules runs/r014-01/rules.jsonl --config runs/r014-01/config.json --out runs/r014-01/artifacts
python -B app.py infer --input runs/r014-01/audit_inputs.jsonl --artifacts runs/r014-01/artifacts --out runs/r014-01/predictions.jsonl
python -B "$O2_OFFICIAL_DIR/02_协议与评分/校验工具/validate_submission.py" --inputs runs/r014-01/audit_inputs.jsonl --predictions runs/r014-01/predictions.jsonl
```

先看校验报告的 `issues` 和 `missing_ids`，再在独立核对环节用官方《逐例讲解》29–32 或公开参考检查每条 `label`、`applicability` 和图像证据。运行目录只复制 R014 的规则、输入与四张原图。要用相同产物重跑，给 `infer --out` 一个新路径。要重建产物，给 `build --out` 一个新目录。macOS 如遇系统临时目录的符号链接，使用物理路径，例如 `/private/tmp`。

## 4. 交接时核对

- 2026-11-24 在 macOS ARM64、Python 3.11.18 环境完成全量单测、R014 真图验收（4/4 + 故障隔离）、B001 双版本联调（公开集 20/20）、标注同源验收（3/3，IoU 全部 ≥ 0.5）、迭代链路校验与 64 单元公开开发集回归（官方校验器 `issues=[]`、`missing_ids=[]`）。
- 2026-11-28 连续合并 PR #41（产物 SOP 与 11 列台账、传递依赖增量分析、缓存键溯源、Linux 容器 CI）、#42（公开开发集 64/64 对齐）、#43（P4 迭代验收链路：门禁 runner＋两条演练＋隐藏集纪律）、#44（CLI 子命令后置 `--official-dir`、四入口自检、SQLite 句柄释放）。
- 2026-11-29 Windows 11 中文环境、Python 3.11.9 新环境复现：无 `PYTHONUTF8` 下 `py -3.11 -B tools/check_r014_offline.py --require-team` 退出 0（20 批次 660 tests＋3 个冒烟脚本，21 项条件跳过）；PR #45 修复中文 Windows 子进程 stdio 与夹具落盘的 GBK/UTF-8 失配。
- 2026-11-30 官方公开开发集 64 单元全链路复验（Windows 11、Python 3.11.9）：用官方规则包（60 条进阶＋B001 3.0/3.1）构建 → 真实 OCR 推理 → 官方 `metric_reference.py` 对 `audit_gold.jsonl` 计分，64/64 全对（Q=1.0、A=1.0、U=1.0、machine_review_rate 0.8125，执行错误/invalid/missing 均为 0），并与官方 `reference_predictions.jsonl` 逐单元零差异；`tools/check_devset.py` 与 `tests/test_devset.py` 已固化该回归（无官方包时自动跳过）。
- 剩余任务：组织方评委体验评审、正式评测与候选选择；提交目录按组织方要求最终核对。产品控制台 P-TASK-01—16 逐项操作证据已完成（2026-11-29 冒烟留痕，30/30 项全绿，见 runs/product-ui/ptask_evidence.json 与 docs/spec/07 §7 勾选依据）。封存信息见 docs/spec/08 交付封存清单。
- `build` / `batch-build` / `iterate` 产物目录均包含可执行 `engine/*.json`、确定性 `sop/*.json`（含 `sop` 与 `build_policy`）、11 列官方格式 `rule_ledger.csv` 以及 `artifact_manifest.json`；`infer` 在运行前逐项复核文件 SHA-256，并在 `.trace.jsonl` 中记录包含规则版本、产物哈希与全部材料内容 SHA-256 的 `cache_key`（防止跨版本或材料变更冒用旧结论）。
- `predictions.jsonl.trace.jsonl` 可按 `trace_id` 回查单元、产物摘要、`cache_key`、证据以及故障环节。单条执行失败保留为 `error`，同批健康记录继续。无匹配产物时只在 trace 写诊断，命令返回非零。
- 规则特有参数（如 B001 各版本毫米阈值）与 7 类共享能力版本（`capabilities`）按规则真实 AST 传递依赖切片写入每条 policy，配合 `app.py impact` 与 `batch-build` 实现精确传递依赖选择性重建与无关规则哈希复用。
- `annotate` 和 `evaluate` 的命令见第 6、7 节。`iterate` 和版本恢复见第 8 节。产品控制台操作见第 10 节。

## 5. 合并流程

1. 每个任务从最新 `main` 开自己的短分支。A 用 B 的共享事实夹具开发判定，B 用合成和公开材料验证抽取，C 用 A/B Mock 开发官方 CLI、产物及错误映射。三人共用 [R014 契约用例](tests/fixtures/contracts/r014/cases.json)，各自先跑相关单测与第 1 节的检查。
2. 改读图回调、事实字段、证据引用或适配入口时，先在同一 Issue/PR 说明字段含义、生产方、调用方和正反例，再同步夹具与 Mock。变更 v1.1 约定的语义时由 A/B/C 确认契约版本和迁移方式。R014 与 Stage 7 使用各自配置的入口。
3. 每个 PR 至少由一位非作者审查。公共接口由受影响的生产方和调用方复核。C 确认 PR 的 **R014 offline tests / offline-tests** 已在当前合并候选执行。涉及官方输出或构建时加跑官方校验，涉及 R014 的真实抽取、判定或链路时再跑第 3 节真图验收。M2 交接另由一位队友从干净环境复现。
4. B001 先由三人核对 [合成关系夹具](tests/fixtures/contracts/b001/)。离线检查覆盖对象引用、关系方向和官方证据映射。A 按对象归属开发双版本判定，B 实现对象、关系和定位，C 接运行时引用校验、双版本产物选择和官方 `annotate`。共享关系格式以 v1.1 的 `objects[]`、`relations[]` 和 `facts[].object_id` 为准。

仓库管理员可给 `main` 开启 PR 合并限制，并把 **R014 offline tests / offline-tests** 设为必过检查。

## 6. B001 与标注对接

B001 的 BResult 交给 A 前检查 v1.1 的对象、关系方向、事实归属和证据引用。没有确认到的对象或关系用空数组或适当的关系状态。Stage 7 的关系字典需要先实现 v1.1 的对象与关系数组，才能接入 B001。共享夹具中的 `certificate_no` 和原因码由 A、B、C 核对后用于真实联调。

`annotate` 与 `infer` 使用同一个已构建的产物目录。构建配置里的 `"annotator": "src.evidence.annotate_extractor:annotate"` 已写入 `config/team.json`。函数签名为 `annotate(context, target, read_material)`，返回 `value`、`status` 和 `bbox`。`target` 原样提供官方指令及源页，`read_material(target["material_id"])` 返回目标材料字节。审核链从整单元材料计算官方 `label`：`src/annotation.py` 对每个目标调用同一个 `AuditPipeline.run_unit`，把它的 `prediction["label"]` 直接写入标注行，同一单元只审一次，多个目标共享 `audit_trace_id`。

```bash
python -B app.py annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
```

命令校验输入任务、目标、材料与精确源页，以及输出的八个官方字段。目标失败写入 `<out>.trace.jsonl`，其余目标继续。存在失败时命令返回非零，已经通过校验的标注仍会写入输出。没有 B 侧标注入口时，诊断写明配置或加载失败。

M3 最终验收需由实际 A/B 实现跑公开数据。90 mm 附签在 3.0 应为 `pass`、3.1 应为 `reject`，79 mm 两版均应为 `pass`。三个公开标注目标使用官方 `validate_annotations.py` 在独立进程对照参考，核对值及类型、状态、整条规则的标签、材料、源页和 `IoU≥0.5`。

`python -B tools/check_annotation_team.py` 跑上述链路：`build` → `infer` → `annotate` → 官方校验器，再核对每条标注的 `label` 等于 `infer` 对同一单元的结论、每个单元只审一次、校验器无 issue，并与公开参考比对值、状态与 bbox。没有 OCR 运行时（`requirements-ocr.txt`）时它报告 `skipped` 并返回 0。

A 的 B001 入口接齐后，可运行 `python -B tools/check_b001_team.py --out runs/b001-team.json`。它用 v1.1 的合成 BResult 调用真实 A 判定和 C 流水线，覆盖双标签、连接可见/未知及 90 mm、79 mm 双版本边界。任一预期不符时返回非零，报告保留实际原因码。真实 OCR 验收继续使用公开图片。

加 `--full-extractor` 后，用合成 OCR 行调用实际 B full 提取器、A 判定和 C 输出映射，报告保留每例的预期、实际结论和故障诊断，可核对 full 入口交接效果。

## 7. 结论质量评估

在设置了 `O2_OFFICIAL_DIR` 的环境中传入同一批审核任务、预测和公开自评参考。下面的命令使用官方参考预测核对评分算法。评估团队实现时，将 `--outputs` 替换为本次 `infer` 的输出，并使用新的报告路径。

```bash
dev_data="$O2_OFFICIAL_DIR/03_公开开发集"
python -B app.py evaluate --plugin quality --inputs "$dev_data/inputs/audit_inputs.jsonl" --outputs "$dev_data/reference_predictions.jsonl" --references "$dev_data/references/audit_gold.jsonl" --out runs/quality-reference.json
```

`quality` 调用官方 1.3.1 `quality.metric`，按预定单元统计联合正确率、机审率和 Q。报告列出每个单元的规则版本、正确性、缺失或非法等状态。加 `--baseline-outputs 旧预测.jsonl` 后，`metrics.comparison` 汇总修复、新增错误与正确性未变数量，`diagnostics[].change` 可回查具体单元。两份预测均按同一套任务、规则版本和参考核对。

每个插件在 `plugins/<插件ID>.json` 注册，也可用 `--plugin-dir` 指定另一注册目录。清单字段见 [quality.json](plugins/quality.json)，入口签名为 `evaluate(inputs, outputs, references, context)`。设置 `"enabled": false` 跳过调用。重复传入 `--plugin` 时，各插件独立执行，批量结果保存在 `reports`。任何插件失败都会留下错误报告并使批次返回非零。

本地运行器为每个插件创建独立进程和临时工作目录，传入 JSON 副本并检测输入改动。可用 `PLUGIN_TIMEOUT_SECONDS` 设置本次调用时限，也可附加 `--artifacts BUILD_DIR` 让 `quality` 插件同时核验 `artifact_version` 与已构建产物清单的一致性。`plugins/` 下已注册 `quality`（结论质量）、`evidence_basis`（证据依据与内容相关性核验）与 `iteration_gate`（迭代门禁）三个评估插件。需要限制文件系统权限或网络访问时，由评测环境提供只读挂载等操作系统级隔离。正式评测标签由组织方保管。

## 8. 反馈候选与版本恢复

`iterate` 校验反馈的 `base_artifact_sha256` 与完整 baseline 目录相等，核对反馈单元与 repair 输入后，把候选写入新目录。

```bash
python -B app.py iterate --base BASELINE_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
```

在建设配置中设置 `"iteration_decider": "模块:函数"`，由 A 实现 `decide(feedback, inputs, artifacts)`。三个参数使用独立副本，`artifacts` 按 `(rule_id, rule_version)` 索引冻结规则及配置。返回的 `decisions` 对每个 packet 记录 `accept/reject/defer`、`reason` 和 `rule_citations`。每条引用包含 `rule_id`、`rule_version` 和原文中的 `quote`。可执行配置更新放在 `updates`，每项包含 `rule_id`、`rule_version`、完整新 `config` 和支撑改动的 `packet_ids`。更新必须绑定同规则版本的已采纳反馈。

团队配置里已写入 `"iteration_decider": "team_a_iteration:decide"`（见 `config/team.json`）。A 侧策略按顺序判定：①冻结配置与冻结规则原文不一致时，采纳为配置修正并把阈值校回原文（只改配置，不改规则）；②建议与原文相反时拒绝，引用原文原句；③建议落在原文覆盖范围内时视为实现缺陷，采纳但不改配置；④找不到原文依据时延后。所有 `quote` 都是冻结 `rule_text` 的子串，`decide` 返回后仍由 `src/iteration.py` 的契约校验兜底。生成与校验命令见 `docs/team_a_iteration.md`。

没有配置决策适配器时，建议逐条记为 `defer`，生成 `no_change` 候选并保留原 policy。实际改动记录在候选的 `iteration_report.json`，无关规则复用原产物哈希。整体目录哈希会包含这份报告。迭代过程分需 A 提供逐条判断和原文依据。

开发阶段可用独立评估进程检查公开 repair/protected 回归。把两组任务合成 `ALL_INPUTS`，对应公开参考放入 `PUBLIC_REFERENCES`，baseline 与 candidate 分别在同一批任务上生成预测。

```bash
python -B app.py evaluate --plugin iteration_gate --inputs ALL_INPUTS --outputs CANDIDATE_OUTPUTS --references PUBLIC_REFERENCES --baseline-outputs BASELINE_OUTPUTS --repair-inputs REPAIR_JSONL --out GATE_REPORT_JSON
```

报告按官方 `quality.gate` 检查保护集新增联合错误、repair 准确率及执行失败与缺失，返回 `promotion_eligible`。正式候选选用由组织方验证和记录。

上面两步已封装成两个命令，先构建后门禁，退出码可直接进 CI：

```bash
# 基线 / 候选分别在同一批公开任务上推理，再套官方 iteration_gate
python -B tools/check_iteration_gate.py --base BASELINE_DIR --candidate CANDIDATE_DIR \
  --inputs ALL_INPUTS --references PUBLIC_REFERENCES --repair-inputs REPAIR_JSONL \
  --work WORK_DIR --out GATE_REPORT_JSON
```

P4 的两条端到端演练（需要官方资料包，没有时输出 `skipped` 并 exit 0）：

```bash
# 无依据建议 defer + 冲突建议 reject → no_change，并附公开集质量 1.0 证据
python -B tools/drill_iteration_no_change.py --json
# 错误阈值 80 毫米 → 反馈把配置校回 100 毫米 → 门禁放行 → 版本 activate/rollback
python -B tools/drill_iteration_threshold.py --json
```

隐藏集纪律（策略路径不得读取隐藏标签或逐条反馈）由 `python -B tools/check_hidden_discipline.py` 审计，离线回归见 `tests/test_iteration_drill.py`。机制与逐条证据见 `docs/p4_iterate.md`。

版本库把完整产物复制到内容哈希目录，以 SQLite 保存活动版本和历史。下列命令中的 SHA 是注册命令返回的产物根哈希。重复注册同一目录复用同一记录。

```bash
python -B app.py version --store VERSION_STORE register --artifacts BASELINE_DIR
python -B app.py version --store VERSION_STORE register --artifacts CANDIDATE_DIR
python -B app.py version --store VERSION_STORE activate --sha256 BASELINE_SHA
python -B app.py version --store VERSION_STORE activate --sha256 CANDIDATE_SHA --expected-active BASELINE_SHA
python -B app.py version --store VERSION_STORE rollback --sha256 BASELINE_SHA --expected-active CANDIDATE_SHA
python -B app.py version --store VERSION_STORE list
```

`infer` 和 `annotate` 的 `--artifacts` 可直接指向 `VERSION_STORE`，两者读取同一活动快照并重新核对完整根哈希。`--expected-active` 可在其他操作已经切换版本时拒绝过期请求。发布前仍需同步冻结源码、适配器和运行环境，并由队友在目标环境复现。

## 9. 批量构建、重试与中断恢复

`batch-build` 为每条规则创建持久化任务。规则和生效配置的内容哈希决定任务 ID，同一任务在重复导入和续跑时复用。每次实际构建保存独立 attempt ID、状态、错误原因与单调时钟耗时。导入失败保存原始行号，健康规则继续处理。

```bash
python -B app.py batch-build --rules RULES_JSONL --config CONFIG_JSON --store BUILD_STORE --out runs/batch-01 --limit 10
python -B app.py batch-build --rules RULES_JSONL --config CONFIG_JSON --store BUILD_STORE --out runs/batch-02
python -B app.py batch-status --store BUILD_STORE --batch-id BATCH_ID --status error
python -B app.py batch-build --rules RULES_JSONL --config CONFIG_JSON --store BUILD_STORE --out runs/batch-03 --retry-failed
```

`--limit` 在完成指定数量的任务后保存进度。续跑会复核已完成产物的真实摘要，保留原任务和 attempt ID。进程中断后，下一次运行将遗留 running attempt 标记为 interrupted，继续未完成任务。同一存储中已有活动构建进程时，会返回明确提示。失败任务使用 `--retry-failed` 重试，旧尝试记录保留。

批次输出包含可由现有 `infer/annotate` 加载的 manifest、已完成产物和 `batch_report.json`。报告列出全部合法规则的状态及导入错误，`complete` 表示本次构建是否全部完成。任务或导入失败时命令返回非零，健康产物仍可回查。每次导出使用新的 `--out` 目录，`BUILD_STORE` 保留历史和可复用缓存。

构建配置可通过 `rule_overrides` 为指定规则版本选择入口。下面配置在同一批产物中为 B001 使用 full 入口、为 R014 使用最小入口。配置在构建时写入每条 policy。

```json
{
  "mode": "team",
  "extractor": "src.evidence.ocr_full:extract",
  "judge": "team_a:judge",
  "rule_overrides": {
    "R014@3.0": {
      "extractor": "src.evidence.ocr_extractor:extract"
    }
  }
}
```

`rule_config` 按规则真实 AST 传递依赖图（`src/dependencies.py`）仅将当前规则使用的共享能力版本（`capabilities`）与专属参数（如 `B001` 对应版本的 `thresholds_mm`）冻结进该规则 policy。可通过 `impact` 子命令分析任意配置/能力变更的传递依赖影响范围，并由 `batch-build` 自动执行选择性重建、复用无关规则原 policy 哈希：

```bash
python -B app.py impact --rules RULES_JSONL --before-config BEFORE_JSON --after-config AFTER_JSON
```

构建 completed 表示已生成并复核产物；有效覆盖还要求对应规则的预定单元全部合法完成并有可回查轨迹。

C 将多个内部证据 ID 指向的相同材料、源页、事实和区域合并成一条官方证据，原始引用保存在 trace 的 `evidence_refs` 与 `evidence_sources`。未知证据 ID、错误页和非法框继续返回执行故障。

## 10. 本地离线产品控制台（P-TASK-01—16 & P-UX-01—04）

C 侧产品化控制台位于 `src/product/`，仅使用 Python 标准库（不引入额外依赖、无外网 CDN 资源），通过 SQLite（`product.sqlite3`、`builds.sqlite3`、`versions.sqlite3`）持久化四类对象，并直接调用官方 CLI 执行真实构建、推理、评估、激活与回滚：

```bash
python -B app.py serve --workspace runs/product-ui --host 127.0.0.1 --port 8765
# 浏览器打开 http://127.0.0.1:8765
```

- **五大固定入口（P-UX-01）**：页面顶部快捷栏常驻 `导入全部规则`（P-TASK-01）、`单条真实构建`（P-TASK-04）、`证据定位`（P-TASK-07）、`候选激活`（P-TASK-13）、`版本回滚`（P-TASK-14）。
- **五种核心视图（P-UX-04）**：`规则管理`、`构建状态`、`审核证据`、`版本比较`、`插件配置`。
- **同屏五项可解释信息（P-UX-02）**：规则 ID/版本、冻结产物中的规则原文与 SHA-256（P-TASK-08）、结论与具体理由（自动关联 `sop/*.json` 的 `label_conditions` 条款说明）、原图材料/源页与归一化 `bbox` 画布高亮（P-TASK-07，兼容 B 抽取与 A 图形 `evidence_items`）、执行产物版本/哈希与 trace。
- **R001–R060 建设台账（A-INCR-01 / A-REUSE-02）**：仓库同步维护详版工程台账 [docs/rule_ledger_60.csv](docs/rule_ledger_60.csv) 与官方 11 列模板台账 [docs/official_60_ledger.csv](docs/official_60_ledger.csv)（由 `python -B tools/build_ledger.py` 生成、`--check` 与 `tests/test_ledger_60.py` 防漂移校验），同时规则管理页内置动态状态台账并支持导出 `format=csv` / `format=official_csv` / `format=json`（`GET /api/ledger/export`）及变更影响分析（`POST /api/builds/impact`）。
- **三类结构化异常反馈（P-UX-03）**：坏规则导入（精确行号与错误码，保留合法规则）、构建失败（失败任务与异常导入汇总、幂等重试与中断续跑恢复）、评估插件失败（失败隔离、一键禁用与健康插件重跑）。
- **重启持久化（P-TASK-16）**：重启 `app.py serve --workspace <同一目录>` 后，规则与导入批次、构建批次与任务尝试、审核运行与评估报告、版本快照与切换历史以及插件开关全部原样恢复且 ID 不变。
