# B001 判定口径（A 侧实现说明）

本文件记录 `team_a.py` 中 `B001` 的判定口径、理由码词表、与 B/C 的接口约定，以及公开集 20 个 B001 单元的对照结果。R014 的口径见 `docs/team_a_r014.md`。

## 1. 适用范围与输入

- 适用条件（`_B001_APPLICABILITY`）：`metadata.market == "Q"`、`metadata.category == "桌面灯"`、`metadata.power_mode == "可充电"`。
- 判定需要的申报字段：`declared_model`、`package_longest_edge_mm`；任务字段：`review_date`。
- 材料角色（`context["materials"][].role`）：
  - 包装侧 `_PACKAGE_ROLES = ("package_photos", "tag_photos")`
  - 证明侧 `_CERTIFICATE_ROLES = ("certificate_pages",)`
- 版本：`context["rule_version"]` 必须是 `"3.0"` 或 `"3.1"`。其他版本一律

  ```
  execution_status = "error", error_code = "rule_version_unsupported"
  ```

  **不得**套用 3.0/3.1 里任意一个阈值，也不得按时间推断版本。

阈值（唯一随版本变化的口径，`B001_THRESHOLDS_MM`）：

| 版本 | 阈值 | 语义 |
| --- | --- | --- |
| 3.0 | 100 mm | 包装最长边 ≥ 100 mm 时标签必须印制/粘贴在外包装；< 100 mm 可用附签 |
| 3.1 | 80 mm | 包装最长边 ≥ 80 mm 时标签必须印制/粘贴在外包装；< 80 mm 可用附签 |

边界取等号：`size_mm >= threshold` 即判附签不可用（附签对 90 mm 的单元，3.0 通过、3.1 拒绝，见第 6 节示例 9/10）。

## 2. 判定顺序

`_judge_b001` 固定按下列顺序返回，前一步给出的结论不被后一步推翻：

1. **适用性**：明确不适用 → `pass` + `not_applicable` + `rule_not_applicable`；读不到适用性字段 → `ambiguous` + `unknown`。
2. **第 5 项冲突**（优先于任何不满足）：同一包装多份未作废标签编号不同，或两份未标注作废的同号证明文件有效期不同 → `ambiguous` + `applicable`。
3. **第 1/2/3/4 项 reject**：任一项确认不满足即返回 `reject`，此时**不再**因为其他项未知而改判 `ambiguous`（总则：已确证不满足项优先）。
4. **未知**：无 reject，但存在影响结论的未知 → `ambiguous`。
5. **全部满足** → `pass` + `b001_all_requirements_met`。

## 3. 六项判定矩阵

| 项 | 检查内容 | 通过条件 | 不满足（reject） | 未知（ambiguous） |
| --- | --- | --- | --- | --- |
| 1 | 包装有“型号”“材料编号”，型号等于申报型号，编号符合 `QLAB-` + 6 位数字 | 两字段都能读到、型号按总则归一化后相等、编号格式合规 | `b001_package_not_submitted` / `b001_valid_label_missing` / `b001_model_missing` / `b001_model_mismatch` / `b001_material_number_missing` / `b001_material_number_invalid_format` | `b001_model_unreadable` / `b001_model_unknown` / `b001_model_conflict` / `b001_material_number_unreadable` / `b001_material_number_unknown` / `b001_material_number_conflict` / `b001_declared_model_unknown` |
| 2 | 两字段在同一张标签；按尺寸判断附签是否可用；附签须可见连接关系 | `same_label=true` 且（`carrier=outer_package` 或 `size_mm < threshold` 且 `tag_link_visible=true`） | `b001_fields_not_same_label` / `b001_tag_not_allowed` / `b001_tag_link_not_visible` | `b001_same_label_unknown` / `b001_carrier_unknown` / `b001_carrier_conflict` / `b001_package_size_unknown` / `b001_tag_link_unknown` |
| 3 | 证明文件四字段齐备；编号与包装一致；覆盖型号含申报型号 | 编号相同、覆盖型号命中、无通配符 | `b001_certificate_not_submitted` / `b001_certificate_field_missing` / `b001_certificate_number_mismatch` / `b001_covered_model_missing` / `b001_covered_model_wildcard` / `b001_covered_model_not_covered` | `b001_certificate_number_unreadable` / `b001_certificate_number_unknown` / `b001_certificate_number_conflict` / `b001_covered_model_unreadable` / `b001_covered_model_unknown` / `b001_declared_model_unknown` |
| 4 | 起始日 ≤ 截止日，`review_date` 落在闭区间内 | 两个日期合法、顺序正确、审核日包含端点 | `b001_validity_invalid_date` / `b001_validity_invalid_format` / `b001_validity_order_invalid` / `b001_validity_not_in_period` | `b001_validity_field_missing` / `b001_validity_unreadable` / `b001_validity_unknown` / `b001_review_date_unknown` |
| 5 | 同包装多标签冲突 / 同号证明文件有效期冲突 | 无冲突 | ——（冲突只判 ambiguous） | `b001_material_number_conflict` / `b001_certificate_validity_conflict` |
| 6 | 汇总 | 六项全覆盖 | 任一项 reject | 无 reject 但有未知 |

