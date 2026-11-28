# A 侧 F01 + F02 判定说明（R001–R012）

本文记录 A 侧对 F01（证据完整性）与 F02（商品身份与型号）两族共 12 条规则的实现口径。
规则原文来自 `01_规则包/进阶规则60条.jsonl`，版本均只有 3.0。

## 1. 覆盖范围

| 规则 | 主题 | 主要输入 | 结论词（reason_code） |
| --- | --- | --- | --- |
| R001 | 主视图四边界可见 | package/product 材料、`boundary_visible`、`is_standard_front_view` | `main_view_complete` / `boundary_cropped` / `boundary_unknown` / `main_view_unknown` / `main_view_missing` |
| R002 | 申报检查面齐全 | `required_faces`、`material_context[*].face_id` | `faces_complete` / `required_face_missing` / `face_unknown` / `required_faces_unknown` |
| R003 | 证明文件页序完整 | `certificate_total_pages`、`certificate_pages` 的 `page_index` | `pages_complete` / `certificate_page_missing` / `page_out_of_range` / `page_unreadable` / `total_pages_unknown` / `certificate_not_submitted` |
| R004 | 附签连接关系可见 | `objects[]` + `tag_attached_to_package` 关系 / `tag_link_visible` 事实 | `tag_connection_observed` / `tag_detached` / `tag_connection_unknown` |
| R005 | 遮挡字段的补充视图 | `target_field`、逐材料字段读取、材料编号/批次号/序列号关联 | `no_occlusion` / `supplement_verified` / `supplement_mismatch` / `supplement_identity_unknown` / `supplement_missing` |
| R006 | 批次号/序列号须实拍 | `batch_number`/`serial_number` 事实 + `material_context[*].source_type` | `photo_evidence` / `render_evidence_not_allowed` / `source_type_unknown` |
| R007 | 包装型号 = declared_model | `model` 事实或“型号”文本 | `model_matches` / `model_mismatch` / `model_missing` / `model_unreadable` / `model_conflict` |
| R008 | 组件型号集合一致 | `declared_component_models` / `declared_components`、`component_models` 事实或“组件型号”文本 | `components_match` / `component_model_mismatch` / `declared_components_unknown` / `component_list_unknown` |
| R009 | 独立商品序列号唯一 | `declared_quantity`、`serial_number` 事实或“序列号”文本 | `serial_numbers_unique` / `serial_number_duplicate` / `serial_number_missing` / `serial_number_mismatch` / `serial_number_unreadable` / `declared_quantity_unknown` |
| R010 | declared_model 须匹配主型号 | “主型号”“兼容型号”文本或 `model`/`model_compatible` 事实 | `main_model_matches` / `declared_model_in_compatible` / `main_model_mismatch` / `main_model_unreadable` / `main_model_missing` |
| R011 | 旧型号替代关系 | `old_model` 事实、证明文件正文 | `substitution_relation_found` / `no_substitution_relation` / `substitution_direction_invalid` / `certificate_not_submitted` |
| R012 | 0/1 视觉相似字符 | `declared_model`、包装型号 | `characters_match` / `similar_character_mismatch` / `model_unreadable` |

不适用的形态统一返回 `pass + rule_not_applicable`（R004 无附签、R006 无批次号/序列号、
R009 单件、R010 既无主型号也无兼容型号、R011 无旧型号、R012 型号不含 0/1）。
申报信息本身缺失（如没有 `declared_model`）返回 `ambiguous + unknown`。

## 2. 共用机制

### 2.1 三个取值层

1. **类型化事实**（首选）：`view["facts"][key]`，由 B 的 `ocr_full` 产出。
2. **证据原文**（回退）：`_text_lines(evidence_index)` 把每条 evidence 的 `evidence_text`
   按 `；`/`;` 切成分段，只有下一段本身匹配 `字段：值` 才算新字段，否则拼回上一段的值。
   这样“型号：EDU-753；材料编号：QLAB-753826”能拆成两个字段，而值里自带分号的
   “兼容型号：A；B”不会被截断。
3. **任务元数据**：`required_faces`、`certificate_total_pages`、`target_field`、
   `declared_model`、`declared_components`、`declared_quantity`，以及
   `material_context[material_id]` 下的 `face_id` / `source_type` / `is_standard_front_view`。

`_field` 作用于整张单元（跨材料），`_read_material_field` 限定在单份材料内——R005 的
遮挡判断必须知道“这一份图里的目标字段是否不可读”，不能把别的材料的可读值借过来。

### 2.2 裸掩码约定

