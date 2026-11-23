# A 侧迭代决策器（`iteration_decider`）

`iterate` 原先只能逐条 `defer`：`config/team.json` 没有 `iteration_decider`，`src/iteration.py` 走「The rule owner's iteration_decider has not been configured.」分支。本文说明 A 侧接入的 `team_a_iteration:decide`：它读什么、按什么顺序判定、怎么产生候选配置，以及为什么它只把配置「校回规则原文」而不按老师意见改阈值。

## 1. 交付内容

| 文件 | 作用 |
| --- | --- |
| `team_a_iteration.py` | `decide(feedback, tasks, artifacts)` 适配器；四条判定策略 + 引用选择 |
| `config/team.json` | 新增 `"iteration_decider": "team_a_iteration:decide"` |
| `tests/test_team_a_iteration.py` | 12 例：策略、引用、契约、阈值修复改变结论、CLI 端到端 |
| `tools/check_iteration_team.py` | 真实规则文本 + 漂移基线的链路校验器（不需要 OCR） |
| `README.md` §8 | 说明 A 侧已接入、四条策略、引用与兜底校验 |

## 2. 契约（由 `src/iteration.py` 定义，不由 A 决定）

`decide(feedback, tasks, artifacts)` 三个参数都是独立副本：

- `feedback`：反馈包，`items[]` 每项含 `packet_id`、`audit_unit_id`、`teacher_proposal`、`teacher_source`；
- `tasks`：被反馈单元的任务副本（用于取 `rule_id`/`rule_version`）；
- `artifacts`：`(rule_id, rule_version) -> {"rule": {...}, "config": {...}}`，`rule_text` 是冻结原文。

返回值必须是 `{"decisions": [...], "updates": [...]}`。`src/iteration.py` 的 `_validate_decisions` 会逐项校验：

- 每个 packet 恰好一条 decision，`decision ∈ accept|reject|defer`，`reason` 非空；
- `rule_citations` 非空，`(rule_id, rule_version)` 必须等于该 packet 对应任务的键，`quote` 必须是**冻结 `rule_text` 的子串**；
- `updates[]` 的键恰为 `{rule_id, rule_version, config, packet_ids}`，`config` 通过 `_check_config`，`packet_ids` 必须都是同规则、同版本、已 `accept` 的 packet。

也就是说：**A 不能凭空造依据**，引用必须能在原文里逐字找到；**A 也不能改规则原文**，只能改配置。

## 3. 四条策略（按顺序，命中即返回）

| # | 触发条件 | 结论 | 改配置 | 引用 |
| --- | --- | --- | --- | --- |
| 1 | 规则是 B001，原文有「N 毫米」，配置阈值存在但不在原文数字集合里 | `accept` | 是：把 `rules.B001.thresholds_mm[version]` 校回原文值（同时在顶层 `thresholds_mm` 同步） | 含该毫米数的原句 |
| 2 | 反馈提出原文没有的毫米分界（阈值语境里出现新数字），或命中放宽词表（通配符/全部型号/忽略/不必/从照片测量/猜测/放宽/取消/一律 pass/skip 等） | `reject` | 否 | 含该数字或放宽词的原句 |
| 3 | 反馈与原文共有至少一个锚点词（型号/材料编号/标签/附签/外包装/证明文件/有效期/作废/冲突/不可读/撤回/签发/阈值/空心圆/三角点/星标/颜色/图标/标志/警示/生产日期/序列号/载体/连接/正面/练习 等） | `accept` | 否：视为实现缺陷报告，修复落在判定代码 | 命中锚点最多的原句 |
| 4 | 以上都不命中 | `defer` | 否 | 原文首句（保证是子串） |

多个 `accept + update` 的 packet 若属于同一规则版本，会合并成一条 `updates`，`packet_ids` 累积。

## 4. 为什么是「校回原文」而不是「按老师要求改阈值」

B001 3.0 的冻结原文第 2 项写「包装最长边不小于 **100 毫米**时……小于 **100 毫米**时……」；3.1 写 **80 毫米**（`change_note`：「第 2 项小包装分界由 100 毫米改为 80 毫米」）。阈值本身是规则内容，改它必须出新版本规则；迭代只能让**配置**与**冻结规则**一致。

所以策略 1 的实际语义是：如果 baseline 配置漂移（例如 3.1 配了 100），反馈指向这类样本时，采纳为「配置修正」，把阈值校回原文的 80。这条轨迹有可观测后果——见测试 `test_repair_changes_the_verdict_on_a_90mm_attached_tag`：3.1 下 90 mm 的附签，配置 100 时判 `pass`，校回 80 后判 `reject / tag_not_allowed`。

