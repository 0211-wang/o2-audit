# SOP 与建设 policy 产物（B-SOP-01–06）

本文件说明 `sop/` 下 62 份 SOP/policy JSON 是怎么来的、怎么校验，以及它们与
`team_a.py` 里真实判定代码如何保持一致。

## 1. 产物是什么

评分细则 B-SOP-01–06 要求每条规则同时给出三样东西，并且「原文引用、结构化表达和
运行依赖三者一致」：

1. **原文引用**：`source_quotes` 每一条都必须是官方规则原文的子串，不允许改写；
2. **结构化表达**：`sop` 段把适用条件、要读的字段、证据要求、归一化、判定顺序和
   三档结论的条件写清楚；
3. **运行依赖**：`facts_to_check` 与 `evidence_requirements` 里点到的字段/材料角色，
   必须是 `team_a.py` 真正读取的键与真正使用的材料角色（不是照抄规则文案）。

`build_policy` 段是**建设侧**策略（数据、标注、模型与工具、质量门、晋级与回滚），
与判定 SOP 分开放置，键不重叠（B-SOP-06）。

## 2. 目录

```
sop/
  B001_3.0.json   B001_3.1.json         # 手写：六项结构 + 阈值随版本变化
  R001_3.0.json … R060_3.0.json         # 生成：单版本规则
  rule_texts.json                       # 62 条规则原文 + sha256（离线校验用）
  template.json                         # 官方空模板的副本（结构对照）
  index.json                            # 文件清单与规则计数
```

共 62 份规则文件（B001 两个版本 + R001–R060），覆盖 61 条规则。

## 3. 生成器 `tools/build_sop.py`

```powershell
py -3 -B tools/build_sop.py                      # 写到 sop/
py -3 -B tools/build_sop.py --out <dir>          # 写到别处（分支并集用）
py -3 -B tools/build_sop.py --official-dir <p>   # 显式指定资料包根目录
```

数据来源：

| 内容 | 来源 |
| --- | --- |
| 规则原文、材料角色、元数据字段、任务字段 | `01_规则包/进阶规则60条.jsonl`、`01_规则包/基础规则B001_3.0.json` |
| 事实键、reason_code、每个 code 的结论 | `tools/sop_codes.py` 静态解析 `team_a.py` |
| 附签阈值 | `team_a.B001_THRESHOLDS_MM`（`{"3.0": 100, "3.1": 80}`） |

B001 是手写的（`b001_sop`）：7 条引用（首段 + 第 1–6 项，按
`re.split(r"\n(?=\d+\.\s)", body)` 切）、18 条事实并标注所属项、9 步判定顺序、
48 个 reason_code 逐条写中文条件（`B001_CODE_TEXT`）、7 条澄清。

R001–R060 由 `generic_sop` 生成：引用原文一句、适用条件取材料角色与元数据字段、
事实与证据要求来自代码、5 步通用判定顺序（适用性 → 证据可读性 → 确证不满足 →
不可确认 → 全部满足）、reason_code 条件由 `describe_code` 按后缀生成
（`_missing` 缺失、`_unreadable` 不可读、`_conflict` 冲突、`_unknown` 未知……）。

`artifact.source_hash` 是规则原文的 sha256，用来锁住「这一段 SOP 对应哪一版原文」。

`index.json` 是**扫描输出目录**得到的，不是本次写出的文件列表；因此在两个分支上分别
生成 50 份后可以直接并集，索引会自动反映并集结果。

## 4. 校验器 `tools/check_sop.py`

```powershell
py -3 -B tools/check_sop.py          # 人类可读
py -3 -B tools/check_sop.py --json   # 机器可读（测试与 CI 用）
```

检查项：

| 组 | 检查 |
| --- | --- |
| 结构 | 顶层 7 键、`sop` 7 键、`build_policy` 10 键、`label_conditions` 3 桶、`artifact` 3 键齐全且非空 |
| 模板 | `template_only` 必须为 `false`；与 `template.json` 逐键对照，缺键/多键都报 |
| 命名 | 文件名必须等于 `<rule_id>_<rule_version>.json` |
| 引用 | 每条 `source_quotes` ≥ 8 字，且是 `rule_texts.json` 里对应原文的子串 |
| 哈希 | `artifact.source_hash == sha256(原文)` |
| 分离 | `build_policy` 与 `sop` 不得有同名键（B-SOP-06） |
| 代码一致 | `label_conditions` 里出现的 reason_code 集合及每个 code 的结论集合，必须与 `sop_codes.extract()` 从 `team_a.py` 解析出来的完全一致（双向：多一个、少一个、结论不同都报） |
| B001 专项 | `applicability.conjunction == "all_of"`、条件覆盖 market/category/power_mode、`short_circuit`/`unknown_handling`/`data_isolation` 非空、`normalization` 出现对应版本的毫米阈值、`decision_order` ≥ 6 步 |
| 原文同步 | 有官方资料包时，把 `rule_texts.json` 与资料包逐条比对，防原文漂移 |

