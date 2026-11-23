# F05 图形标志判定（R025–R030）

A 侧对「包装照片上的图形标志」这一族规则的实现说明。本族是唯一不读文字、直接读像素的规则，
因此除了判定口径，还要说明**为什么 A 可以看图**、**图怎么量**、**量出来的结论怎么变成可回查证据**。

## 1. 覆盖范围

| 规则 | 名称 | 版本 | 公开真值 |
| --- | --- | --- | --- |
| R025 | 空心圆标志 | 3.0 | 无 |
| R026 | 三角点标志结构 | 3.0 | **4 例**（DEV-36~39） |
| R027 | 成对图标次序 | 3.0 | 无 |
| R028 | 颜色编码与声明匹配 | 3.0 | 无 |
| R029 | 图标数量约束 | 3.0 | 无 |
| R030 | 标志最小相对高度 | 3.0 | 无 |

实现位置：`team_a.py` 的 `_judge_r025`…`_judge_r030` + 检测器 `team_a_graphics.py`。
`HANDLERS` / `VERSION_SUPPORT` 只登记 `3.0`；其它版本走 `rule_version_unsupported`，不套用最近版本的测量口径。

## 2. 为什么 A 能看图

三条链路各自确认过：

1. **评分入口是我们的 CLI**：`02_协议与评分/执行与评分协议.md` 规定评分方跑
   `infer --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL`，即 `src/pipeline.py` 是我们自己的代码，
   可以在调用判定器前注入运行期信息。
2. **pipeline 注入图片根目录**：`run_unit` 对 F05 六条规则（`GRAPHICS_RULES`）在 `judge_context` 里放
   `_material_root = input_path.parent`，判定器据此打开材料的 `relative_path`。其它规则**不注入**，保持
   抽取器/判定器契约里 context 的原有形状（B001 契约测试会逐字段比对 context）。
3. **官方 evidence 允许 A 自带 bbox**：`02_协议与评分/校验工具/contracts.py:121-133` 只要求每项
   `{material_id, page_index, fact}`，`bbox` 可选、只校验形状不校验语义。因此 A 自己测出来的标志可以带
   自己的 bbox 作为证据，`pipeline._judge_evidence_items` 负责校验后并入官方 evidence 列表。

不依赖 B 的 `marker`：B 目前不发图形事实，等它发只会让判定更省事，不影响本族可用性。

## 3. 检测器 `team_a_graphics.py`

纯 Pillow + 纯 Python（`requirements.txt` 只有 jsonschema / Pillow / requests，不引入 numpy）。

| 步骤 | 做法 |
| --- | --- |
| 缩放 | 宽度超过 `MAX_ANALYSIS_WIDTH = 720` 时按比例缩到 720，保证阈值与公开集同尺度 |
| 上墨判定 | `_is_ink`：亮度 < `DARK_THRESHOLD = 150`，**或**通道极差 > `COLOR_SPREAD = 60`（黄色圆点亮度约 200，只靠亮度会漏） |
| 连通域 | 8 邻接 + 并查集，最小面积 `MIN_COMPONENT_AREA = 24` |
| 有孔判定 | 从 bbox 边界洪泛背景，未被淹到的背景即内孔；内孔面积 ≥ `HOLE_MIN_AREA = 40` 才算有孔 |
| 形状分类 | 有孔：按孔填充率分 `triangle_ring`(0.35–0.62) / `circle_ring`(0.68–0.88) / `square_ring`(0.88–1.01)，其余 `ring`；无孔：fill ≥ 0.60 且近方形 → `solid`，fill 0.30–0.62 → `star`，其余 `glyph`（文字字形） |
| 框内判定 | `hole_contains` 按行取内孔最左/最右像素填充，因此框内的实心点算在“内部”而不是“孔外” |
| 颜色 | `mean_color` 取 bbox 内上墨像素的均值 RGB，`color_name` 粗分 blue / yellow / gray / other |

