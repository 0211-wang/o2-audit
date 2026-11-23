# A 侧 F08：证明文件结构与时效（R043–R048）

本文件记录 `team_a.py` 中 R043–R048 的判定口径、证据取舍和对 B 的字段要求。
六条规则同属「证明文件结构与时效」族（`rule_family` 见 `01_规则包/进阶规则60条.jsonl`），
材料角色都是 `["certificate_pages", "declared_metadata"]`，实现版本只有 3.0。

## 1. 覆盖范围

| 规则 | 标题 | 一句话口径 | 公开真值 |
| --- | --- | --- | --- |
| R043 | 证明文件编号必填 | 首页须有非空“材料编号”，不能用文件名/二维码/页脚流水号替代 | — |
| R044 | 证明有效期覆盖 | 起始日、截止日合法且有序，审核基准日落在闭区间内 | — |
| R045 | 覆盖型号明确列出 | 覆盖型号须逐项列全并包含申报型号，通配符/系列名/“全部型号”不满足 | — |
| R046 | 作废状态优先 | 清晰作废标记 → reject；模糊到无法确认 → ambiguous | — |
| R047 | 文件版本与申报一致 | “版本”须与 `required_document_version` 完全一致 | — |
| R048 | 撤回日期边界 | 审核日早于撤回日按有效期判；当天及之后 reject；撤回早于签发 ambiguous | DEV-48 ~ DEV-51 |

公开集里这六条只有 R048 有 4 个标注单元，其余五条靠规则原文与合成事实覆盖。

## 2. 三个共用机制

### 2.1 只读证明文件材料

所有取值都先经 `_certificate_materials(context)`：只保留 `role ∈ _CERTIFICATE_ROLES`
（当前即 `certificate_pages`）的材料，按 `page_index` 升序排列，非整数页码排最后。

这一点是硬约束：包装标签上的“材料编号”与证明文件首页的“材料编号”是两份不同的材料，
B 会把它们都抽成 `material_number`。如果按 key 全局取值，R043 会把包装编号当成证明编号通过，
R046 也会被包装上的作废标记误伤（`tests/test_team_a_f08.py`
`test_package_material_number_does_not_count` 与 `test_package_void_mark_does_not_affect_the_certificate`）。

### 2.2 按材料分别读，再合并

`_material_field(view, evidence_index, material_id, keys, labels)` 把一次读取限定在一份材料内：

1. 类型化事实：按 `_fact_material_ids(fact, evidence_index)` 判断归属；事实没有证据归属时不限定
   （兼容旧版抽取器）。
2. 文本回退：只在 `_text_lines` 中属于该材料的行里按“字段名：值”匹配，命中时把该行的
   `evidence_id` 记进 `refs`，让评审能看到字段印在哪一页。
3. 裸掩码：整行不可读时数据里只留 `{MASK}`（连字段名一起丢），此时把该材料的目标字段记为
   unreadable 而不是 absent。

`_certificate_field` 再把这些单材料结果合并成整份证明文件的字段值：
不同材料给出不同值 → `conflict`（覆盖型号允许列表，用 `multiple_ok=True`）；
任何一份不可读 → `unreadable`；全部缺失 → `absent`。
合并结果额外带 `by_material`（`material_id -> 单材料结果`）与 `materials`，供 R043 只看首页。

### 2.3 首页

`_first_certificate_page(materials)` 取最小的整数 `page_index`。R043 的“首页”不是材料列表的
第一个元素，而是页码最小的那一份；页码缺失时退回列表首项。

## 3. 逐条判定

### R043 证明文件编号必填

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 多份证明给不同编号 | ambiguous | `certificate_number_conflict` |
| 编号不可读 | ambiguous | `certificate_number_unreadable` |
| 首页没有编号（有其它页） | reject | `certificate_number_not_on_first_page` |
| 所有证明页都没有编号 | reject | `certificate_number_missing` |
| 编号只出现在非证明材料 | reject | `certificate_number_missing` |
| 首页有非空编号 | pass | `certificate_number_valid` |
| 没有提交证明文件 | ambiguous | `certificate_not_submitted` |

