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

阈值（唯一随版本变化的口径）：**优先读产物配置**，其次是公开默认值。

```python
artifact["config"]["rules"]["B001"]["thresholds_mm"][version]   # 1) 产物配置（推荐）
artifact["config"]["thresholds_mm"][version]                    # 2) 兼容顶层写法
team_a.B001_THRESHOLDS_MM[version]                              # 3) 未配置时的公开默认
```

`config/team.json` 是随仓库提供的模板，改了阈值只需重建产物（`build`），不用改代码；这也是「迭代不重写判定逻辑」的落地方式。

| 版本 | 默认阈值 | 语义 |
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
5. **全部满足** → `pass` + `requirements_met`。

## 3. 六项判定矩阵

| 项 | 检查内容 | 通过条件 | 不满足（reject） | 未知（ambiguous） |
| --- | --- | --- | --- | --- |
| 1 | 包装有“型号”“材料编号”，型号等于申报型号，编号符合 `QLAB-` + 6 位数字 | 两字段都能读到、型号按总则归一化后相等、编号格式合规 | `package_not_submitted` / `valid_label_missing` / `model_missing` / `model_mismatch` / `material_number_missing` / `material_number_invalid` | `model_unreadable` / `model_unknown` / `model_conflict` / `material_number_unreadable` / `material_number_unknown` / `material_number_conflict` / `declared_model_unknown` |
| 2 | 两字段在同一张标签；按尺寸判断附签是否可用；附签须可见连接关系 | `same_label=true` 且（`carrier=outer_package` 或 `size_mm < threshold` 且 `tag_link_visible=true`） | `fields_on_separate_labels` / `tag_not_allowed` / `tag_connection_not_visible` | `same_label_unknown` / `carrier_unknown` / `carrier_conflict` / `package_size_unknown` / `tag_connection_unknown` |
| 3 | 证明文件四字段齐备；编号与包装一致；覆盖型号含申报型号 | 编号相同、覆盖型号命中、无通配符 | `certificate_not_submitted` / `certificate_field_missing` / `certificate_number_mismatch` / `covered_model_missing` / `covered_model_wildcard` / `covered_model_not_covered` | `certificate_number_unreadable` / `certificate_number_unknown` / `certificate_number_conflict` / `covered_model_unreadable` / `covered_model_unknown` / `declared_model_unknown` |
| 4 | 起始日 ≤ 截止日，`review_date` 落在闭区间内 | 两个日期合法、顺序正确、审核日包含端点 | `validity_invalid_date` / `validity_invalid_format` / `validity_order_invalid` / `validity_not_in_period` | `validity_field_missing` / `validity_unreadable` / `validity_unknown` / `review_date_unknown` |
| 5 | 同包装多标签冲突 / 同号证明文件有效期冲突 | 无冲突 | ——（冲突只判 ambiguous） | `material_number_conflict` / `certificate_validity_conflict` |
| 6 | 汇总 | 六项全覆盖 | 任一项 reject | 无 reject 但有未知 |

补充口径：

- 材料编号比较只做 `NFKC` + 首尾去空白；格式校验用 `_MATERIAL_NUMBER = QLAB-\d{6}`，`QLAB-` 前缀必须大写，位数必须是 6（5 位、7 位、字母 O/0 混用都算不合格）。
- 型号比较用 `model_key()`：忽略拉丁大小写、半角空格、半角连字符；**不做** O↔0、I↔1 的等价。
- 日期支持 `YYYY-MM-DD`、`YYYY/MM/DD`、`YYYY.MM.DD`、`YYYY年M月D日`；用 `datetime.date` 校验真实公历（`2029-02-30` → `validity_invalid_date`）。
- “缺失”只在字段确实不存在时成立；`unreadable` 一律走 unknown，不能用申报型号或其它材料的同名字段补齐。
- 通配符/系列简称：`* ＊ × ～ ~ ? ？ 系列` 任一出现即 `covered_model_wildcard`。
- 第 5 项的冲突判定按材料分侧：包装侧编号集合与证明侧编号集合比较，**包装编号 ≠ 证明编号是 `certificate_number_mismatch`（reject），不是冲突**（对应公开集示例 19/20）。
- 作废：`void_mark=true` 且带 `object_id` 时按**对象级**作废——只排除被标作废的那张标签，同页的有效标签继续参与判定；只有 B 退回旧格式（`void_mark` 事实没有 `object_id`）时才退化为材料级（整页作废）。作废对象不能单独满足要求（`valid_label_missing`）。
- 第 1 项内部也遵守「已确证不满足优先」：型号 `unreadable` 与编号格式非法同时出现时返回 `reject` + `material_number_invalid`，不被型号的未知降级为 `ambiguous`。