公开集把**整行不可读**的字段表示为只有一个 `{MASK}`（连“字段：”标签都不保留）。
因此：

- `_split_field_segments` 把裸掩码当成独立分段，不拼到上一个字段的值上；
- `_field` / `_read_material_field` 在目标字段标签缺失、但同一份材料里存在裸掩码时，
  判为 `unreadable`（而不是 `absent`）。

这条约定直接决定 R005 与 R010 的公开 4 例：若按“缺失”处理会得到 `reject`，
而真值要求 `ambiguous`。

### 2.3 状态到结论

| 字段状态 | 缺省结论 | 说明 |
| --- | --- | --- |
| observed | 进入逐条比较 | 归一化后比较（型号按总则，编号只 NFKC + 去首尾空白） |
| absent | reject（`*_missing`） | “完整清晰的检查范围内不存在”才算缺失 |
| unreadable | ambiguous（`*_unreadable`） | 不可读 ≠ 缺失 |
| conflict | ambiguous（`*_conflict`） | 多份材料给出不同值 |
| not_submitted | ambiguous | 承载该字段的材料没提交 |

## 3. 逐条判定要点

### R001 主视图
有 package/product 材料才算“有外包装”。`boundary_visible` 事实为 false → `boundary_cropped`；
为 true 且无 false → `main_view_complete`；没有该事实但 `is_standard_front_view` 为 true →
`boundary_unknown`；两者都没有 → `main_view_unknown`；完全没有包装材料 → `main_view_missing`。

### R002 检查面
`required_faces` 归一化（front/正面/主视图 等别名）。逐材料读 `face_id`：材料没给 face 信息记为
未知面。覆盖到全部要求面 → `faces_complete`；有未知面且缺面 → `face_unknown`（ambiguous）；
面都已知但缺 → `required_face_missing`（reject）。

### R003 证明文件页序
`certificate_total_pages` 缺失 → ambiguous。证明文件材料数量为 0 → reject。按材料顺序读取
`page_index`：出现 1..N 以外的页码 → `page_out_of_range`；页码不可读 → ambiguous；
缺页 → reject。

### R004 附签连接
优先 `objects[]` + `tag_attached_to_package` 关系（observed/absent/unknown），否则看
`tag_link_visible` 事实。没有 tag 对象也没有该事实 → not_applicable。
observed → pass，absent → reject `tag_detached`，unknown → ambiguous。

### R005 遮挡补图
对 package/tag/product 材料逐份读取 `target_field`（默认“型号”），有 unreadable 的记为遮挡；
没有任何遮挡 → `no_occlusion` pass；有遮挡但没有可读目标字段的补图 → `supplement_missing` reject。
对每份遮挡图用 `材料编号`/`批次号`/`序列号` 找同一张标签的关联值：补图与遮挡图任一关联字段相交 →
`supplement_verified`；**材料编号两侧都可读且不相交 → 明确属于其他标签，`supplement_mismatch`**；
其余关联字段都不可读、无法比较 → ambiguous。判定顺序：相交 pass 最先，编号明确不同 reject 次之，
完全不可比才 ambiguous（公开例「补图明确属于其他标签」即按此判 reject）。

### R006 证据来源
只有 observed 的 `batch_number`/`serial_number` 才需要核验；都没有 → not_applicable。
用事实的 evidence → material_id 反查 `source_type`：render/design/渲染图 → reject；
photo/实拍 → pass；其它或缺失 → ambiguous。

### R007 包装型号
`declared_model` → 包装“型号”/“主型号”（事实 `model`/`main_model` 优先）。
按总则 `model_key` 比较（忽略大小写、半角空格、半角连字符；O/0、I/1 不等价）。

### R008 组件集合
申报侧取 `declared_component_models`（列表或字符串）或 `declared_components`（`[{component_id, model}]`）；
观察侧取 `component_models` 事实或“组件型号”文本。两侧都归一化成集合后比较，多一个少一个都 reject。
观察侧完全不可见 → ambiguous。

### R009 序列号
`declared_quantity` 缺失或不是正整数 → ambiguous `declared_quantity_unknown`；≤ 1 → not_applicable。
有重复值 → `serial_number_duplicate` reject；可取序列号数量少于申报件数且存在不可读 → ambiguous，
否则 `serial_number_missing` reject；数量多于申报件数 → `serial_number_mismatch` reject；
全部唯一且数量一致 → pass。