`marks_of(result, kind, min_box)` 取指定类型且 bbox 短边 ≥ `min_box` 的标志。

### 标签区选取（`_f05_region`）

公开集的合成图有两层框：整页外框 + 内层「标签区」。判定一律在**标签区**内进行：

- 候选是 `square_ring` 且短边 ≥ 40px；
- 跳过宽度 ≥ 画幅 95% 的框（整页外框）；
- 取面积最大的候选；
- 标志必须**整体落在标签区像素框内**（`_f05_marks` 用 `pixels` 比较，而不是只比中心点）：整页外框的中心
  也落在标签区里，只比中心点会把外框当成“方标”。

## 4. 六条判定矩阵

| 规则 | 观察 | 结论 / reason_code |
| --- | --- | --- |
| R025 空心圆 | 标签区内有 `circle_ring`，且孔内无其它标志 | pass `hollow_circle_complete` |
| | 圆孔内有任何标志（文字/线段/点） | reject `hollow_circle_contains_text` |
| | 只有 `solid` 圆点（无内孔） | reject `solid_circle` |
| | 只有无法定类的 `ring` | ambiguous `circle_shape_uncertain` |
| | 标签区里没有圆形标志 | pass + not_applicable `rule_not_applicable` |
| R026 三角点 | 标签区内最大 `triangle_ring`，孔内恰好 1 个 `solid` | pass `triangle_dot_complete` |
| | 孔内 ≥ 2 个 `solid` | reject `multiple_dots` |
| | 孔内 0 个，但标签区里有 `solid` | reject `dot_outside_triangle` |
| | 孔内 0 个，标签区里也没有 `solid` | reject `dot_missing` |
| | 有 `solid` 但没有三角框 | ambiguous `triangle_uncertain` |
| | 既无三角框也无点 | pass + not_applicable |
| R027 成对次序 | 圆标与方标都在标签区内，圆标中心 x < 方标中心 x | pass `circle_left_of_square` |
| | 两者都在，圆标中心 x ≥ 方标中心 x | reject `circle_not_left_of_square` |
| | 只出现其中一种 | reject `paired_marks_missing` |
| | 两种都没有 | pass + not_applicable |
| R028 颜色编码 | 未声明蓝版/黄版 | pass + not_applicable |
| | `image_color_mode = grayscale` | ambiguous `color_undetermined` |
| | 标签区内有彩色点，且含声明颜色 | pass `color_dot_matches` |
| | 有彩色点，但不是声明颜色 | reject `color_dot_mismatch` |
| | 标签区内没有任何彩色点 | reject `color_dot_missing` |
| R029 星形数量 | 标签区内恰好 3 个 `star`（面积 ≥ 120） | pass `three_stars` |
| | 1/2/4 个及以上 | reject `star_count_mismatch` |
| | 没有星形 | pass + not_applicable |
| R030 相对高度 | 标志高度 / 型号文字高度 ≥ 1.5（恰好 1.5 通过） | pass `mark_height_ok` |
| | 比例 < 1.5 | reject `mark_too_small` |
| | `is_standard_front_view = false` | ambiguous `non_standard_view` |
| | 没有带 bbox 的“型号”证据行 | ambiguous `text_height_unknown` |
| | 找不到可用作标志的图形 | ambiguous `marker_measurement_unavailable` |
| 全部 | 没有可分析的图片（缺 relative_path / 读图失败） | ambiguous `graphics_evidence_unavailable` |

判定顺序遵循总则：**先确证不满足**（形状/数量/次序/颜色），再看不可确认，最后才是 not_applicable。

## 5. 证据策略

