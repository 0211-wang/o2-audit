# A 侧 F09：跨材料关系核验（R049–R054）

本文件记录 `team_a.py` 中 R049–R054 的判定口径、证据取舍和对 B 的字段要求。
六条规则同属「跨材料关系核验」族（`rule_family` 见 `01_规则包/进阶规则60条.jsonl`），
材料角色都是 `["product_photos", "package_photos", "certificate_pages", "declared_metadata"]`，
实现版本只有 3.0。

## 1. 覆盖范围

| 规则 | 标题 | 一句话口径 | 公开真值 |
| --- | --- | --- | --- |
| R049 | 材料编号三方一致 | 包装、证明首页、商品申报三方编号须相同，任意两方一致不满足 | — |
| R050 | 组件与型号配对 | 证明组件表的 `component_id`—型号配对须与申报清单逐项一致 | DEV-52 ~ DEV-55、V034-MATRIX-DEV-1 ~ 4 |
| R051 | 批次号落在区间 | 包装数字批次号须在证明给出的数字闭区间内，前导零不影响数值 | — |
| R052 | 规格对应唯一 | 申报型号的证明规格须等于包装规格，不得借用另一型号的规格 | — |
| R053 | 包装与附图锚点 | 包装主型号与材料编号须同时匹配证明附图的可见字段 | — |
| R054 | 同号证明联系方冲突 | 同号且均未作废的两份证明联系方不同 → ambiguous，不自行选最新 | — |

公开集里这一族只有 R050 有标注单元，共 8 个：4 个文字箭头例（DEV-52 ~ DEV-55，
`a → EDU-753` 形式，真值 pass / reject / reject / ambiguous）与 4 个矩阵黑点例
（`V034-MATRIX-DEV-*`，真值 pass / reject / ambiguous / reject）。矩阵例的配对关系画成表格里的
黑点（行=组件、列=型号），公开证据只保留行/列标签文本，因此 A 侧在 typed 事实缺失时
①先解析箭头行文本、②再用 `team_a_graphics` 解码网格黑点。真实链路 8/8 与 gold 一致。

## 2. 四个共用机制

### 2.1 按侧取数，不跨侧顶替

```python
_package_materials(context)      # role ∈ package_photos / tag_photos
_certificate_materials(context)  # role ∈ certificate_pages，按 page_index 升序
_package_field(...)              # 包装侧取值
_first_page_field(...)           # 证明首页取值
```

R049 要同时看包装侧、证明首页和 `metadata.material_number` 三个来源；R051 的批次号只在包装侧、
区间只在证明侧；R053 的包装锚点与附图锚点分属两侧。B 目前会把包装标签上的“材料编号”和证明页上的
“材料编号”都抽成 `material_number`/`certificate_no`，如果按 key 全局取值，R049 与 R053 会把
同一侧的值当成两方，产生假“一致”。所以每条规则都从 `context["materials"]` 的 role 出发，
再用 `_side_segments(evidence_index, materials)` 把行文本限定到该侧材料上。

### 2.2 单材料读，再按侧合并

`_material_field(view, evidence_index, material_id, keys, labels)`（F08 已引入）把一次读取限定在一份
材料内：类型化事实优先（按 `_fact_material_ids` 判断归属），没有事实时再按“字段名：值”行文本回退。
`_material_field_all(...)` 对同一侧的多份材料逐个调用，再用 `_combine_fields` 合并：

| 单材料结论 | 合并结论 |
| --- | --- |
| 多份给出不同值 | `conflict`（覆盖型号/规格表用 `multiple_ok=True` 时为 observed） |
| 任一不可读 | `unreadable` |
| 全部缺失 | `absent` |

合并结果额外带 `by_material`（`material_id -> 单材料结果`）与 `materials`，R043 的“首页”和
R054 的“逐份比较”都依赖它。

### 2.3 确证不满足优先于未知

判定顺序固定为：

1. 两侧都已读出、且值不同 → **reject**（规则原文的“不一致/不符合”是已确证的不满足）；
2. 任一侧不可读 → **ambiguous**（证据不足，不能倒推成 reject）；
3. 字段缺失 → 按规则语义：R050 组件“逐项一致”缺项即 reject；R052/R053 表或锚点缺失 → ambiguous；
4. 全部满足 → pass。