### R010 主型号 vs 兼容型号
申报型号与主型号一致 → pass；主型号不一致但申报型号出现在兼容型号里 → `declared_model_in_compatible`
reject；主型号不可读 → ambiguous（不允许用申报型号或兼容型号回填图像事实）；主型号字段整体缺失 →
`main_model_missing` reject。

### R011 旧型号替代
无 `old_model` 事实 → not_applicable。有旧型号但没有证明文件 → reject。在证明文件正文里要求
**同时出现**旧型号与申报型号，且存在替代动词（替代/替换/取代/升级为/更替/换成/→/->/=>），
并且旧型号出现位置在申报型号之前（方向正确）→ pass；只有并列没有替代动词 → reject。

### R012 视觉相似字符
型号不含 `0`/`1` 时 not_applicable。含 0/1 时逐字符比较：把 `O`→`0`、`I`→`1` 之外不做任何
等价替换；若规范化后相等 → pass；若仅把 0/1 与 O/I 互换后才相等 → `similar_character_mismatch` reject。

## 4. 证据策略

- 每条结论都带 `evidence_refs`；优先用事实自带的 refs，其次用材料内的证据 id。
- R005 的证据同时包含遮挡图与补图的 refs，便于回查“为什么认为是同一字段”。
- R011 的证据包含旧型号事实与证明文件正文所在 evidence。
- 与 B001/F03 一致：applicable 且 completed 时证据不得为空（校验器 `contracts.py:133`），
  兜底逻辑在 `judge()` 末尾统一处理。

## 5. 版本隔离

`VERSION_SUPPORT` 给 R001–R012 登记 `("3.0",)`。任务 `rule_version` 不是 3.0 时直接返回
`execution_status=error` + `rule_version_unsupported`，不套用任何邻近版本口径。

## 6. 对 B 的字段要求

| 规则 | 需要的 key / 信息 | 现状 |
| --- | --- | --- |
| R001 | `boundary_visible` 事实（布尔） | B 未发，暂由 `is_standard_front_view` 与文本兜底 |
| R002 | `material_context[*].face_id` | 任务元数据已有 |
| R003 | 证明材料的 `page_index`、`certificate_total_pages` | `page_index` 来自材料；总页数来自元数据 |
| R004 | `objects[]`（tag/package）+ `tag_attached_to_package` | B 已发 |
| R005 | 逐材料 `型号` 可读性 + `材料编号`/`批次号`/`序列号` | 已可读；同一图多标签仍需 B 分对象 |
| R006 | 证据 → 材料 → `source_type` | 元数据已有 |
| R007/R010/R012 | `model`、`model_compatible` | 已发 |
| R008 | `component_models` 或“组件型号”文本 | B 未发，暂靠文本 |
| R009 | `serial_number` 或“序列号”文本 | B 未发，暂靠文本 |
| R011 | `old_model` + 证明正文 | `old_model` 已发 |

## 7. 测试与验证

- `tests/test_team_a_f01_f02.py`：58 例，覆盖 12 条规则的主要分支、公开集 R005/R010 各 4 例
  （`@skipUnless O2_OFFICIAL_DIR`）、版本隔离 1 例。
- 公开 4 例结果：R005 = pass / reject / ambiguous / pass；R010 = pass / reject / ambiguous / pass。
- 同级回归：`tests.test_team_a`、`tests.test_team_a_b001`、`tests.test_team_a_f01_f02`、
  `tests.test_team_a_f03_f07` 共 229 例通过。
- `tools/check_b001_team.py` 6/6 通过。

## 8. 已知边界

1. **R001** 的 `boundary_visible` 目前只有 B 未实现时才走元数据/文本兜底；B 若发该事实，
   判定会更确定。
2. **R002** 材料完全没有 `face_id` 时记为未知面 → ambiguous，这是故意保守：
   宁可判“看不清”也不把可能存在的一面当成缺失。
3. **R005** 的“同一张标签”依赖材料编号/批次号/序列号的字符串相等；同一张图里有多张
   独立标签时，仍需要 B 的对象层把“图”拆成“标签对象”，否则会把同图另一张标签的编号
   当成同一标签的证据。
4. **R008/R009** 依赖文本兜底（B 尚未发 `component_models`/`serial_number`），
   因此对“组件型号：…”/“序列号：…”的行格式敏感。
5. **R011** 的替代方向判断是“旧型号在文本中出现得更早”，对“…新型号 EDU-753 替代旧型号
   EDU-400”这类倒装句会判成方向相反；目前只按规则原文的常规写法处理。
6. **R012** 只做 0↔O、1↔I 的单向替换检查，不处理其它形近字符（如 5↔S）。
