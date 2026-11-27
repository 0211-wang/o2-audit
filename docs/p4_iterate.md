# P4 · 迭代 iterate 的验收链路

P4 的分值由两部分组成：**效果 4 分**（`2 ×` candidate 在隐藏反馈集上的联合准确率 + `2 ×` candidate 在隐藏保护集上的联合准确率）与**过程 4 分**（B-ITER-01…04 各 1 分，组内全满足才得）。效果分由组织方在隐藏集上评，我们能控制的是：**基线可复现、候选可解释、门禁可执行、版本可回滚**。这份文档说明本仓库为这四件事提供了什么、怎么跑、证据落在哪。

## 1. 已具备的零件

| 组件 | 位置 | 作用 |
| --- | --- | --- |
| 迭代契约 | `src/iteration.py` | 绑定 `base_artifact_sha256`、校验 `decisions/updates`、把候选写到新目录、写 `iteration_report.json` |
| A 侧决策器 | `team_a_iteration.py`（`team_a_iteration:decide`） | 四条策略：配置漂移修复 / 与原文冲突拒绝 / 落在原文范围采纳 / 无依据延后 |
| 门禁插件 | `plugins/iteration_gate.py` | 调官方 `quality.gate`，分 repair / protected 两集给诊断 |
| 版本库 | `src/versions.py` + `app.py version` | 内容哈希快照、活动指针、`--expected-active` 乐观并发、回滚历史 |
| 独立评估 | `src/evaluation.py` + `app.py evaluate` | 子进程跑插件，拿到 `promotion_eligible` |

## 2. 本次新增

| 文件 | 作用 |
| --- | --- |
| `tools/check_iteration_gate.py` | 公开集 repair/protected 门禁 runner：两轮推理 + 官方 gate；按内容哈希复用预测 |
| `tools/p4_iteration_common.py` | 共用件：官方包定位、公开集读取、规则行、反馈包、CLI 子进程、按需拷贝样本图 |
| `tools/drill_iteration_no_change.py` | 演练一：`defer` + `reject` → `no_change`，并附公开集质量证据 |
| `tools/drill_iteration_threshold.py` | 演练二：错误阈值 → 反馈修正 → 门禁放行 → 版本 activate/rollback |
| `tools/check_hidden_discipline.py` | 隐藏集纪律审计（B-ITER-04） |
| `tests/test_iteration_drill.py` | 11 例离线回归（审计、共用件、无资料包时跳过） |

## 3. 两条端到端演练

两条演练都只走官方 CLI（`build`/`infer`/`iterate`/`evaluate`/`version`），不绕过 `src/iteration.py` 的校验。没有官方资料包时输出 `{"status": "skipped"}` 并 exit 0，因此 CI 不开 `O2_OFFICIAL_DIR` 也能跑；有资料包时是真 OCR + 真判定。

### 3.1 演练一：`no_change` 也需要高质量证据（B-ITER-03）

```bash
export O2_OFFICIAL_DIR=/path/to/资料包
python -B tools/drill_iteration_no_change.py --json
```

流程：用 `config/team.json` 构建正式基线 → 反馈两条（「整体再严格一点。」应 `defer`；「建议把 3.0 的分界改成 120 毫米」应 `reject`）→ `iterate` → 断言 `no_change`；再对两个 repair 单元做真实推理，确认候选与基线结论相同且与 gold 一致；最后对 64 个公开单元跑 `evaluate --plugin quality`，要求准确率 `1.0`。

实测（2026-11-28，公开开发集）：

| 检查项 | 结果 |
| --- | --- |
| `no_change` 动作 / 无配置更新 | `no_change` / `[]` |
| 无依据建议 | `defer` |
| 冲突建议 | `reject`（引用原文「包装最长边不小于 100 毫米时…」） |
| 逐条留痕（来源、建议、理由） | 2 条 |
| 引用是冻结原文子串 | 是 |
| 基线目录未被改写 | 哈希不变 |
| 两个 repair 单元结论 | `u463143f50` pass、`u9408e5d18` pass（与 gold 一致） |
| 公开集质量 | 64/64，`accuracy = 1.0` |

证据：`runs/p4/no-change/no-change-evidence.json`、`runs/p4/no-change/candidate/iteration_report.json`、`runs/p4/no-change/quality-report.json`。

### 3.2 演练二：阈值漂移被修正，门禁放行，版本可回滚（B-ITER-01/03/04）

为什么是「80 毫米」：公开集 B001 3.0 的边界单元是 90 mm 附签（`u463143f50`，gold pass）与 79 mm（`u9408e5d18`，gold pass）。配置写成 100（正确）时两者都 pass；写成 **120 毫米不会翻转任何单元**，写成 **80 毫米** 才会把 90 mm 判成 `tag_not_allowed` → reject，从而制造一个可观测的回归。

```bash
python -B tools/drill_iteration_threshold.py --json
```

流程：错误配置（3.0 = 80）构建漂移基线 → 反馈「小包装分界应按规则原文执行」→ `iterate` → 断言 `changed`、采纳、配置 80 → 100、无关规则复用原产物哈希 → 基线对 90 mm 单元判 reject（错的）→ 公开集门禁 → 版本库 register / activate / rollback。

实测：