补充口径：

- 材料编号比较只做 `NFKC` + 首尾去空白；格式校验用 `_MATERIAL_NUMBER = QLAB-\d{6}`，`QLAB-` 前缀必须大写，位数必须是 6（5 位、7 位、字母 O/0 混用都算不合格）。
- 型号比较用 `model_key()`：忽略拉丁大小写、半角空格、半角连字符；**不做** O↔0、I↔1 的等价。
- 日期支持 `YYYY-MM-DD`、`YYYY/MM/DD`、`YYYY.MM.DD`、`YYYY年M月D日`；用 `datetime.date` 校验真实公历（`2029-02-30` → `b001_validity_invalid_date`）。
- “缺失”只在字段确实不存在时成立；`unreadable` 一律走 unknown，不能用申报型号或其它材料的同名字段补齐。
- 通配符/系列简称：`* ＊ × ～ ~ ? ？ 系列` 任一出现即 `b001_covered_model_wildcard`。
- 第 5 项的冲突判定按材料分侧：包装侧编号集合与证明侧编号集合比较，**包装编号 ≠ 证明编号是 `b001_certificate_number_mismatch`（reject），不是冲突**（对应公开集示例 19/20）。
- 作废：`void_mark=true` 所在材料视为作废标签，其上的编号和证明文件不参与“有效证据”；作废材料不能单独满足要求（`b001_valid_label_missing`）。

## 4. 证据（evidence_refs）

- 每条结论带 `evidence_refs`，指向 B 的 `evidence_id` + `page`，排序由 `_evidence_sort_key` 统一（material → page → text → bbox → id），保证同一输入多次运行结果稳定。
- `applicability=applicable` 且 `execution_status=completed` 时证据不得为空（`contracts.visual_evidence_required`），因此 `_b001_refs` 在六项都没产出 ref 时回落到单元内排序后的第一条证据；这是兜底，不代替真实定位。
- `rule_results[0]["items"]` 会附带六项逐项状态（item/status/reason_code），便于评审核对是哪一项不满足；pipeline 不使用该字段。

## 5. 对 B 的字段要求（当前缺口）

| 事实 | 用途 | 现状 |
| --- | --- | --- |
| `model`（包装侧） | 第 1 项型号比对 | 已有 |
| `material_number`（包装侧） | 第 1 项编号格式 | 已有 |
| `material_number`（证明页） | 第 3 项编号一致；过渡期当 `certificate_no` 用 | 已有，但和包装侧同 key，A 按材料角色分侧 |
| `covered_models` | 第 3 项覆盖型号 | **B 尚未发**，A 暂用证明侧 `model` |
| `certificate_no` | 第 3 项编号 | **B 尚未发**，A 暂用证明侧 `material_number` |
| `valid_from` / `valid_to` | 第 4 项有效期 | 已有（注意 `截止日` 是 `有效截止日` 的子串，B 侧要最长优先） |
| `void_mark` | 作废标签 | 已有 |
| `same_label` / `carrier` / `tag_link_visible` | 第 2 项 | 已有（顶层 `relations`，值是 bool） |
| `package_longest_edge_mm` | 阈值比较 | 申报字段，不需要 B 抽 |

