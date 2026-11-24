# F03 / F07 判定说明（R013–R018、R037–R042）

本文记录 A 侧对 F03（字段完整性与格式）与 F07（参数与数值关系）共 12 条规则的实现口径：
每条规则读哪些字段、什么情况判 pass / reject / ambiguous、给什么 `reason_code`，以及这些
结论对 B 侧输出提了什么要求。代码在仓库根目录 `team_a.py`，测试在
`tests/test_team_a_f03_f07.py`。

## 1. 覆盖范围

| 规则 | 标题 | 主要输入 |
| --- | --- | --- |
| R013 | 材料编号格式 | 包装材料编号 |
| R014 | 批次号格式（已实现，见 `docs/team_a_r014.md`） | 批次号 |
| R015 | 件数格式 | 件数 |
| R016 | 支持地址 | 支持地址 / 网址 |
| R017 | 启用日与截止日 | 启用日、截止日 |
| R018 | 双语字段 | 产品名称、Product Name、`language_mode` |
| R037 | 容量与申报一致 | 容量、`declared_capacity_ml` |
| R038 | 净重与总重 | 净重、总重 |
| R039 | 可调高度区间 | 高度区间、`declared_height_cm` |
| R040 | 三类填充物百分比 | 三条 filler 百分比 |
| R041 | 正反标称重量 | 正面、背面标称重量、`material_context[material_id].face_id` |
| R042 | 生产后 30 天 | 生产日期、`review_date` |

这 12 条都只依赖一到两个字段的取值，不涉及“多张标签 / 多份证明之间的材料冲突”，
因此没有走 B001 的第 5 项冲突分支：同名字段出现两个不同可读值时按 `*_conflict`
判 ambiguous，属于证据不足而不是材料违规。

## 2. 共用机制

### 2.1 字段取值 `_field`

1. **先看 B 的类型化事实**（`view["facts"][key]`）：取所有 `status=observed` 的值，
   去重后只有一个值时用它；有多个不同值时返回 `conflict`；没有 observed 时按
   `unreadable` / `absent` / `not_submitted` / `unknown` 的顺序返回状态。
2. **再退回证据原文**：按 `material_id → page → evidence_text` 稳定排序遍历 B 的
   `evidence[]`，用 `字段名：值` 的形式解析。这一步是必要的，因为 B 目前的抽取词表
   并不覆盖全部字段（例如容量、净重、可调高度）。
3. 值里出现 `{MASK}` / `…` / `***` 或为空，视为不可读。

返回 `{"status", "value", "values", "refs"}`，`refs` 只保留真实存在于本单元证据里的
`evidence_id`。

### 2.2 状态出口 `_field_block`

| 字段状态 | 结论 | reason_code 后缀 |
| --- | --- | --- |
| observed 但值不合法 | reject | 各规则自定义（见第 3 节） |
| unreadable / not_submitted | ambiguous | `*_unreadable` |
| conflict（两个不同可读值） | ambiguous | `*_conflict` |
| absent（完整清晰范围内确认没有） | reject（R042 为 ambiguous） | `*_missing` |
| unknown | ambiguous | `*_unknown` |

“缺失 ≠ 不可读”直接来自《规则口径补充说明》：只有完整清晰的检查范围内确认不存在才算
缺失；读不清属于证据不足。R042 是唯一例外——生产日期读不清或没给出都无法判断是否在
30 天窗口内，两者都按 ambiguous 处理。

### 2.3 单位换算

| 维度 | 允许单位 | 换算 | 其他单位 |
| --- | --- | --- | --- |
| 容量（R037） | mL、L | 1 L = 1000 mL | reject `capacity_unit_invalid` |
| 重量（R038、R041） | g、kg | 1 kg = 1000 g | reject `weight_unit_invalid` |
| 长度（R039） | cm、mm | 1 cm = 10 mm | reject `height_range_unit_invalid` |

规则只给了这一组换算，因此不做任何“近似单位”的猜测（例如 oz、ml 的小写变体按 NFKC
统一后仍属 mL 的允许集合，但 `lb`、`oz` 一律拒绝）。

## 3. 逐条判定

### R013 材料编号格式

- 合法：`QLAB-` + 恰好 6 位十进制数字，前缀必须大写，前导零保留。
- pass：`material_number_valid`；reject：`material_number_invalid`。
- 缺失 `material_number_missing`、不可读 `material_number_unreadable`。

### R015 件数