这与总则“已有确证不满足项且无特别优先条款时，其他未知项不得把 reject 改成 ambiguous”一致。

### 2.4 没有类型化键时按行文本恢复

F09 里只有 `material_number`/`certificate_no`/`batch_number`/`model`/`spec`/`void_mark` 有类型化键。
组件表、规格表、附图字段、联系方都还没有，先用正则从证明页/包装页的行文本恢复：

| 结构 | 正则 | 例 |
| --- | --- | --- |
| 组件 → 型号 | `_COMPONENT_PAIR`：`^(?:组件\s*)?(?P<component>[A-Za-z][A-Za-z0-9_]{0,7})\s*(?:→\|->\|=>\|：\|:)\s*(?P<model>.*)$` | `a → EDU-753` |
| 型号 → 规格 | `_SPEC_PAIR`：型号 + 箭头/冒号 + `数值 单位`，IGNORECASE | `EDU-753 → 500 mL` |
| 批次区间 | `_BATCH_RANGE`：`批次(号)? 区间/范围：100-200` | `批次区间：100-200` |
| 附图锚点 | 标签词表 `_APPENDIX_MODEL_LABELS` / `_APPENDIX_NUMBER_LABELS` | `附图型号：EDU-753` |
| 联系方 | 标签词表 `_CONTACT_LABELS` | `联系方：甲公司` |

裸掩码（整行不可读、连字段名一起丢）由 `_split_field_segments` 独立成段，`_material_field` 会把它
记成 unreadable 而不是 absent。

## 3. 逐条判定

### R049 材料编号三方一致

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 三方都读出且互不相同 | reject | `material_number_mismatch` |
| 只有两方读出（含两方一致） | ambiguous | `material_number_incomplete` |
| 某一方不可读 | ambiguous | `material_number_incomplete` |
| 三方都读出且相同 | pass | `material_number_consistent` |

“三方”指包装侧、证明首页、`metadata.material_number`。申报侧没有写编号时不能默认“一致”。

### R050 组件与型号配对

判定消费**三级路径**，逐级回退：

1. **B 的 typed 事实 `component_model_pair`**（每格一条：observed 值 `组件ID=型号`，斜纹格 unreadable + value=null）——优先。
2. **箭头行文本 `a → EDU-753`**：`_r050_arrow_pairs` 在证书材料的整页证据文本（用「；」拼接、不切段）里找 `组件 → 型号`；型号为空或 `{MASK}` 记入不可读集合。
3. **矩阵黑点视觉解码**（`_r050_grid_decode`，需要 `_material_root` 与图像）：文本含「网格/黑点」时，按竖网格线（宽 ≤2px、高 ≥100px 的细线 glyph）划分列、按 y 等分划分行，黑点 = area ≥100 的 solid 块，用最近格心解码出 `组件ID=型号`；申报配对没有黑点的格子用 `ink_fraction ≥ 0.04` 判斜纹（斜纹 → unreadable，空白 → 缺失）；标签顺序按证据文本出现顺序对应空间顺序（左→右、上→下）。
4. 都拿不到配对 → ambiguous `component_pairing_unknown`。

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 申报清单为空/不可读 | ambiguous | `declared_components_unknown` |
| 证明里没有可消费的配对（三级路径都空） | ambiguous | `component_pairing_unknown` |
| 已知错配：组件型号与申报不同（黑点配对不在申报清单） | reject | `component_model_mismatch` |
| 多出申报清单没有的组件 | reject | `component_undeclared` |
| 申报配对所在格确认空白（缺组件且无斜纹） | reject | `component_missing` |
| 存在斜纹格且可能藏缺失/错配（缺组件 + 有斜纹，或全对有斜纹） | ambiguous | `component_model_unreadable` |
| 逐项一致且无斜纹 | pass | `components_match` |

判定顺序（与 B 口径一致）：先比对已读出的配对（发现不一致立即 reject），再处理多出/缺失；
只有**没有已知错配**时，斜纹格（不可读）才降级为 ambiguous。
型号用 `model_key` 归一（大小写、空格、连字符），组件 ID 用 `normalize_text`。

