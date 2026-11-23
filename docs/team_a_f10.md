# A 侧 F10：适用条件与规则边界（R055–R060）

本文件记录 `team_a.py` 中 R055–R060 的判定口径、证据取舍和对 B 的字段要求。
六条规则同属「适用条件与规则边界」族（`rule_family` 见 `01_规则包/进阶规则60条.jsonl`），
材料角色都是 `["product_photos", "package_photos", "tag_photos", "declared_metadata"]`，
实现版本只有 3.0。

这一族与前面几族的方向相反：前面几族判“材料满足不满足要求”，这一族先判“规则到底约束不约束”，
再判“规则留了多大的解释空间”。因此判定入口统一是申报元数据，证据只用于在适用之后取值。

## 1. 覆盖范围

| 规则 | 标题 | 一句话口径 | 公开真值 |
| --- | --- | --- | --- |
| R055 | 充电品类条件触发 | 仅「桌面灯 + 可充电」要求包装有“充电前阅读说明”，其余明确类别/供电方式不适用 | — |
| R056 | 多件装数量条件触发 | `declared_quantity > 1` 要求包装有“内含物”清单；等于 1 不适用；缺失/非正整数 ambiguous | — |
| R057 | 两种方案择一完整满足 | 材料编号在包装上，或在“连接关系明确”的固定附签上；不得拼接两个不完整方案 | — |
| R058 | 生产日期决定版本 | 生产日期早于 2026-01-01 要求 `OLD-` 前缀，当天及之后要求 `NEW-`，大小写精确 | — |
| R059 | 同级冲突条款处理 | 同一条款既要求蓝色练习盒正面无空心圆、又要求所有练习盒有 → 自相矛盾，只能 ambiguous | — |
| R060 | 未定义阈值处理 | “较小的练习盒”未定义，只有“型号在外包装”可确证；附签路径不猜阈值 | DEV-56 ~ DEV-59 |

公开集里这一族只有 R060 有标注单元（4 个，gold 依次 pass / ambiguous / reject / ambiguous）。
四个单元的 `visible_facts` 只有“型号：EDU-753”“批次：P53”这类文字行，**不含**“型号印在盒上还是贴在
附签上”的载体信号，因此 DEV-56/57 在 A 侧各自只能给 ambiguous；DEV-58/59 的结论不依赖载体，与 gold
一致。详见 §8.1。

## 2. 三个共用机制

### 2.1 适用性先于证据

| 规则 | 读的申报字段 | 结论 |
| --- | --- | --- |
| R055 | `category`、`power_mode` | 缺一个 → ambiguous `applicability_unknown`；不含“桌面灯”或不含“可充电” → pass + `not_applicable` |
| R056 | `declared_quantity` | 缺失/不可解析 → `declared_quantity_unknown`；≤ 0 或非整数 → `declared_quantity_invalid`；== 1 → pass + `not_applicable` |
| R059 | `is_practice_box` | 缺失 → `practice_scenario_unknown`；false → pass + `not_applicable` |

相关性口径来自《规则口径补充说明》第 24 条：适用性只表示规则是否约束当前商品，字段读不清仍是
applicable，只是结论可能 ambiguous。所以“不适用”统一用 `pass` + `applicability=not_applicable` +
`reason_code=rule_not_applicable`，而“不知道适不适用”用 `ambiguous`。

### 2.2 整行特征用 `_feature_on`，不用 `_field`

```python
_feature_on(context, view, evidence_index, roles, keys, words, *, negative_words=())
# -> (status, refs)，status ∈ observed / absent / unreadable
```

R055 的“充电前阅读说明”、R056 的“内含物清单”、R059 的“空心圆”只要判断“有没有”：
两份材料写了不同措辞是正常的，不该像型号那样判成 `conflict`。`_feature_on` 因此只回答三态：

1. 任一份材料上读到含关键词的字段行 / `text_block` → `observed`；
2. 没有可读命中，但有不可读行（含裸 `{MASK}`）→ `unreadable`；
3. 完整清晰的检查范围内都没有 → `absent`。