- 合法：不带小数点的正整数 + “件”（`12件`；`12 件` 会先去掉空格）。
- reject：`quantity_invalid`（`1.5件`、`0件`、`一套`、只写 `12`）。
- 缺失 `quantity_missing`。

### R016 支持地址

- 合法：`https://` 开头、`urlsplit` 能解析出非空 hostname、不含空格；不要求联网。
- reject：`support_address_invalid`（`http://`、裸域名、`https://`、带空格）。
- 只印二维码但没有可见地址文字时，字段缺失 → `support_address_missing`（reject）。

### R017 启用日与截止日

- 两个字段都必须给出；只给一端 → `date_range_missing`（reject）。
- 日期按 `YYYY-MM-DD` / `YYYY/MM/DD` / `YYYY年M月D日` 解析，非法公历日期
  （如 2029-02-30）→ `date_range_invalid`（reject）。
- 启用日晚于截止日 → `date_range_order_invalid`（reject）。
- 端点相等允许：`date_range_valid`（pass）。

### R018 双语字段

- `language_mode` 缺失 → ambiguous + `applicability=unknown` + `applicability_unknown`。
- `language_mode` 不是双语（中文 / 英文）→ pass + `not_applicable` + `rule_not_applicable`。
- 双语版：`产品名称` 与 `Product Name` 都非空才 pass（`bilingual_valid`）；
  缺一个 → `bilingual_field_missing`（reject）；任一不可读 → `bilingual_unreadable`（ambiguous）。
- 不要求两者翻译一致，规则原文只要求两个字段同时存在且非空。

### R037 容量

- 申报值 `declared_capacity_ml` 缺失 → ambiguous `declared_capacity_unknown`（不能凭空比较）。
- 换算成 mL 后必须与申报值**完全相等**（规则不允许额外误差）→ `capacity_valid`；
  不等 → `capacity_mismatch`。
- 读不到带单位的容量 → `capacity_invalid`。

### R038 净重与总重

- 两者都必须为正数，且净重 ≤ 总重；只允许 g / kg。
- 净重大于总重 → `net_exceeds_gross`；单位不合规 → `weight_unit_invalid`；
  缺一个 → `weight_missing`；不可读 → `weight_unreadable`。

### R039 可调高度

- 申报值 `declared_height_cm` 缺失 → ambiguous `declared_height_unknown`。
- 区间写成 `下限-上限 + 单位`（也接受 `~`、`至`、`—`）；换算成 cm 后判断
  `下限 ≤ 申报值 ≤ 上限`，端点允许等于。
- 不含 → `height_not_contained`；区间解析不了 → `height_range_invalid`。

### R040 三类填充物

- 从 key 含 `filler` 或 `填充` 的事实取百分比，接受 `30`、`30%`、`30 %`。
- 少于三条 → `filler_field_missing`（reject，规则明确“不得把缺失值当零”）。
- 任一不在 0–100 → `filler_out_of_range`；合计不等于 100 → `filler_sum_invalid`。
- 有一条不可读 → ambiguous `filler_unreadable`。

### R041 正反标称重量

- 优先读类型化事实 `weight_front` / `weight_back`（也接受 `front_weight` / `back_weight`）；
  某一侧缺类型化事实时，才对该侧回退到证据原文。
- 文本回退前先按 `；` / `;` **拆分拼接文本**：B 会把同一页的多个字段拼成一条
  `evidence_text`（如 `产品名称：桌面灯；标称重量：742.5 g`），不拆开就只认到第一个字段。
  拆分只在下一段本身形如「字段：值」时生效；**含中文的无标签片段（`运输记录116015`、
  `批次备注K54`、`练习资料·…`）独立成段、不再粘进上一个字段值**，不含中文的片段
  （如 `覆盖型号：EDU-753；EDU-268` 的值续接）仍拼回上一段。
- 按 `metadata.material_context[material_id].face_id`（front / back）把「标称重量：…」
  分到两面；同侧同值去重但保留该侧全部 `evidence_id`，同侧出现两个不同值 → ambiguous
  `weight_conflict`。
- **同侧去重按换算后的克数**（`_measure` 解析 g/kg，`round(grams, 6)` 作 key）：
  `750g` 与粘连文本 `750g；运输记录…` 归并为同一值，`750g` 与 `800g` 才是冲突；
  解析失败的值按原文去重（保底不丢）。
