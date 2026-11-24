# A 侧 F04：标签位置与载体（R019–R024）

本文件记录 `team_a.py` 中 R019–R024 的判定口径、证据取舍和对 B 的字段要求。
六条规则同属「标签位置与载体」族（`rule_family` 见 `01_规则包/进阶规则60条.jsonl`），
材料角色都是 `["product_photos", "package_photos", "tag_photos", "instruction_photos",
"declared_metadata"]`，实现版本只有 3.0。

这一族判的不是“字段写了什么”，而是“字段印在哪里”，所以取值之外只依赖三样东西：

* `metadata.material_context[material_id].face_id`（这个材料拍的是商品的哪一面）；
* `context["materials"][].role`（这是包装、商品本体、附签还是说明纸）；
* 证据记录的归一化 `bbox`（字段在画面中的位置），以及任务元数据里的开封切线。

## 1. 覆盖范围

| 规则 | 标题 | 一句话口径 | 公开真值 |
| --- | --- | --- | --- |
| R019 | 主型号位于包装正面 | 主型号标签须在任务指定的包装正面，只在背面或侧面不满足 | — |
| R020 | 序列号位于商品本体 | 序列号须直接标记或固定在商品本体上，只在外包装/说明纸不满足 | — |
| R021 | 型号与编号同一标签 | 两个字段须在同一张有可辨认边界的标签中，分两张不满足 | DEV-32 ~ DEV-35 |
| R022 | 小包装附签例外 | `package_longest_edge_mm < 80` 可用附签，`≥ 80` 须在外包装 | — |
| R023 | 标签不跨开封切线 | 同时承载两字段的标签，两个字段框都不得被开封切线穿过 | — |
| R024 | 练习标志上半区 | 标准正视图里练习标志中心点须在展示面上半区（中线允许） | — |

公开集里这一族只有 R021 有标注单元（DEV-32 pass / DEV-33 reject / DEV-34 reject /
DEV-35 ambiguous）。四个单元的两个字段框在几何上完全同构、只差平移，标签边界不在
`visible_facts` 里，所以仅凭公开证据无法区分 DEV-32 与 DEV-33——A 侧对这两例只能答
ambiguous。详见 §8.1。

## 2. 四个共用机制

### 2.1 位置结论只从已声明的坐标推导

```python
_material_context(context, material_id)   # face_id / source_type / is_standard_front_view
_role_map(context)                        # material_id -> role
_bbox_tuple(value)                        # 归一化 [x0, y0, x1, y1]，四角排序
_segment_hits_rect(rect, start, end)      # Liang–Barsky 线段 vs 矩形，含端点
```

坐标约定与协议一致：`bbox` 是归一化 `[x0, y0, x1, y1]`，原点左上，`y` 向下增大。
R024 的“上半区”因此是 `(y0 + y1) / 2 <= 0.5`，中线上的标志判 pass。

不从照片内容估计尺寸或比例：R022 的 80 mm 门槛只读申报的 `package_longest_edge_mm`，
R024 的比例只读任务标注的 `is_standard_front_view`。规则原文明确写了“不从照片估计”
“非标准正视图不足以判定比例”，实现照此执行。

### 2.2 “同一张标签”的四级取信

R021 需要“两个字段在同一张有可辨认边界的标签中”。可用的信号依次是：

| 优先级 | 信号 | 结论 |
| --- | --- | --- |
| 1 | `facts` 里的 `same_label` 事实（B 对每个标签簇的判定） | `true` → pass；`false` → reject |
| 2 | 对象层：两个字段的 `object_id` 是否指向同一个 `kind="label"` 对象 | 同一对象 → pass；不同对象 → reject |
| 3 | 视觉边框核验（`_r021_label_borders`）：两字段的 bbox 是否落在同一个有边界的矩形内 | 共享矩形 → pass；各自独立矩形 → reject |
| 4 | 都没有 | ambiguous `same_label_unknown` |

`_same_label_signal(view)` 实现前两级（同一单元里事实与对象层并存时事实优先）；
两字段齐全且前两级无信号时，`_r021_label_borders` 用 `team_a_graphics` 找页面里的标签矩形
（排除整页外框）做视觉核验，需要 `_material_root` 与包装照片。公开集里 B 的 `same_label=true`
与 gold「两个字段有独立边界」冲突的那一例，正是靠视觉边框改判 reject（`fields_on_separate_labels`）。

模型字段缺失时：`same_label` 确认为 true（完整可读标签）→ reject `model_missing`；
无法确认标签结构 → ambiguous `same_label_unknown`（规则原文要求两字段同标签，
gold 对“缺失”的口径是无法确认，见 §8.1）。

### 2.3 字段框与切线的相交

R023 只判“字段框是否被切线穿过”：

```python
_cut_lines(context)   # metadata.opening_cut_lines / opening_edges -> [(material_id, start, end)]
```

`_cut_lines` 兼容三种写法：`endpoints: [[x, y], [x, y]]`、`points: [...]`、
`start/from/p1` 与 `end/to/p2` 分开给。端点缺失或不是二元组的项直接跳过。