例外分支 `certificate_number_unknown` 只在材料页码全部无法确定、且无法定位首页时使用。

### R044 证明有效期覆盖

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 两份证明给出不同起止 | ambiguous | `validity_conflict` |
| 任一日期不可读 | ambiguous | `validity_unreadable` |
| 缺起始日或缺截止日 | reject | `validity_field_missing` |
| 日期格式合法但日历上不存在（如 2029-02-30） | reject | `validity_invalid_date` |
| 日期不是可解析格式 | reject | `validity_invalid_format` |
| 起始日 > 截止日 | reject | `validity_order_invalid` |
| 审核基准日缺失或不可解析 | ambiguous | `review_date_unknown` |
| 审核日不在闭区间内 | reject | `validity_not_in_period` |
| 审核日落在起止之间（含两端） | pass | `validity_valid` |

截止日兼容 `valid_to` 与 `deadline_date` 两个键；`valid_to` 缺失时才看 `deadline_date`。

### R045 覆盖型号明确列出

先取 `declared_model`：缺失 → ambiguous / `declared_model_unknown`（无法判断覆盖是否成立）。

| 覆盖型号状态 | 结论 | reason_code |
| --- | --- | --- |
| 不可读 | ambiguous | `covered_model_unreadable` |
| 缺失 | reject | `covered_model_missing` |
| 含通配符（`*`、`＊`、`×`、`～`、`?` 等）或“全部型号” | reject | `covered_model_wildcard` |
| 逐项列出但不含申报型号 | reject | `covered_model_not_covered` |
| 含申报型号（按总则归一化比较） | pass | `covered_models_valid` |

`_covered_model_tokens` 按 `、，,;；/` 与空白切分，每个 token 单独比较；整串必须逐项列出完整型号，
不接受“EDU 系列”“EDU-7xx”这类系列简称。

### R046 作废状态优先

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 证明材料上的 `void_mark` 为 true | reject | `certificate_voided` |
| `void_mark` 不可读 | ambiguous | `void_mark_unreadable` |
| `void_mark` 为 false | pass | `certificate_active` |
| 证明材料文本里出现作废字样 | reject | `certificate_voided` |
| 读到证明页文本但没有作废字样 | pass | `certificate_active` |
| 既无事实也无文本 | ambiguous | `void_mark_unknown` |

作废优先级高于有效期：只要作废确证，不再看 R044 的日期结论。

### R047 文件版本与申报一致

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 任务未给 `required_document_version` | ambiguous | `required_document_version_unknown` |
| 两份证明版本不同 | ambiguous | `document_version_conflict` |
| 版本不可读 | ambiguous | `document_version_unreadable` |
| 证明文件没有版本字段 | reject | `document_version_missing` |
| 版本与申报完全一致 | pass | `document_version_matches` |
| 版本不同（含更高版本） | reject | `document_version_mismatch` |

比较使用原字符串（NFKC + 首尾去空白），不做“V2.1 高于 V2.0 所以可替代”的推断。

### R048 撤回日期边界

判定顺序（顺序本身来自公开真值 DEV-51）：

1. `metadata.withdrawal_date` 缺失 → pass + not_applicable + `rule_not_applicable`。
2. 撤回日不是合法日期 → ambiguous / `withdrawal_date_invalid`。
3. 没有证明文件 → ambiguous / `certificate_not_submitted`。
4. 读签发日（`issue_date` / `issued_date` / `sign_date`）：
   不可读 → `issue_date_unreadable`；缺失 → `issue_date_unknown`；非法 → `issue_date_invalid`。