本分支实现了 61 个 handler（B001 双版本 + R001–R060），校验器报告
`SOP 文件 62 份 / 覆盖规则 61 条 / 本分支 handler 61 个`，`pending` 为空。校验器仍保留
「SOP 有、本分支没 handler」的分类（记为 `pending` 并跳过代码比对，不判失败），
供单条规则的 PR 独立通过；merging 之后自动变成全量校验。

## 5. 三处一致是怎么做到的

`tools/sop_codes.py` 不 import `team_a`（CI 上没有 OCR 依赖），而是把 `team_a.py`
当纯文本解析：

1. 用 `^def (\w+)\(` 切出所有顶层函数；
2. 从 `_judge_xxx` 出发做调用闭包（跳过 `judge`/`_decision`/`_field_block` 等基础设施
   与其它 `_judge_*`），得到该规则真正用到的函数集合；
3. 在函数体里抓三类结果构造：
   - `_decision("<verdict>", "<applicability>", "<code>"` → 该 code 的结论集合；
   - `_b001_result(_ITEM_PASS|_ITEM_REJECT|_ITEM_UNKNOWN, "<code>"` → 同上；
   - `_field_block(field, "<stem>", …, absent_verdict=…)` → `<stem>_unreadable` /
     `<stem>_conflict` / `<stem>_unknown` 为 ambiguous，`<stem>_missing` 默认 reject
     （`absent_verdict="ambiguous"` 时改为 ambiguous）；
4. 抓 `"snake_case"` 字面量作为事实键，剔除全部 reason_code 与内部常量。

于是 SOP 里的 `reason_code` 与 `facts_to_check` 都能回溯到具体代码行；改了判定分支
却没改 SOP，`check_sop.py` 会直接报「多/少 reason_code」。

B001 的阈值另有专门检查：`normalization` 里必须出现
`team_a.B001_THRESHOLDS_MM` 对应的毫米数（3.0 → 100 mm，3.1 → 80 mm）。

## 6. B-SOP-01–06 对照

| 项 | 要求 | 落在哪 |
| --- | --- | --- |
| 01 | 适用条件合取、未知处理、数据隔离 | `sop.applicability.{conjunction,conditions,unknown_handling,short_circuit,data_isolation}` |
| 02 | 字段要求、型号归一化、编号格式 | `sop.facts_to_check`、`sop.normalization`、`sop.evidence_requirements` |
| 03 | 载体与阈值、附签连接、证明字段、跨源编号 | B001 `decision_order` 第 2/3 项 + `facts_to_check` 的 `carrier`/`package_longest_edge_mm`/`tag_attached_to_package`/`certificate_no` |
| 04 | 日期闭区间、作废排除、冲突优先、确证不满足优先 | B001 `decision_order` 第 2/3/4/7/8 步 |
| 05 | 缺失与不可读区分 | reason_code 后缀 `_missing`（reject）与 `_unreadable`（ambiguous）+ `clarifications` |
| 06 | 建设 policy 与判定 SOP 分离 | `build_policy` 十键与 `sop` 七键无交集 |

## 7. 测试

`tests/test_team_a_sop.py`（9 例）：

- `check_sop.py --json` 必须 `passed=True`，且 62 份 / 61 条；
- `index.json` 与目录内容一致，62 份文件齐全（B001 双版本 + R001–R060）；
- B001 两版阈值与 `team_a.B001_THRESHOLDS_MM` 一致；
- B001 的 7 条引用逐条是原文子串，locator 覆盖第 1–6 项；
- B001 `decision_order` ≥ 9 步且含五项与「确证不满足优先」；
- 每个已实现 handler 的 reason_code 集合与对应 SOP 完全一致；
- `build_policy` 十键且与 `sop` 无同名键；
- 有 `O2_OFFICIAL_DIR` 时重新生成并**逐字节**比对，防产物与生成器漂移。

## 8. 已知边界

1. **通用规则是模板化的**：R001–R060 的 `decision_order` 是 5 步通用骨架，不是逐条
   手写；逐条细节（哪个字段先看、什么情况先 reject）仍在代码与 `label_conditions`
   的 reason_code 里，SOP 只保证「读什么、按什么顺序、什么结论」与代码一致。
2. **代码一致性要求 handler 已合入**：61 个 handler 全部参与比对；尚未实现某条规则的
   分支上，那条只做模板与引用校验（记 `pending`），不会因为缺 handler 而失败。
3. **事实键靠字符串字面量提取**：如果某个 handler 用变量拼 key（例如
   `field % "_date"`），`sop_codes.py` 抓不到，`facts_to_check` 会漏——新增规则时
   请把 key 写成完整字面量。
4. **原文校验依赖 `rule_texts.json`**：没有资料包的环境用仓库内副本校验；有资料包时
   额外比对官方原文，原文改版会报 drift。
5. **`source_quotes` 只做「是子串」校验**，不判断引用是否覆盖了规则的全部约束；覆盖
   程度靠 B001 手写与逐条 review。