公开集验证：R050 八个矩阵单元（2 组件 ×4 + 3 组件 ×4）经真实 build/infer 全部与 gold 一致
（pass 2 / reject 4 / ambiguous 2，其中 2 组件单位走箭头文本路径、3 组件单位走黑点视觉解码）。

### R051 批次号落在闭区间

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 包装批次号不可读 | ambiguous | `batch_number_unreadable` |
| 没有读到包装批次号 | ambiguous | `batch_number_unknown` |
| 批次号不是非负整数（如 `20320229-753`） | reject | `batch_number_invalid` |
| 证明没有可判读区间 | ambiguous | `batch_range_unknown` |
| 区间下限 > 上限 | reject | `batch_range_invalid` |
| 批次号在区间外 | reject | `batch_out_of_range` |
| 批次号落在 `[low, high]` | pass | `batch_in_range` |

`_batch_int` 先去掉前导零再转整数，所以 `000123` 与 `123` 等价；区间端点可等于。
区间优先读 `batch_min`/`batch_max` 类型化事实，没有才用 `_BATCH_RANGE` 行文本。

### R052 规格对应唯一

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 没有申报型号 | ambiguous | `declared_model_unknown` |
| 没有读到包装规格 | ambiguous | `package_spec_unknown` |
| 证明没有“型号—规格”表 | ambiguous | `certificate_spec_table_unknown` |
| 表里没有申报型号 | ambiguous | `declared_spec_unknown` |
| 包装规格等于申报型号的规格 | pass | `package_spec_matches` |
| 包装规格恰好是另一型号的规格 | reject | `spec_borrowed_from_other_model` |
| 包装规格与该型号规格不同 | reject | `package_spec_mismatch` |

“借用”优先于普通不一致报告：如果证明表里另一型号的规格正好等于包装规格，说明包装上的值来自
另一型号，这正是规则要禁止的情形。`_spec_key` 做小写、去空格与单位别名归一（`毫升→ml` 等），
**不做单位换算**（`0.5 L` 与 `500 mL` 会判不一致，见 §8）。

### R053 包装与附图锚点

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 包装侧没有同时读到主型号与材料编号 | ambiguous | `package_anchor_unknown` |
| 附图字段不可读 | ambiguous | `appendix_anchor_unreadable` |
| 附图没有型号/编号字段 | ambiguous | `appendix_anchor_missing` |
| 型号或编号不一致 | reject | `appendix_anchor_mismatch` |
| 两个锚点都一致 | pass | `appendix_anchor_matches` |

型号按 `model_key` 比较，编号按 `normalize_text` 比较（只去首尾空白）。规则明确“只有图案、颜色或
版式相似不满足”，所以附图没有文字字段时判 ambiguous，不猜图案。

### R054 同号证明联系方冲突

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 不足两份有效证明（含只有一份） | pass + not_applicable | `rule_not_applicable` |
| 同号证明联系方不同 | ambiguous | `contact_party_conflict` |
| 同号证明里有一份联系方没读到 | ambiguous | `contact_party_unknown` |
| 同号证明联系方一致 | pass | `contact_party_consistent` |

“有效”= 该材料上有 observed 的 `void_mark=true` 时视为作废并跳过（`void_mark` 归属按证据材料判断）。
规则要求“不自行选最新上传文件”，所以冲突时只报 ambiguous，不按页码或上传顺序挑一份。

## 4. 证据策略

- 每条 `_decision` 的 refs 由参与判定的各侧读取结果拼接：包装侧行/事实的证据 id + 证明侧行/事实的
  证据 id，评审能同时看到“包装写的是什么”和“证明写的是什么”。
- 行文本回退命中时保留该行 `evidence_id`；同一材料多行证据的 id 必须互不相同（pipeline 以
  `evidence_id` 为键，重复会让 A 只看到最后一行）。
- 判定结果 evidence_refs 为空时，`judge()` 末尾的兜底会取该单元排序后的第一条证据（applicable 且
  无悬挂引用时），避免协议校验报 `required_visual_evidence_missing`。

## 5. 版本隔离

`VERSION_SUPPORT` 给 R049–R054 都登记了 `("3.0",)`。版本不是 3.0 时 `judge()` 直接返回
`rule_version_unsupported` 错误结果，不套用邻近版本口径。

## 6. 对 B 的字段要求