- 每个结论带 `evidence_items`（`{material_id, page_index, fact, bbox}`），bbox 是**归一化**坐标，来自检测到的标志像素框；
- `fact` 写明测量事实与值，例如 `三角点标：闭合三角+框内 1 点 bbox=[0.314,0.472,0.533,0.744]`；
- `pipeline._judge_evidence_items` 校验 `material_id` 属于本单元、`page_index` 与材料一致、`fact` 非空，按内容去重后并入官方 evidence；
- 结论同时保留 `evidence_refs`（B 的行证据引用），所以一条结论既有“B 读到的文字”，也有“A 量到的几何”。

## 6. 版本隔离

六条规则都只登记 `3.0`。CI 的 `test_unsupported_version_fails_loudly` 断言 R025@3.1 返回
`execution_status=error` + `rule_version_unsupported`，避免隐藏集给出其它版本时静默套用同一套阈值。

## 7. 对 B 的字段要求（非阻塞）

本族不依赖 B 的图形事实，但以下信息能让判定更稳：

| 期望字段 | 用途 | 没有时的后果 |
| --- | --- | --- |
| `declared_mark_type`（圆标/方标/三角点标/星标） | R025/R026/R027 直接知道该找哪种标志 | 退化为“图里有什么判什么” |
| `declared_color_version` | R028 的声明颜色 | 缺失 → not_applicable |
| `image_color_mode` | R028 黑白图判定 | 缺失时按像素实际颜色判 |
| 型号文字行的 bbox（B 已有） | R030 的分母 | 缺失 → `text_height_unknown` |

## 8. 测试与验证

| 验证项 | 结果 |
| --- | --- |
| `tests/test_team_a_f05.py`（30 例：R025 5、R026 5、R027 4、R028 6、R029 3、R030 5、版本隔离 1、真实公开图 1） | **30 OK** |
| A 侧八组（`test_team_a`、`b001`、`f01_f02`、`f03_f07`、`f05`、`f06`、`f08`、`f09`） | **396 OK** |
| 全量 `unittest discover -s tests` | **516 例**，只剩 `test_batch` 两例本机沙箱环境失败（子进程 stdout 无法捕获，CI 上通过）+ 1 skipped |
| R026 真实公开图 4/4（`R026PublicImageTests`） | pass / reject / reject / reject，与 gold 一致 |
| 真实 pipeline 端到端（临时脚本，未提交）：真产物 + 假抽取器 + 官方契约校验 | 4/4 结论正确，`evidence` 带 A 自己量的 bbox，`prediction_errors` 为空 |
| `tools/check_b001_team.py` | `"passed": true`（6/6） |

## 9. 已知边界与风险

1. **合成图风格假设**：检测阈值（150 / 720 宽 / 各 fill 区间）是按公开集的合成渲染图校准的。真实照片、强阴影、
   低对比度底纹可能让 `_is_ink` 或形状分类失准。
2. **文字字形误判**：B 的行框内文字会被分成 `solid`/`star`/`glyph` 组件。R025（solid ≥ 18px）、R029（面积 ≥ 120）
   用尺寸/面积过滤，但如果隐藏集的字号明显变大，仍可能把文字当成标志。
3. **R029 的“未作废”**：目前按“标签区内星形数量”判，没有消费作废标记；若隐藏集在星形上打作废章，
   需要改用 `void_mark` 或斜纹判定排除。
4. **R030 的透视**：只处理 `is_standard_front_view` 明确为 false 的情况；标为 true 但实际有透视时不做校正，
   按像素高度直接比较。
5. **R028 的颜色**：只做 blue / yellow / gray / other 粗分；彩色印刷有网点或偏色时需要重新校准
   `color_name` 阈值。
6. **R027 的“同时出现”**：只在同一张图的标签区内要求成对；跨材料（两张图各一个图标）目前判
   `paired_marks_missing`，规则原文要求的是“指定包装正视图”，这一口径写在这里备查。
7. **依赖 Pillow**：`team_a_graphics` 导入失败时（缺 Pillow），六条规则统一返回
   `graphics_evidence_unavailable`，不会假装通过。