| 检查项 | 结果 |
| --- | --- |
| 迭代动作 / 反馈采纳 | `changed` / `accept` |
| 配置变化 | B001 3.0 阈值 80 → 100 |
| 产物哈希 | 3.0 产物变化，其余 11 个复用 |
| 基线缺陷 | 90 mm 单元 reject（gold pass） |
| 门禁 | `promotion_eligible = true`；repair 0.95 → 1.00；protected 1.00 → 1.00，新增错误 0 |
| 候选修正 | 90 mm 单元回到 pass |
| 版本库 | activate → rollback 后活动指针回到基线；过期激活被拒；历史 `["activate", "rollback"]` |
| 推理跟随活动快照 | `infer --artifacts <store>` 与回滚后基线一致 |

证据：`runs/p4/threshold/threshold-evidence.json`、`iteration_report.json`、`gate-report.json`、`gate-work/candidate-*.jsonl`。

## 4. B-ITER 逐条对应

| 条目 | 官方要求 | 实现与证据 |
| --- | --- | --- |
| B-ITER-01 锁定起点 | baseline 不可事后重写；candidate 有父版本 | `iterate` 在开始与结束各重算一次 `path_digest(base)`，与 `feedback.base_artifact_sha256` 比对；候选目录必须不存在且位于 base 之外；报告记录 `base_artifact_sha256`。演练断言「基线目录未被改写」 |
| B-ITER-02 教师反馈留痕 / 错误建议识别 | 每条记录来源、证据、建议与采纳状态；错误建议不进入活动策略且有原文依据 | 报告 `decisions[]` 带 `teacher_proposal`、`teacher_source`、`reason`、`rule_citations`；引用必须是冻结 `rule_text` 子串，违反即契约错误。演练一同时含 `defer` 与 `reject`，配置哈希不变，证明错误建议没有进入活动策略 |
| B-ITER-03 候选改动可解释 | 改动与归因对应；`no_change` 需实际高质量结果支持 | `changes[]` 带 `packet_ids`、`before/after sha256`、`before/after config`；无关规则复用同哈希（可核账）。演练一用公开集 64/64、`accuracy = 1.0` 支撑 `no_change`，演练二用 repair 0.95 → 1.00 支撑改动 |
| B-ITER-04 隔离保护集 / 门槛与回滚 | 不读 regression/final 标签或逐条反馈；评估、选择、活动指针一致；可恢复 baseline | 门禁在公开集上按 repair/protected 分集比较，protected 新增错误必须为 0；`version activate/rollback --expected-active` 保证指针一致，过期请求被拒；`tools/check_hidden_discipline.py` 静态审计策略路径，`tests/test_iteration_drill.py` 覆盖违规样例 |

## 5. 隐藏集纪律

`tools/check_hidden_discipline.py` 只扫参与**产物选择与判定**的文件（`src/iteration.py`、`src/pipeline.py`、`src/versions.py`、`src/evaluation.py`、`plugins/*.py`、`team_a.py`、`team_a_graphics.py`、`team_a_iteration.py`），分三类：

1. 迭代与判定路径出现隐藏集线索（`audit_gold`、`references/`、`regression_*`、`hidden_*`、`final_set`）。
2. 判定路径（`team_a.py`、`team_a_graphics.py`、`src/pipeline.py`）读取 `teacher_proposal` / `teacher_source`——反馈只能进入迭代决策，不能影响判定。
3. 决策器（`team_a_iteration.py`）做文件读写——它必须是纯函数，证据与反馈都由调用方传入。

插件与 `evaluate` 接收 `references` 是设计允许的：那是组织方在冻结评估批次里交给门禁的公开参考，不是策略路径自己去取隐藏答案。

```bash
python -B tools/check_hidden_discipline.py          # 通过 / 列出问题行
python -B -m unittest tests.test_iteration_drill    # 11 例：含两个植入违规样例
```

## 6. 与组织方流程的对接

1. 组织方构建并冻结 baseline，发 feedback 包（`schema_version 1.3.1`、`feedback_id`、`base_artifact_sha256`、`items[]`）。
2. 我们运行 `app.py iterate --base --feedback --input --out`，得到候选与 `iteration_report.json`（逐条决定 + 原文引用 + 改动前后）。
3. 组织方冻结候选，在隐藏反馈集/保护集上评估；效果分按两侧联合准确率计。
4. 我们可在公开集先用 `tools/check_iteration_gate.py` 自查；`promotion_eligible = false` 时脚本以非零退出。
5. 正式激活用 `version register` + `activate --expected-active`，回滚用 `rollback`，两者都留历史记录。

## 7. 已知边界

1. **运行时长**：门禁要对公开集做两轮真实 OCR（64 单元 × 2），首次约 30–40 分钟；之后按内容哈希复用预测，重跑只需评估。CI 只跑离线 11 例。
2. **公开集不等于隐藏集**：公开集只能证明链路与门禁可用，隐藏集效果取决于 B 侧抽取在隐藏渲染风格上的稳定性。
3. **阈值演练绑定 B001 边界单元**：`u463143f50`（90 mm）与 `u9408e5d18`（79 mm）来自公开开发集，换数据集需要重新挑选「翻转点」。
4. **`runs/` 产物不入库**：演练结果写在 `runs/p4/`（已在 `.gitignore`），证据文件随运行生成。
5. **`no_change` 的质量证据是「当前公开集」的**：组织方看重的是候选没有退步，公开集 1.0 只是必要条件而非充分条件。
6. **`--expected-active` 只能防并发切换**：它不能阻止有人绕过 CLI 直接改 SQLite；正式环境仍需操作留痕。