`negative_words` 用于“空心圆：无”这类**显式否定**：命中了关键词但值是否定词，记为 `absent` 而不是
`observed`。类型化事实（`charging_notice` / `contents_list` / `hollow_circle`）优先于行文本，且
`value` 为 `false` 时记 `absent`。

### 2.3 未定义项不猜值

R060 的“较小”在规则原文与任务附件里都没有定义。可确证的路径只有一条——“型号在外包装”
（`carrier=outer_package`）；附签路径是否合法取决于“较小”，因此一律 ambiguous
`smaller_threshold_undefined`，而不是拿 35 mm、80 mm 之类的数字去套。R058 同理：只按生产日期
选前缀，不按审核日期或版本号推断。

## 3. 逐条判定

### 3.1 R055 充电前阅读说明

| 证据状态 | 结论 | reason_code |
| --- | --- | --- |
| 适用 + 包装读到说明 | pass | `charging_notice_present` |
| 适用 + 不可读区域 | ambiguous | `charging_notice_unreadable` |
| 适用 + 完整清晰范围内没有 | reject | `charging_notice_missing` |
| 类别或供电方式明确不同 | pass + not_applicable | `rule_not_applicable` |
| 类别或供电方式缺失 | ambiguous | `applicability_unknown` |

### 3.2 R056 内含物清单

| 证据状态 | 结论 | reason_code |
| --- | --- | --- |
| 数量 > 1 + 读到内含物清单 | pass | `contents_list_present` |
| 数量 > 1 + 不可读 | ambiguous | `contents_list_unreadable` |
| 数量 > 1 + 完整清晰范围内没有 | reject | `contents_list_missing` |
| 数量 == 1 | pass + not_applicable | `rule_not_applicable` |
| 数量缺失 | ambiguous | `declared_quantity_unknown` |
| 数量 ≤ 0 或非整数 | ambiguous | `declared_quantity_invalid` |

### 3.3 R057 材料编号两种方案

| 证据状态 | 结论 | reason_code |
| --- | --- | --- |
| 包装上读到编号 | pass（方案一） | `number_on_package` |
| 编号只在附签 + 连接 observed | pass（方案二） | `number_on_attached_tag` |
| 编号只在附签 + 连接 unknown | ambiguous | `tag_connection_unknown` |
| 编号只在附签 + 连接 absent | reject | `tag_detached` |
| 编号完全缺失 | reject | `material_number_missing` |
| 编号不可读 | ambiguous | `material_number_unreadable` |
| 同一侧多份材料给出不同编号 | ambiguous | `material_number_conflict` |

包装方案优先：包装上已经有编号时直接 pass，不需要再看附签。“不得拼接”体现在：附签上有编号但连接
未知时不能借用包装侧的任何信息补齐，只能 ambiguous；连接明确断开时按 reject 处理。

### 3.4 R058 型号前缀与生产日期

| 证据状态 | 结论 | reason_code |
| --- | --- | --- |
| 生产日期 < 2026-01-01 且型号以 `OLD-` 开头 | pass | `model_prefix_valid` |
| 生产日期 ≥ 2026-01-01 且型号以 `NEW-` 开头 | pass | `model_prefix_valid` |
| 前缀不符合期望（含大小写不符、无前缀） | reject | `model_prefix_mismatch` |
| 生产日期缺失 | ambiguous | `production_date_unknown` |
| 生产日期不是合法公历日期 | ambiguous | `production_date_invalid` |
| 生产日期不可读 / 多份冲突 | ambiguous | `production_date_unreadable` / `production_date_conflict` |
| 型号缺失 / 不可读 / 冲突 | ambiguous | `model_unknown` / `model_unreadable` / `model_conflict` |

前缀比较是**大小写敏感**的原文比较（规则原文“前缀大小写精确比较”），所以 `new-EDU-753` 在
2026-01-01 之后也判 reject。这与总则里“型号比较忽略拉丁大小写”的一般规则不同，属于本条自身的
特别规定。

### 3.5 R059 蓝色练习盒的自相矛盾