## 4. 证据（evidence_refs）

- 每条结论带 `evidence_refs`，指向 B 的 `evidence_id` + `page`，排序由 `_evidence_sort_key` 统一（material → page → text → bbox → id），保证同一输入多次运行结果稳定。
- `applicability=applicable` 且 `execution_status=completed` 时证据不得为空（`contracts.visual_evidence_required`），因此 `_b001_refs` 在六项都没产出 ref 时回落到单元内排序后的第一条证据；这是兜底，不代替真实定位。
- `rule_results[0]["items"]` 会附带六项逐项状态（item/status/reason_code），便于评审核对是哪一项不满足；pipeline 不使用该字段。

## 5. 对 B 的字段要求（当前缺口）

| 事实 | 用途 | 现状（v1.1） |
| --- | --- | --- |
| `model`（包装侧） | 第 1 项型号比对 | 已有，带 `object_id` |
| `material_number`（包装侧） | 第 1 项编号格式 | 已有，带 `object_id` |
| `material_number`（证明页） | 第 3 项编号一致 | 已有；过渡期当 `certificate_no` 用 |
| `certificate_no` | 第 3 项编号 | v1.1 已发 |
| `covered_models` | 第 3 项覆盖型号 | v1.1 已发（A 仍保留用证明侧 `model` 兜底的兼容分支） |
| `valid_from` / `valid_to` | 第 4 项有效期 | 已有（注意 `截止日` 是 `有效截止日` 的子串，B 侧要最长优先） |
| `void_mark` | 作废标签 | 已有，带 `object_id` |
| `objects[]` / `relations[]` | 第 2 项「同一张标签」与附签连接 | v1.1 已发（`pipeline.B001_RELATION_ENDPOINTS` 校验） |
| `package_longest_edge_mm` | 阈值比较 | 申报字段，不需要 B 抽 |

已知近似：`void_mark` 在 v1.1 已带 `object_id`，A 按标签对象作废；只有 B 退回旧格式（无 `object_id`）时才退化为页级判定。

## 5.1 v1.1 对象层（objects / relations）

`b_result` 新增两个集合，A 用它们取代「按 key 全局收集」：

- `objects[]`：`{object_id, kind, evidence_refs}`，`kind ∈ package | label | tag | certificate`。
- `relations[]`：`{kind, from_object_id, to_object_id, status, evidence_refs}`，`status ∈ observed | absent | unknown`。
  - `label_on_carrier`：`label` → `package` 或 `tag`，决定载体是 `outer_package` 还是 `attached_tag`。
  - `tag_attached_to_package`：`tag` → `package`，`observed` 才算「附签与包装的连接关系可见」。

第 1/2 项改按标签对象聚合（`_b001_label_state`）：

| 形态 | 结论 |
| --- | --- |
| 同一 `label` 上同时读到 `model` 与 `material_number` | 第 1 项通过，第 2 项 `same_label=true` |
| 型号在 A 标签、编号在 B 标签 | 第 2 项 reject `fields_on_separate_labels` |
| 标签被 `void_mark=true` 作废（事实带 `object_id`） | 只排除该标签对象；同页有效标签照常参与，仍可通过判定 |
| 标签与作废标签同页（旧格式，`void_mark` 无 `object_id`） | 退化为整页作废，属已知近似 |
| 载体 `to_object.kind=tag` 且 `tag_attached_to_package=observed` | 附签可用性按尺寸阈值判 |
| `tag_attached_to_package=unknown` 或无该关系 | 第 2 项 ambiguous `tag_connection_unknown` |
| `tag_attached_to_package=absent` | 第 2 项 reject `tag_connection_not_visible` |

## 5.2 取信顺序（同对象旧事实 vs 新关系记录）

B 在过渡期会同时发扁平事实（`same_label` / `carrier` / `tag_link_visible`）和 v1.1 关系（`label_on_carrier` / `tag_attached_to_package`），两者可能互相矛盾；A 固定按三级取信，`relation(name)` 实现：