| 需要的事实 | 当前状态 | 建议键/文本 |
| --- | --- | --- |
| 包装材料编号 | 有（`material_number`） | — |
| 证明首页材料编号 | 有（`certificate_no`） | — |
| 申报材料编号 | 有（`metadata.material_number`） | — |
| 包装批次号 | 有（`batch_number`） | — |
| 证明批次区间 | 无 | 文本 `批次区间：100-200`，或 `batch_min`/`batch_max` |
| 组件表配对 | 无 | `component_pairs: [{component_id, model}]`，或保序行 `a → EDU-753` |
| 型号—规格表 | 无 | `spec_pairs: [{model, spec}]`，或行 `EDU-753 → 500 mL` |
| 证明附图型号/编号 | 无 | `appendix_model`/`appendix_material_number`，或 `附图型号：…` 行 |
| 证明联系方 | 无 | `contact_party`，或 `联系方：甲公司` 行 |
| 作废标记 | 有（`void_mark`） | 需要挂在被作废的那份证明材料的对象上 |
| 组件表配对（矩阵） | 有（`component_model_pair`） | 每格一条：observed 值 `组件ID=型号`（如 `T2=P438`）；斜纹格 unreadable + value=null；evidence 每格一条、location 标 `RrCc` |

`component_model_pair` 是 B 2026-11-23 新增的 R050 输出格式：配对（黑点）已由 B 侧网格检测解析，
A 直接消费；斜纹（不可读）格不传值。没有该 key 时 A 回退箭头行文本；矩阵图（行=组件、列=型号、
黑点=配对）没有 typed 事实时，A 用 `team_a_graphics` 自己解码网格黑点（公开集八个矩阵单元实测 8/8 与 gold 一致）。

## 7. 测试

`tests/test_team_a_f09.py` 共 52 例：

| 组 | 例数 | 覆盖 |
| --- | --- | --- |
| R049 | 6 | 三方一致、两处不同、申报缺、两方一致、证明不可读 |
| R050 | 21 | 文本：一致、配对交换、缺项、不可读、多出、矩阵只有标签、申报清单缺；typed：全对、交换、多出、缺组件无斜纹、缺组件+斜纹、全对+斜纹、冒号分隔符、typed 压过文本；箭头：无空格、空型号、掩码型号；矩阵视觉：黑点全对、交换、缺格空白、缺格斜纹 |
| R051 | 7 | 区间内、越界、非数字、无区间、下限>上限、前导零、不可读 |
| R052 | 6 | 一致、不同、借用他型号、包装缺、表缺、申报型号不在表 |
| R053 | 5 | 一致、编号不同、附图缺、包装锚点缺、附图不可读 |
| R054 | 4 | 联系方冲突、一致、单份 not_applicable、作废一份 not_applicable |
| 版本隔离 | 1 | 非 3.0 → `rule_version_unsupported` |
| R050 公开 | 2 | DEV-52 ~ 55 文字例逐例等于 gold；矩阵例断言 ambiguous |

公开 4 个文字例的顺序断言为 `["pass", "reject", "reject", "ambiguous"]`。

## 8. 已知边界

1. **矩阵式组件表的视觉解码前提**：需要 `_material_root`（pipeline 对 R050 注入）与包装照片；
   图像缺失时落回 `component_pairing_unknown`（ambiguous）。网格线太短（<100px）或黑点太小（<100px²）
   时解码会失败，需要 B 的 `component_model_pair` 兜底。
2. **组件表/规格表/附图/联系方暂无类型化键**：只能依赖行文本格式，OCR 换行或标签改写会让字段读不到，
   退化成 ambiguous 而不是错误 reject。
3. **规格比较不做单位换算**：`0.5 L` 与 `500 mL` 会判不一致（规则原文要求“等于包装规格”，
   是否允许换算需要产品口径确认）。
4. **R054 的作废归属**依赖 `void_mark` 事实的证据落在哪份材料上；一张图里有两份证明时无法区分。
5. **R049 的申报侧只读 `metadata.material_number`**：其它申报编号键（如 `declared_material_number`）
   作为兼容别名读取，但不会从证明或包装侧顶替。
6. **R051 的区间只认“批次区间/批次范围”**：证明用其它措辞（如“适用批次：100 至 200”）时读不到，
   判 ambiguous。