| 证据状态 | 结论 | reason_code |
| --- | --- | --- |
| 非练习盒场景 | pass + not_applicable | `rule_not_applicable` |
| 练习盒 + 颜色为蓝色 | ambiguous | `conflicting_requirements` |
| 练习盒 + 非蓝色 + 正面有空心圆 | pass | `hollow_circle_present` |
| 练习盒 + 非蓝色 + 明确没有空心圆 | reject | `hollow_circle_missing` |
| 练习盒 + 非蓝色 + 不可读 | ambiguous | `hollow_circle_unreadable` |
| 颜色无法确认 | ambiguous | `color_unknown` |
| 场景标记缺失 | ambiguous | `practice_scenario_unknown` |

颜色来源依次是 `declared_color_name` / `color` / `declared_color` / `color_name` /
`declared_color_version`，都没有时退回 `color` 事实与“颜色：X”行文本。

### 3.6 R060 未定义的“较小”

| 证据状态 | 结论 | reason_code |
| --- | --- | --- |
| 型号在外包装上 | pass | `model_on_package` |
| 型号只在附签上 | ambiguous | `smaller_threshold_undefined` |
| 型号可读但载体未知 | ambiguous | `carrier_unknown` |
| 型号不可读 | ambiguous | `model_unreadable` |
| 包装与附签上都没有型号 | reject | `model_missing` |
| 没有提交包装/附签图 | ambiguous | `package_not_submitted` |

载体用 `_carrier_value(view)`：先读 `carrier` 事实（`outer_package` / `attached_tag`），没有事实时读
`label_on_carrier` 关系的 `to_object_id` 对象类型。两者都没有时**不默认**成包装，因为
“默认包装”会让一张只拍到附签的图误判成 pass。

## 4. 证据策略

| 规则 | 证据来源 | 说明 |
| --- | --- | --- |
| R055 / R056 | 包装行文本、`text_block`、类型化事实 | 只取 `package_photos` 材料 |
| R057 | 包装侧与附签侧分别取 `material_number`，连接读 `tag_attached_to_package` / `tag_link_visible` | 两侧不合并后再比较 |
| R058 | `metadata.production_date` 优先，其次 `production_date` 事实与“生产日期：X”行 | 生产日期不按审核日推断 |
| R059 | 正面材料行文本 / `hollow_circle` 事实 + 颜色申报 | 行文本可用 `空心圆：有/无` |
| R060 | `model` / `main_model` 字段 + `carrier` 事实或 `label_on_carrier` 关系 | 载体信号缺失时不猜 |

所有 `evidence_refs` 都取自实际命中的证据 id；没有命中时由 `judge()` 末尾的统一兜底补第一条证据
（同样遵守 `_has_dangling_refs` 的例外）。

## 5. 版本隔离

`VERSION_SUPPORT` 给 R055–R060 各登记 `("3.0",)`。任务给出其他版本时 `judge()` 在 dispatch 之前
直接返回 `execution_status=error` + `error_code=rule_version_unsupported`，不会套用 3.0 的口径，
也不会退化成 ambiguous。

## 6. 对 B 的字段要求

| 需要的事实 / 结构 | 用在哪 | 现状 |
| --- | --- | --- |
| `carrier`（`outer_package` / `attached_tag`）或 `label_on_carrier` 关系 | R060 判“外包装 vs 附签”；R057 辅助 | B 已发，缺失时 R060 只能 ambiguous |
| `tag_attached_to_package` 的 `status` | R057 方案二的连接关系 | B 已发（`c0818ae` 之后跟随连接判定） |
| `charging_notice` / `text_block` | R055 | 未发；目前靠包装行文本 |
| `contents_list` | R056 | 未发；目前靠“内含物清单：…”行 |
| `hollow_circle` | R059 | 未发；目前靠“空心圆：有/无”行 |
| `production_date` | R058 | 已发 |
| `model` / `main_model` | R058 / R060 | 已发 |
| `material_number` | R057 | 已发 |

### 6.1 给 B 的两条建议

1. **R060 请务必保留 `carrier`**：只发 `model` 不发载体时，A 对“型号印在盒上”与“型号贴在附签上”
   只能一律 ambiguous。载体结论已经能从 `label_on_carrier` 的端点类型推出来，双写成本很低。
2. **整行特征请发“有没有”的显式事实**（`charging_notice` / `contents_list` / `hollow_circle`），
   并在确实看到否定表述（“空心圆：无”）时发 `value=false`。A 现在只能用关键词命中行文本，
   遇到“本产品不含空心圆”这类否定句要靠 `negative_words` 兜，不如直接发布尔值稳。