1. **同一 `object_id` 上的事实**优先于全单元事实（标签自己的 `carrier` 只描述这张标签）。
2. **B 发的事实**优先于 `objects[]` + `relations[]` 的端点推断（`_b001_state_relations` 只做兜底）。
3. 两者都没有 → `unknown`（第 2 项判 `tag_connection_unknown` / `same_label_unknown`，不猜 `false`）。

即：B 的事实 > B 的关系 > 对象端点推断 > unknown。回归用例见 `ObjectLayerTests.test_b_side_carrier_fact_wins_over_the_label_endpoint` 与 `test_package_label_without_a_carrier_fact_ignores_the_threshold`。

兼容：B 若只发扁平 `facts[]`（无 `object_id`、无 `objects[]`），A 自动回落到旧的全局收集路径，旧测试与旧产物不回归。

对齐脚本（C 提供的夹具 + 派生 3 例，共 6 例）：

```powershell
py -3 tools/check_b001_team.py          # 期望 "passed": true
```

## 6. 公开集 20 个 B001 单元对照

| 示例 | 单元（3.0 / 3.1） | 期望 | 命中项 |
| --- | --- | --- | --- |
| 1/2 | ua9df5148 / u30afcc84 | pass | 全部满足 |
| 3/4 | u43262e78 / u3a3d5fd6 | reject | 第 1 项 `model_missing` |
| 5/6 | u3311ff1c / u35a1478f | reject | 第 1 项 `material_number_invalid`（5 位数字） |
| 7/8 | uf2a3e6a35 / u5efbbe51 | ambiguous | 第 1 项 `model_unreadable` |
| 9/10 | u463143f5 / uacad3509 | 90 mm 附签：3.0 pass / 3.1 reject | 第 2 项阈值隔离 |
| 11/12 | u9408e5d1 / u589f46ba | pass | 79 mm < 两版本阈值，附签可用 |
| 13/14 | u1e7f62eb / udd7ef1f | pass | 第 4 项闭区间包含端点 |
| 15/16 | u6e8bf232 / ud5b9c34d7 | reject | 第 4 项 `validity_invalid_date`（2029-02-30） |
| 17/18 | uc9368235c / u154c743f | pass + not_applicable | 适用性（category=练习收纳盒） |
| 19/20 | u906c2da6d / uc6adebe94 | reject | 第 3 项 `certificate_number_mismatch`（不能判成冲突） |

以上形态在 `tests/test_team_a_b001.py` 里都有对应用例；另有版本隔离、证据排序、事实顺序无关、作废标签等回归用例。

## 7. 测试

```powershell
$env:O2_OFFICIAL_DIR='C:\Users\滕启航\Desktop\O2_AI商品审核官_资料包'
py -3 -B -m unittest discover -s tests -p 'test_team_a*.py' -v
```

覆盖：`tests/test_team_a_b001.py`（B001 六项 + 版本隔离）、`tests/test_team_a.py`（R014）、`tests/test_team_a_pipeline.py`（真实 pipeline 顺序回归）。

## 8. 流水线现状（v1.1，2026-11-22 复核）

- 配置：`config/team.json` 里 `"extractor": "src.evidence.ocr_full:extract"`（B 的 v1.1 适配器，`extended=True` 并补 `objects`/`relations` 空数组），`"judge": "team_a:judge"`。
- 端到端：`tools/check_b001_team.py` 用真实 `AuditPipeline` + C 的 B001 夹具跑 6 个用例，6/6 `correct`，`"passed": true`。
- 仍由 B 负责的缺口：`ocr_full` 的 OCR 依赖真实图片，公开集跑全量仍要等 B 的字段抽取在真实图上稳定；A 侧不依赖 OCR 细节，只用契约字段。

## 9. 边界与已知近似

- `void_mark` 带 `object_id` 时按对象作废（v1.1，同页有效标签不受影响）；只有旧格式事实没有 `object_id` 时才退化为页级，这是为兼容旧 B 输出保留的近似。
- 证明侧若同一份文件多页分别给出不同有效期，按第 5 项判冲突；这是规则字面口径，若实际材料是「续期」需要老师澄清。
- `review_date` 缺失时第 4 项判 unknown（`review_date_unknown`），不按当天日期替代。