## 5. 引用怎么选

- 先按句子切（中文句号），只在句内找；
- 阈值类走 `_quote(rule_text, "<N> 毫米", "包装最长边不小于", "包装最长边小于")`，优先命中含具体数字的句子；
- 缺陷类走 `_best_quote`：先比**命中了多少个不同锚点词**，再比命中次数。只比次数时「标签」出现两次的泛句会压过同时提到「材料编号」「作废」「冲突」的具体句，导致引用与结论对不上（实测踩到过）。
- 找不到时退回原文首句，保证返回值一定是原文子串。

## 6. 命令与校验

```bash
# 端到端迭代（漂移基线 + 一条反馈）
python -B app.py build --rules rules.jsonl --config config.json --out baseline
python -B app.py iterate --base baseline --feedback feedback.json --input input.jsonl --out candidate

# 链路校验器：真实规则原文、漂移基线、需要时再用真实判定验证结论翻转
python -B tools/check_iteration_team.py --json
```

校验器检查四组：

1. **契约**：`decide` 的返回能通过 `_validate_decisions`，引用逐字在原文里；
2. **漂移修复**：漂移基线（3.0=120、3.1=100）经过反馈后，候选配置变为 3.0=100、3.1=80，且基线目录哈希不变；
3. **冲突拒绝**：配置正确时提出「改成 120 毫米」→ `reject`，候选 `action=no_change`；
4. **结论翻转**：用候选产物在 90 mm/3.1 的合成样本上重跑判定，`pass` → `reject / tag_not_allowed`。

真实规则原文下的输出（12 项检查全部通过）：

```text
[ok]  漂移基线产出 changed 候选
[ok]  两条反馈都被采纳
[ok]  3.0 阈值校回 100
[ok]  3.1 阈值校回 80
[ok]  基线目录哈希未变
[ok]  引用逐字来自原文
[ok]  修复后 90 mm 附签由 pass 变 reject
[ok]  候选 3.1 阈值是 80
[ok]  与原文冲突的建议被拒绝
[ok]  拒绝不产生配置变更
[ok]  候选为 no_change
[ok]  候选 manifest 与基线逐字节相同

迭代决策链路：通过
```

没有官方资料包时校验器返回 `{"status": "skipped", "passed": true}` 并 exit 0，所以 CI（不设 `O2_OFFICIAL_DIR`）也能跑。

## 7. 测试（13 例）

`tests/test_team_a_iteration.py`：

| 组 | 用例 |
| --- | --- |
| `DecisionTests`（10） | 每 packet 一条 decision；漂移修复 accept+update；与原文冲突 reject（引用含 100 毫米）；通配符 reject；范围内 accept 无变更；无依据 defer；空意见 defer；同规则多 packet 合并一条 update；引用都是原文子串；阈值修复改变结论 |
| `CliIterationTests`（3） | 漂移基线 → `action=changed`、before 120 / after 100、基线摘要不变、3.1 产物 sha 不变、候选阈值 100；配置正确 + 「改成 120」→ `no_change`、manifest 逐字节相同；有官方资料包时跑校验器并断言 12 项全过（否则 skip） |

`CliIterationTests` 用 `resolve_official_dir` 回退到仓库内置协议，不设 `O2_OFFICIAL_DIR` 也能跑。

## 8. 已知边界

1. **只对 B001 的毫米阈值做配置修正**：`_THRESHOLD_RULE = "B001"`，其它规则的配置键（如 R050 的矩阵规模）没有写策略；遇到这类反馈会落到策略 3 或 4。
2. **锚点词表是关键词匹配**，不是语义理解：措辞完全不含锚点词的正确意见会被延后（延后不会改坏东西，只是本轮不采纳）。
3. **不修改规则原文**：任何与原文冲突的建议一律 reject，改原文要走新版本规则。
4. **`defer` 也带引用**（原文首句），所以报告里每条决策都有依据可读；但 `defer` 不产生候选变更。
5. **配置修正只改 `thresholds_mm`**：策略 1 只把阈值校回原文，不会顺手清理其它漂移键；其它键的漂移留给 `check_sop.py` 与人工评审。
6. **多版本各自独立**：3.0 与 3.1 的漂移会各自产生一条 update，不会互相覆盖。