已知近似：`void_mark` 只有“本页是否有作废”粒度，同页既有作废标签又有有效标签时会把该页编号一起作废；要精确需要 B 按标签对象发事实。

## 6. 公开集 20 个 B001 单元对照

| 示例 | 单元（3.0 / 3.1） | 期望 | 命中项 |
| --- | --- | --- | --- |
| 1/2 | ua9df5148 / u30afcc84 | pass | 全部满足 |
| 3/4 | u43262e78 / u3a3d5fd6 | reject | 第 1 项 `b001_model_missing` |
| 5/6 | u3311ff1c / u35a1478f | reject | 第 1 项 `b001_material_number_invalid_format`（5 位数字） |
| 7/8 | uf2a3e6a35 / u5efbbe51 | ambiguous | 第 1 项 `b001_model_unreadable` |
| 9/10 | u463143f5 / uacad3509 | 90 mm 附签：3.0 pass / 3.1 reject | 第 2 项阈值隔离 |
| 11/12 | u9408e5d1 / u589f46ba | pass | 79 mm < 两版本阈值，附签可用 |
| 13/14 | u1e7f62eb / udd7ef1f | pass | 第 4 项闭区间包含端点 |
| 15/16 | u6e8bf232 / ud5b9c34d7 | reject | 第 4 项 `b001_validity_invalid_date`（2029-02-30） |
| 17/18 | uc9368235c / u154c743f | pass + not_applicable | 适用性（category=练习收纳盒） |
| 19/20 | u906c2da6d / uc6adebe94 | reject | 第 3 项 `b001_certificate_number_mismatch`（不能判成冲突） |

以上形态在 `tests/test_team_a_b001.py` 里都有对应用例；另有版本隔离、证据排序、事实顺序无关、作废标签等回归用例。

## 7. 测试

```powershell
$env:O2_OFFICIAL_DIR='C:\Users\滕启航\Desktop\O2_AI商品审核官_资料包'
py -3 -B -m unittest discover -s tests -p 'test_team_a*.py' -v
```

覆盖：`tests/test_team_a_b001.py`（B001 六项 + 版本隔离）、`tests/test_team_a.py`（R014）、`tests/test_team_a_pipeline.py`（真实 pipeline 顺序回归）。

## 8. 流水线现状（2026-11-22 实测，需要 B/C 修）

用一个「包装图 + 证明图」的假 OCR 走了一遍 `AuditPipeline`（`mode=team`、`extractor=tests.team_b_stub:extract`、`judge=team_a:judge`）：

```
execution_status = completed
label            = ambiguous
applicability    = applicable
reason_code      = b001_model_unknown
official validator: []
```

结论：A 侧的输出能过官方校验器，但**当前流水线接的 `src/evidence/ocr_extractor.py` 只发 `batch_number` 一个事实**，不发 `model` / `material_number` / `void_mark` / 三个关系，所以任何 B001 单元都会稳定落到 `ambiguous`。

要做的事（B 侧）：把 `src/evidence/ocr_stage7.py:extract` 包成流水线签名（`extract(context, read_material)`）并让 config 指过去，同时补齐 `certificate_no`、`covered_models`；`package_longest_edge_mm` 走申报字段，不需要抽。

## 9. 边界与已知近似

- `void_mark` 是页级判定：同页既有作废标签又有有效标签时会一起作废，需要 B 按标签对象发事实才能精确。
- 证明侧若同一份文件多页分别给出不同有效期，按第 5 项判冲突；这是规则字面口径，若实际材料是「续期」需要老师澄清。
- `review_date` 缺失时第 4 项判 unknown（`b001_review_date_unknown`），不按当天日期替代。