相交用 Liang–Barsky 裁剪，端点落在矩形内也算相交；切线只穿过字段框外的空白区域时
不判违规——规则原文写的是“切线只穿过空白边缘可以接受”。切线带 `material_id` 时只与
该材料的字段框比较，避免把另一张图上的切线误用到本图。

### 2.4 载体取值

R022 需要知道材料编号在“外包装”还是“附签”上。`_carrier_value(view)` 先看 facts 里的
`carrier` 事实（`attached_tag` / `outer_package`，含中文同义词），没有事实时退回对象层的
`label_on_carrier` 关系（`to_object_id` 的 `kind` 是 `tag` 还是 `package`）。两条来源
互相矛盾时返回 `conflict`，由各 handler 判 ambiguous 而不是任选一条。

这与 B001 第 2 项的取信顺序一致：B 的事实 > B 的关系 > 端点推断。

## 3. 逐条判定矩阵

| 规则 | 前置不满足 | 确证不满足（reject） | 未知（ambiguous） | 满足（pass） |
| --- | --- | --- | --- | --- |
| R019 | 没有包装正面材料 → `front_view_missing` | 型号只出现在背面/侧面 → `model_not_on_front` | `model_unreadable` / `model_unknown` / `face_unknown` | `model_on_front` |
| R020 | — | 只在包装/附签/说明纸 → `serial_on_packaging` | `serial_number_unreadable` / `serial_number_unknown` / `serial_material_unknown` | `serial_on_product` |
| R021 | 只有编号 → `model_missing`（标签结构确认完整时）或 `same_label_unknown`；只有型号 → `material_number_missing` | 两字段分属不同标签 → `fields_on_separate_labels` | `label_field_unreadable` / `label_fields_unknown` / `same_label_unknown` | `same_label_confirmed` |
| R022 | 编号不可读/缺失 → ambiguous；尺寸缺失 → `package_size_unknown` | `≥ 80` 且载体是附签 → `tag_not_allowed` | `carrier_unknown` | `tag_allowed`（< 80）/ `outer_package_ok`（≥ 80 且外包装） |
| R023 | 标签未同时承载两字段 → pass + `rule_not_applicable` | 任一字段框与切线相交 → `label_crosses_cut_line` | `field_unreadable` / `field_bbox_unknown` | `no_cut_line` / `label_clear_of_cut_line` |
| R024 | 非练习盒 → pass + `rule_not_applicable` | 中心点在下半区 → `mark_in_lower_half` | `practice_scenario_unknown` / `front_view_missing` / `practice_mark_unknown` / `non_standard_view` | `mark_in_upper_half` |

几条容易误判的边界：

* R019 的“正面视图未提交”先于型号取值判断：连正面视图都没有时，读到型号也无法定位，
  规则原文明确按证据不足处理，所以是 `front_view_missing` 而不是 `model_unknown`。
* R020 的“商品本体”只认 `product_photos`。序列号出现在包装、附签或说明纸上都判 reject，
  因为这三类材料都能与商品本体分离；材料角色不在已知集合里才 ambiguous。
* R021 的缺字段：规则要求“两个字段位于同一张标签”。标签结构已确认完整（`same_label` true）
  且明确缺一个字段 → 已确证的不满足，reject `model_missing`；无法确认标签结构时按证据不足
  判 ambiguous `same_label_unknown`。与《规则口径补充说明》“只有完整清晰检查范围内确认
  不存在才算缺失”配套——缺字段的前提是另一字段已读出、且该材料被确认检查过。
* R022 的 `size < 80` 直接 pass，不再看载体：规则给的是“小于 80 可以用附签”的例外，
  外包装当然也满足。
* R023 的“未同时承载两字段”判 not_applicable 而不是 pass：规则的前提不成立，结论仍是
  pass 但 applicability 标 not_applicable，配 `rule_not_applicable`。
* R024 多条“练习”行时取中心点最小的那条——只要有任意一条落在上半区即可满足；
  若不同行给出矛盾位置，属于证据质量问题，B 应在 `conflicts` 里报，A 不替它裁决。

## 4. 证据策略

* 每条结论都带上支撑它的证据 id。R021 会把型号和材料编号两侧的 refs 合并后交给
  `_decision`；证据排序沿用 `_evidence_sort_key`（material → page → text → bbox → id），
  与 B 的材料顺序无关。
* `_field_boxes` 只把**有 bbox** 的证据放进位置判断；字段读到了但没有坐标时，
  R023 判 `field_bbox_unknown`，不拿整图框或别的字段框顶替。
* R023 的相交判断先按材料过滤切线：切线声明了 `material_id` 时只与该材料的字段框比较。
* R024 只认正面材料里、文本含“练习/PRACTICE”的行；没有带坐标的练习行时判
  `practice_mark_unknown`，不用型号行或整图框代替。
* `judge()` 末尾的统一证据兜底仍然生效：结论为 applicable 且 refs 为空时取排序后的
  第一条证据，避免 `required_visual_evidence_missing`。R024 的 not_applicable 与
  `practice_scenario_unknown` 不带 refs，不受影响。