5. **撤回日 < 签发日 → ambiguous / `withdrawal_before_issue`**（规则定义的时间关系自相矛盾）。
6. 审核日 ≥ 撤回日 → reject / `after_withdrawal`（当天及之后都不再有效）。
7. 否则继续按有效期判断：不可读 → `validity_unreadable`；缺失 → `validity_missing`；
   非法 → `validity_invalid_date`；越界 → `validity_not_in_period`；
   落在闭区间内 → pass / `valid_before_withdrawal`。

第 5 步必须在第 6 步之前：DEV-51 的审核日（2029-07-11）早于撤回日（2028-12-31 后的任何日期），
若先比审核日会误判 reject，而真值是 ambiguous。

## 4. 证据策略

- 字段行命中文本回退时保留该行的 `evidence_id`；类型化事实保留事实自带的 `evidence_refs`。
- 冲突、不可读、缺失都尽量带上“看过的字段行”证据；完全没有字段行时由 `judge()` 统一回落到
  排序后的第一条证据（协议要求 applicable + completed 时证据不得为空）。
- 多页证明的冲突证据会同时包含两页的行，评审可回查哪一页给出了不同值。

## 5. 版本隔离

`VERSION_SUPPORT` 给 R043–R048 都登记了 `("3.0",)`。规则版本不是 3.0（例如 3.1）时返回
`execution_status=error` + `error_code=rule_version_unsupported`，`label=null`，不套用 3.0 的口径。

## 6. 对 B 的字段要求

| 字段 / 结构 | 用途 | 现状 |
| --- | --- | --- |
| `certificate_no` | R043 首页编号 | 已发，absent 必填键之一 |
| `covered_models` | R045 覆盖型号 | 已发，正则先于 `model` 匹配 |
| `valid_from` / `valid_to` | R044/R048 有效期 | 已发 |
| `deadline_date` | R044 截止日兼容键 | 已发 |
| `void_mark` | R046 作废 | 已发（true/false/unreadable） |
| `issue_date` | R048 签发日 | **未发**，实现走“签发日：…”文本回退 |
| `document_version` | R047 版本 | **未发**，实现走“版本：…”文本回退 |
| `objects[]`（`kind=certificate`） | 证明文件对象与证据归属 | 已发，`object_id = "{material_id}_certificate"` |
| `evidence[].page` 与材料 `page_index` | R043 首页判定 | 已发 |

希望 B 后续补齐 `issue_date` 与 `document_version` 两个类型化键，A 侧可以直接切过去，
文本回退只作为兜底保留。

## 7. 测试与验证

- `tests/test_team_a_f08.py`：49 例。R043 8、R044 9、R045 9、R046 6、R047 6、R048 9、
  版本隔离 1、公开真值回归 1（R048 四例，断言顺序 `pass / reject / reject / ambiguous`）。
- 公开回归用 `O2_OFFICIAL_DIR` 定位 `03_公开开发集`，把 gold 的 `visible_facts` 用“；”拼成
  `evidence_text`、不可读写 `{MASK}`，逐例比对标签。
- A 侧五组模块（`test_team_a`、`b001`、`f01_f02`、`f03_f07`、`f08`）共 278 例全绿。
- 全量 `unittest discover -s tests` = 398 例，只剩 `test_batch` 两例本机沙箱环境失败
  （子进程 stdout 无法捕获，改动前就失败，CI 通过）。

## 8. 已知边界

1. 签发日与版本没有类型化键，只能依赖“签发日/版本：值”这种行文本；B 换成别的措辞会读不到。
2. R046 的文本回退只认“作废 / VOID / CANCELLED / 撤销”，其它同义写法需要补词表。
3. R043 的首页按最小 `page_index` 判定；如果 B 给的是材料顺序而非源页页码，首页结论可能错位。
4. 多份证明给出不同编号/版本时一律 ambiguous，不尝试判断“哪份更新”。
5. 日期解析不接受“2029年7月”“2029-07”这类缺日写法，一律按格式不合法处理。
6. R048 只处理任务提供撤回日期的场景；撤回日期本身非法时判 ambiguous，不落到有效期分支。