- 两面都换算成 g 且都 > 0，差值 ≤ 较大值的 1%（恰好 1% 通过）→ `dual_weight_valid`；
  超出 → `weight_tolerance_exceeded`；任一面不可读 → `weight_unreadable`；
  分不清哪一面 → `weight_unknown`。
- 公开开发集 4 个单元（DEV-44/45/46/47）逐例回归：
  `R041PublicCaseTests` 用真值 evidence 拼成带「；」的文本，断言依次为
  pass / reject / pass / ambiguous（其中 DEV-46 差 7.5 g 恰为 750 g 的 1%）。
  真实 OCR 链路（含整页粘连字段）复验同样 4/4。

### R042 生产后 30 天

- `review_date` 不可用 → ambiguous `review_date_unknown`。
- 生产日期缺失 / 不可读 → ambiguous `production_date_missing` / `production_date_unreadable`。
- 非法日期 → `production_date_invalid`；审核日早于生产日 → `window_not_started`；
  晚于生产日 + 30 个自然日 → `window_expired`；窗口内（含首尾）→ `window_valid`。

## 4. 证据

- `evidence_refs` 只包含真实存在的 `evidence_id`，并按
  `material_id → page → evidence_text → bbox → id` 排序，避免材料顺序泄漏进输出。
- 协议要求 `applicability=applicable` 且 `completed` 时证据不得为空
  （`02_协议与评分/校验工具/contracts.py:133`）。因此当规则只看到“字段缺失”、
  自身没有证据可指时，`judge()` 会回落到本单元排序后的第一条证据，让评审看到判断
  发生在哪份材料上。
- 例外的例外：如果 B 的事实指向了**不存在**的 `evidence_id`，不做替代——那是 B 的
  输出错误，宁可留空让校验器报 `required_visual_evidence_missing`，也不拿别的证据
  冒充。

## 5. 版本隔离

这 11 条进阶规则在 `01_规则包/进阶规则60条.jsonl` 里只有 3.0 版本。`VERSION_SUPPORT`
把它们登记为 `("3.0",)`，收到其他版本时返回
`execution_status=error`、`error_code=rule_version_unsupported`，绝不套用 3.0 的判定。

## 6. 对 B 的字段要求

以下键如果 B 能直接输出，A 就不必解析 OCR 文本，判定也更稳：

| 规则 | 建议键 |
| --- | --- |
| R013 | `material_number` |
| R015 | `quantity` |
| R016 | `support_address` |
| R017 | `enable_date`、`deadline_date` |
| R018 | `product_name`、`product_name_en` |
| R037 | `capacity` |
| R038 | `net_weight`、`gross_weight` |
| R039 | `height_range` |
| R040 | `filler_*_percent`（三类各一条） |
| R041 | `weight_front`、`weight_back` |
| R042 | `production_date` |

证据文本请保持 `字段名：值` 的写法（全角或半角冒号均可），例如 `容量：500 mL`、
`净重：500 g`、`标称重量：742.5 g`；不可读位置用 `{MASK}` 占位。

## 7. 测试与验证

- `tests/test_team_a_f03_f07.py`：73 个用例，两种输入形态（类型化事实、证据原文）
  都覆盖，另有版本隔离用例；`R041PublicCaseTests` 在设置 `O2_OFFICIAL_DIR` 时
  用公开开发集真值逐例回归（4/4）。
- 全量测试：`py -3 -B -m unittest discover -s tests` → 277 tests，只有
  `tests/test_batch.py` 两例因本机沙箱无法捕获子进程输出而失败（CI 上通过）。
- 端到端：用 `tools/` 之外的临时脚本把 R037 的合成单元跑过真实 `AuditPipeline`，
  输出经官方 `contracts.prediction_errors()` 校验，`errors=[]`（pass / reject /
  ambiguous 三种分支都验过）。

## 8. 已知边界

1. R040 只认 key 里带 `filler` / `填充` 的事实；如果 B 改成 `material_pp_percent`
   这类命名，需要同步调整或由 B 在 `facts` 里给出统一前缀。
2. R041 的“哪一面”依赖 `metadata.material_context[material_id].face_id`；没有这个
   字段时只能退回 typed fact，否则判 ambiguous 而不是猜。
3. R018 的适用性完全依赖 `language_mode`；缺失时按 unknown 处理（ambiguous），
   不会从“包装上有英文”反推它是双语版。
4. 单位换算只实现规则文本明确给出的那一组，遇到其他单位一律 reject 而不是近似换算。