## 7. 测试

`tests/test_team_a_f10.py`，42 例：

| 分组 | 例数 | 覆盖点 |
| --- | --- | --- |
| R055 | 6 | 说明存在/缺失/不可读、类别不适用、供电方式不适用、申报缺失 |
| R056 | 5 | 多件装有/无清单、单件不适用、数量缺失、数量非整数 |
| R057 | 7 | 包装方案、附签 + 连接 observed / absent / unknown、编号缺失、不可读、冲突 |
| R058 | 7 | 两个时间点两侧、跨侧不匹配、大小写、日期缺失、非法日期 |
| R059 | 7 | 非蓝 + 有/无空心圆、显式否定、蓝色自相矛盾、非练习盒、场景缺失、颜色缺失 |
| R060 | 7 | 外包装 pass、附签 ambiguous、载体未知、型号不可读、无型号 reject、无材料、对象层载体 |
| 版本隔离 | 1 | 9.9 版本返回 legal error |
| R060 公开回归 | 2 | DEV-56 ~ 59 的四例结论 + 其中 DEV-58/59 与 gold 一致 |

运行方式（需要官方资料包环境变量）：

```powershell
$env:O2_OFFICIAL_DIR='C:\Users\滕启航\Desktop\O2_AI商品审核官_资料包'
$env:PYTHONIOENCODING='utf-8'
py -3 -B -m unittest tests.test_team_a_f10
```

当前结果：`tests.test_team_a_f10` 42 OK；A 侧八组 395 OK；全量 `discover -s tests` 515 例，
仅 `test_batch` 两例本机沙箱环境失败（改动前即存在）。

## 8. 已知边界

### 8.1 R060 公开集缺少载体信号

DEV-56（包装有型号，gold pass）与 DEV-57（仅附签有型号，gold ambiguous）的 `visible_facts`
都只有一行 `型号：EDU-753`，差异只体现在 bbox 的横向位置（约 0.12–0.28 与 0.47–0.64）。
“同一张照片的左侧就是外包装、右侧就是附签”不是规则事实，也不对所有商品成立，因此 A 不用坐标
猜载体；两例都判 ambiguous `carrier_unknown`。

真实链路里 B 会从对象层给出 `carrier` / `label_on_carrier`，此时 A 的结论是 pass / ambiguous，
与 gold 一致（`R060Tests` 里的两条合成用例就是这个路径的回归）。如果评测只喂 `visible_facts`，
这两例最多只能对 2/4——这是证据缺口，不是判定逻辑缺口。

### 8.2 R055 的关键词表需要随文案扩充

“充电前阅读说明”允许写成“充电前请阅读”“充电说明”“充电注意事项”等变体（`_CHARGING_NOTICE_WORDS`）。
出现词表外的措辞时会落到 `charging_notice_missing`（reject）。这属于“完整清晰范围内没有”的
误伤风险；若 B 后续补 `charging_notice` 事实，应优先取事实而不是关键词。

### 8.3 R056 只认“内含物”类措辞

词表是“内含物 / 包装内含物 / 包装清单 / 随附物品 / 包装内容”。只写“清单：灯体 ×1”而没有
“内含物/包装”前缀时不命中，会判 `contents_list_missing`。

### 8.4 R058 不处理“生产日期在证明文件上”

本条只读任务申报的 `production_date` 与证据里的 `production_date` 事实。如果生产日期只印在
证明页而 B 没有抽成事实，会落到 `production_date_unknown`（ambiguous）。

### 8.5 R059 的颜色只做“是否含‘蓝’”

`_BLUE_WORDS = ("蓝", "blue")`，因此“宝蓝”“深蓝”“navy blue”都能命中；反过来，
英文色号（如 `#0000FF`）不会命中，会被当成非蓝色处理。

### 8.6 R060 的 pass 只在“外包装”路径上成立

若某条规则最终修订了“较小”的定义（例如给出尺寸阈值），R060 需要改成读该阈值再双向判断；
当前实现有意不预留阈值字段，避免把未定义的数值写死进产物。