## 5. 版本隔离

R019–R024 只实现 3.0。`VERSION_SUPPORT` 登记 `("3.0",)`，任务给其他版本时
`judge()` 在 dispatch 之前返回 `execution_status=error` + `error_code=rule_version_unsupported`，
不套用 3.0 的判定，也不退化成 ambiguous。

## 6. 对 B 的字段要求

| 规则 | 需要 B 提供 | 现状 |
| --- | --- | --- |
| R019 | 包装材料的 `material_context.face_id`；型号事实带证据 | 已有 `face_id`（front/back/…） |
| R020 | `serial_number` 事实 + 证据落在哪个材料；商品本体材料标 `product_photos` | `serial_number` 尚未在 B 的字段表里，需要新增 |
| R021 | `same_label` 事实，或 `objects[].kind="label"` + 事实上的 `object_id` | 已有标签对象与 `label_on_carrier` 关系；`same_label` 事实在 v1.1 里可选 |
| R022 | `material_number` + `carrier` 事实（或 `label_on_carrier` 关系）；任务给 `package_longest_edge_mm` | 已有 |
| R023 | 两个字段的证据都要带**字段行** bbox；任务给 `opening_cut_lines` | bbox 已有；切线格式需在任务元数据里明确 |
| R024 | 练习标志所在行的文本 + bbox；`material_context.is_standard_front_view`；`scenario.is_practice_box` | 标志行需要 B 能输出“练习”这一行；后两者已有 |

两个具体的请求：

1. **R020**：请 B 把序列号抽成 `serial_number`（值 + 字段行 bbox + material_id），
   并确保商品本体照片的 role 是 `product_photos`。没有这个键时 A 只能判
   `serial_number_unknown`。
2. **R023/R024**：位置类规则依赖 bbox 的**字段行**粒度。若 B 把整张标签合成一条证据，
   R023 会用标签框代替字段框（偏保守，可能把“切线穿空白”判成穿过字段）；R024 则需要
   练习标志单独一行。

## 7. 测试

`tests/test_team_a_f04.py`，37 例：

| 组 | 例数 | 覆盖 |
| --- | --- | --- |
| R019 | 5 | 正面 pass、背面 reject、缺正面视图、型号不可读、材料无 face_id |
| R020 | 5 | 本体 pass、包装 reject、不可读、缺失、角色不明 |
| R021 | 9 | `same_label` 事实 pass/reject、对象层同标签/分标签、无信号、缺型号（结构确认/未确认）、缺编号 |
| R022 | 6 | 79 附签 pass、90 外包装 pass、90 附签 reject、尺寸缺失、载体未知、编号缺失 |
| R023 | 5 | 无切线 pass、穿字段 reject、穿空白 pass、未同时承载 not_applicable、无 bbox |
| R024 | 6 | 上半区、中线、下半区、非标准视图、非练习盒、场景缺失 |
| 版本隔离 | 1 | 9.9 → `rule_version_unsupported` |
| 公开 R021 | 2 | 四例结论序列 + DEV-34/35 与 gold 对齐 |

## 8. 已知边界

### 8.1 R021 的公开四例与视觉核验

DEV-32（同标签，gold pass）、DEV-33（分标签，gold reject）、DEV-35（边界未知，gold
ambiguous）三例的两个字段框形状相同、只差平移。A 侧的前两级信号（`same_label` 事实、
对象层）不给结论时，用 `team_a_graphics` 对照片做标签矩形核验（§2.2 第 3 级）：
同一矩形容纳两字段 → pass，各自独立矩形 → reject，无图/无矩形 → ambiguous。
真实链路上四例与 gold 一致（含 B 的 `same_label=true` 与 gold 冲突、由视觉核验改判
reject 的一例）。视觉路径依赖 `_material_root` 与包装照片；两者都缺时落回
`same_label_unknown`，这是证据缺口而不是判定口径问题。

### 8.2 R022 的尺寸只认申报值

规则原文“尺寸缺失判 ambiguous，不从照片估计”。任务没给 `package_longest_edge_mm` 时
一律 `package_size_unknown`，即使照片里能看到尺子或比例尺。

### 8.3 R023 的切线格式

`opening_cut_lines` / `opening_edges` 的端点必须是归一化二元组。任务若用别的字段名
（例如 `cut_line`）或像素坐标，A 读不到就会判 `no_cut_line` 并给 pass——这是偏宽松的
失败方向，需要任务元数据按字典给值。

### 8.4 材料角色缺省

R020 依赖 role 区分商品本体与包装。role 缺失或写成字典外的值时判
`serial_material_unknown`，不默认成“本体”。

### 8.5 语义词表

“正面/背面”的别名表只覆盖 `front/back/left/right/side/top/bottom` 与中文同义词；
任务用别的命名（如 `face-1`）时 `_face_of` 返回原值，R019 会判 `face_unknown` 或
`model_not_on_front`，需要任务侧对齐字段字典。
