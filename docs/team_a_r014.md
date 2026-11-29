# A 侧判定适配器：R014（团队契约 team-0.2）

本文件说明 `team_a.py` 的判定口径、错误码，以及接入 C 侧流水线时对 B 的硬性要求。
规则原文见 `01_规则包/进阶规则60条.md` 的 R014 条。

## 1. 接入方式

```python
from team_a import judge
a_result = judge(context, b_result, artifact)
```

- `context`：官方审核单元（`audit_unit_id` / `rule_id` / `rule_version` / `materials` …）
- `b_result`：B 的 `team-0.2` 结果，含 `facts` 与 `evidence`
- `artifact`：`build` 产出的策略对象，含已校验的 `rule`（原文与版本）和 `config`

返回值是 `team-0.2` 的 AResult，由 C 的 `AuditPipeline` 映射成协议 1.3.1 的输出。

## 2. 判定顺序

所有规则共用同一台判定机，R014 只是其中一份配置：

1. **版本/规则一致性**：产物里的 `rule_id`、`version` 必须与任务一致，否则 `error`；
2. **上游故障**：`b_result.execution_status != completed` → `error`，绝不用 `ambiguous` 掩盖；
3. **取事实**：按 `key`（或 `name`）取 `batch_number`；
4. **四列判定**：适用 → 通过 → 驳回 → 未知；
5. **引用证据**：只保留 `evidence_refs` 中真实存在于本单元 `evidence` 的 ID。

## 3. R014 四列

| 适用条件 | 通过条件 | 驳回条件 | 未知条件 |
|---|---|---|---|
| 无附加前置条件（格式类规则，一律 applicable） | 值经 NFKC + 去首尾空白后匹配 `^\d{8}-\d{3}$`，且 8 位日期是真实公历日期 | 结构不符（位数、连字符、流水号非 3 位）或日期非法（如 2 月 30 日、非闰年 2 月 29 日） | 字段不可读；包装材料未提交；事实缺失或状态未知 |

补充口径：

- **NFKC**：`２０２４０２２９－００７` 归一化后等价于 `20240229-007`（总则 §3）。
- **不猜日期**：`20310229` 是 2031 年 2 月 29 日，2031 不是闰年，判 `reject`，不是 `ambiguous`。
- **不补零**：流水号 `07` 不等于 `007`，判 `reject`。
- **不可读 ≠ 缺失**：`unreadable` 判 `ambiguous`；只有在"完整清晰的检查范围内确认没有该字段"时才用 `absent → reject`。
- **未提交包装**：判 `ambiguous`，不用 `reject`（R014 原文没有把"未提交包装"写成不符合条件）。

### 多张照片时的判定（顺序无关）

同一任务可能带多张包装图，B 会给出多个同名 `batch_number` 事实。判定必须只看**事实集合**，不看材料顺序：

| 事实集合 | 结论 | 理由 |
|---|---|---|
| 可读值只有一个（其余为同值、不可读或该面没有该字段） | 按该值判 pass / reject | 一张可读视图足以核验，其他视图不推翻它 |
| 可读值有两个及以上且不同 | `ambiguous` / `batch_number_conflict` | R014 没规定冲突取舍，不得任选一份 |
| 全部不可读 | `ambiguous` / `batch_number_unreadable` | 证据不足 |
| 全部为"该面没有该字段" | `reject` / `batch_number_missing` | 完整检查范围内确认缺失 |
| 有"未提交"或状态未知，且没有可读值 | `ambiguous` | 证据不足，不等于不符合 |

两条工程约束：

1. **不覆盖**：原先按事实名建字典，后到的同名事实会覆盖先到的，交换照片顺序即可让结论翻转；现在按名字分组保留全部事实。
2. **输出稳定**：`evidence_refs` 去重后按证据自身的 **材料 ID → 源页 → 原文** 排序（不能按 evidence_id 排，B 是按材料顺序编号的，按 ID 排等于把照片顺序漏进结果），冲突原因里的值也排序，所以同一批材料的任意排列产生**逐字节相同**的 AResult。

## 4. reason_code 词表

| reason_code | 结论 | 含义 |
|---|---|---|
| `batch_number_valid` | pass | 结构合法且日期真实 |
| `batch_number_invalid_format` | reject | 位数、连字符或流水号结构不符 |
| `batch_number_invalid_date` | reject | 8 位数字不是真实公历日期 |
| `batch_number_missing` | reject | 完整检查范围内无该字段 |
| `batch_number_conflict` | ambiguous | 多份材料给出不同批次号 |
| `batch_number_unreadable` | ambiguous | 字段区域不可读 |
| `batch_number_not_submitted` | ambiguous | 包装材料未提交 |
| `batch_number_unknown` | ambiguous | 事实缺失或状态未知 |
| `rule_not_implemented` | error | 该规则尚未实现（R014 之外） |
| `rule_version_mismatch` / `rule_artifact_mismatch` | error | 产物与任务不一致 |
| `b_execution_error` | error | B 阶段失败 |

`rule_not_implemented` 是刻意设计的：未实现的规则必须显式失败，不能退化成 `ambiguous` 冒充正常判定。

## 5. 对 B 的硬性要求

协议规定「需要看图才能判断的 completed 结果至少一条有效材料引用」，R014 不在豁免清单里。因此：

1. **每次 completed 都要至少一条 evidence**，且 `fact.evidence_refs` 指向它；
2. `unreadable` 和 `absent` 也必须给证据（遮挡区域或字段所在整图），否则官方校验器会判 `required_visual_evidence_missing`，整条预测变成 `error`；
3. 事实名统一用 `batch_number`（`key` 与 `name` 两种写法本模块都接受）；
4. 证据字段名请统一为 `evidence_text`：C 的流水线按这个键取值，B 当前 `ocr_extractor.py` 用的是 `text`。

已对齐（2026-11-29 复核）：流水线适配器入口为 `src/evidence/ocr_full.py` 的 `extract(context, read_material, *, ocr=None)`（`config/team.json` 的 `extractor`，team-0.2），复用 `ocr_extractor.extract(..., extended=True)` 并补 `objects[]`/`relations[]`；抽取结果自带 `unit_id` 与 `missing_materials/conflicts/warnings`（`ocr_extractor.py` 的 `_result`），与 `src/pipeline.py` 的 EXTRACT 契约一致。原计划的 `team_b.py` 层不再需要。

## 6. 已验证

```bash
python -B -m unittest tests.test_team_a -v
```

- 32 个 A 侧用例全过（其中 3 个需要 `O2_OFFICIAL_DIR`，设置后一并运行）；
- `MultiMaterialOrderTests` 对两图、三图做全排列，断言 AResult 逐字节相同；
- `PhotoOrderPipelineTests` 走 C 的真实流水线（B 的真实抽取器 + 官方校验器），只交换两张图的顺序，断言 `label` / `reason_code` / `reason` / `evidence` 完全一致；
- 其中的 `PublishedValidatorTests` 用官方 `02_协议与评分/校验工具` 的 `contracts.py` + `output.schema.json` 校验由 AResult 组装出的预测，确认能过正式契约。

## 7. 后续 60 条的推进顺序

按"不依赖 OCR 质量、最容易判对"排序，先拿确定性分数：

1. **F03 格式**（R013–R018）：正则、日期、单位；
2. **F07 数值**（R037–R042）：区间、换算、百分比、1% 容差；
3. **F08 文件时效**（R043–R048）：闭区间、作废、撤回日；
4. **F09 跨源一致**（R049–R054）：三方编号、组件映射；
5. **F02 型号**（R007–R012）：归一化、主/兼容型号、O/0；
6. **F04/F05 位置与图形**（R019–R030）：依赖 bbox，先等 B 的几何证据稳定；
7. **F01 证据完整性**（R001–R006）：依赖材料与视图元数据；
8. **F10 边界**（R055–R060）：适用性短路 + R059/R060 语义缺口，单独写澄清产物。

## 8. 与 B 的接口决定（2026-11-16）

### 8.1 objects / relations：不新增顶层结构

冻结的 `team-0.2` 只有 `facts` / `evidence` / `missing_materials` / `conflicts` / `warnings` 五个数组，C 的 `_adapter_result` 也只校验这五个。再往 `b_result` 里加 `objects` / `relations`，属于**没有校验器保护**的扩展，A 无法保证一定消费到。

约定：

- **对象** → 用 `evidence` 表达。一条 evidence 就是一个可定位对象（材料 + 源页 + bbox + 原文）。
- **关系** → 用 `fact` 表达。布尔命题用 `"true"` / `"false"`，`evidence_refs` 同时指向关系两端的 evidence，语义由 A 按规则解释。
- **命名**：snake_case、单数、不带规则号；同一含义只用一个名字。

已登记的 fact 词汇（新增名字先在此登记，再由 A 加 handler）：

| 类别 | key | 取值 | 语义 |
|---|---|---|---|
| 字段 | `batch_number` | `YYYYMMDD-NNN` 原文 | 包装上印的批次号 |
| 字段 | `model` | 字符串 | 包装上标为"型号"的字段原文值（R007/R010 用） |
| 字段 | `model_compatible` | 字符串 | "兼容型号"栏的原文值，一项一条 |
| 字段 | `old_model` | 字符串 | 包装上标注的旧型号/原型号（R011） |
| 字段 | `material_number` | 字符串 | 标为"材料编号"的字段值 |
| 字段 | `certificate_no` | 字符串 | 证明文件上的"材料编号" |
| 字段 | `valid_from` / `valid_to` | `YYYY-MM-DD` 原文 | 证明文件有效期起止 |
| 字段 | `covered_models` | 字符串 | 证明文件"覆盖型号"，一项一条 |
| 字段 | `document_version` | 字符串 | 证明文件"版本"（R047） |
| 字段 | `contact_party` | 字符串 | 证明文件上的联系方名称（R054） |
| 字段 | `production_date` | `YYYY-MM-DD` 原文 | 生产日（R042/R058） |
| 字段 | `enable_date` / `deadline_date` | `YYYY-MM-DD` 原文 | 标签上的启用日/截止日（R017） |
| 文本 | `text_block` | 字符串 | 识别到的一行原文，一行一条，带 bbox 证据 |
| 视觉 | `marker` | `circle_open` / `circle_filled` / `triangle_outline` / `triangle_dot` / `square` / `star` | 识别到的图形标记，一个一条，带 bbox 证据 |
| 关系 | `same_label` | `"true"` / `"false"` | 型号与材料编号落在**同一张**有可辨认边界的标签内 |
| 关系 | `carrier` | `"outer_package"` / `"attached_tag"` | 承载被核验字段的载体 |
| 关系 | `tag_link_visible` | `"true"` / `"false"` | 同一张图里同时可见附签、连接件与被连接的包装或商品 |
| 关系 | `field_occluded` | `"true"` / `"false"` | 目标字段被可见遮挡物覆盖（R005） |
| 关系 | `supplement_same_field` | `"true"` / `"false"` | 补图与主图是同一目标字段（R005） |
| 状态 | `void_mark` | `"true"` / `"false"` | 该标签/文件有清晰可辨的作废标记 |

**不进这张表的**：`number_match`、`model_match`、`expiry_ok` 这类"比较结论"。它们是 A 按规则算出来的，B 只交原文与事实，A 负责比。B 如果输出了它们，A 会忽略。

**不要为每条规则造 key**：60 条规则如果一条一个 key，最后会有上百个名字，而且等于要求 B 先理解规则。只用下面四类原语，新规则来了用同样的原语表达：

| 原语 | 形态 | 例子 |
|---|---|---|
| 字段 | 一条 fact，value 是原文 | `batch_number`、`certificate_no`、`material_number` |
| 文本 | 每行一条 `text_block` | 警示语、说明步骤、双语字段 |
| 视觉 | 每个图形一条 `marker`，附 bbox 证据 | 空心圆、三角点、星标 |
| 关系 | 一条布尔 fact，`evidence_refs` 指向两端 | `same_label`、`tag_link_visible`、`field_occluded` |

### 8.5 命名与取值约定

1. **命名只要求三件事**：唯一、可判真假、不含糊。命题式（`same_label`）和名词式（`void_mark`）都接受，但同一个概念只能有一个名字。
   - 拒绝 `label_on_package`：它把"载体"和"贴在哪"混在一起，true 指什么不明确；载体改用枚举 `carrier`。
   - 拒绝 `tag_attached`：附签"贴着"不等于"连接关系可见"，后者才是 R004/B001 要的，所以用 `tag_link_visible`。
2. **value 统一为字符串**：布尔 `"true"` / `"false"`，枚举用表里的小写字面量，数值用十进制字符串（保留前导零也照原样）。
3. **不造 `"unknown"` 这个值**：判不了就用 `status` 表达 —— 读不清 `unreadable`、材料没交 `not_submitted`、拿不到 `unknown`，此时 `value` 一律 `null`。
4. **一条 fact 只表达一个判断**；多条 `evidence_refs` 表示"这个判断由这几处对象共同支持"，不能把两个判断塞进一条。
5. **允许同名多条 fact**：`text_block` 每行一条、`marker` 每个一条、`same_label` 每组标签一条。C 的 `_adapter_result` 只要求 `facts` 是数组，不会因此报错；A 按集合处理，不依赖顺序。


### 8.2 作废标记：R014 不用，但请照常输出

- 名字沿用 `void_mark`（我先前在 8.1 里改成 `void_marked`，但你已经写了 `void_mark` —— 改名收益小于沟通成本，且这个词没有歧义，**以 `void_mark` 为准**，`void_marked` 作废）。
- 取值只有 `"true"` / `"false"`；标记模糊到看不清时用 `status="unreadable"` + `value=null`，**不要**写 `"unknown"`。
- R014 原文没有作废条款，所以 A 在 R014 里**不消费** `void_mark`：即使标签标了作废，仍按可见字段判，多值仍按冲突处理。
- 但请 B **不要在抽取层过滤**掉作废标签/作废文件：B001 第 5 项和 R046 需要它，过滤掉 A 就没法判。
- 作为独立 fact 输出，不改变 `batch_number` 的值。

### 8.3 版本隔离：extractor 不做版本判断

- 对，B 不需要判断。版本由 `build` 按 `rule_id@version` 冻结产物、`infer` 按 context 选择，A 在 `judge` 里再校验一次（不一致直接 `error`）。
- B 只输出客观事实，不读 `rule_version`，也不在抽取层套阈值（100 mm / 80 mm 是 A 的参数）。
- 若某版本要求的字段集合不同，B 按**超集**抽即可，A 按版本取用。

### 8.4 evidence_refs：能查到，但有三个前提

1. 必须指向**本单元** `evidence` 里真实存在的 `evidence_id`（跨单元借用会被 pipeline 拒绝）；
2. 对应 evidence 的 `material_id` + `page` 必须出现在输入的 `materials` 里；
3. `evidence_text` 不要为空：它参与排序，为空不会崩，但同页同框的多条证据会退化成按 id 排，可能重新引入顺序依赖。
- A 会去重、丢弃悬空引用，并按 `material_id → page → text → bbox` 排序输出。

### 8.6 `date` 这个 key 不能用（阶段 4 的唯一阻塞项）

`date` 没有说明是**哪一个**日期，A 无法判断该拿它比什么。按用途拆开：

| 你原本想表达的 | 应该用的 key |
|---|---|
| 批次号里的日期（R014） | 不用单独给，A 从 `batch_number` 解析 |
| 证明文件有效期起止 | `valid_from` / `valid_to` |
| 生产日（R042 / R058） | `production_date` |
| 标签上的启用日/截止日（R017） | `enable_date` / `deadline_date` |

如果 `date` 指的是别的东西（比如签发日 `issue_date`），说一句是哪个，我再登记。**在拆开之前，A 不会消费 `date`。**

### 8.7 阶段 4 的四个 key 登记结果

| B 提交的名字 | 结论 |
|---|---|
| `model` | ✅ 接受，定义为"包装上标为『型号』的字段原文值"；兼容型号另发 `model_compatible`，旧型号发 `old_model` |
| `material_number` | ✅ 接受，与 8.1 一致 |
| `void_mark` | ✅ 接受（我撤回改名） |
| `date` | ❌ 不能用，见 8.6，需拆成 `valid_from`/`valid_to`、`production_date` 等 |


### 8.8 三条关系事实的观测标准

B 只回答"看不看得见、在不在同一块"，**不判断"够不够"**。够不够是 A 的事。

**`same_label`**（B001 第 2 项、R021）

| 取值 | 判定 |
|---|---|
| `"true"` | 型号字段与材料编号字段的边框落在**同一个可辨认的标签边界**内（同一张纸、同一张贴纸、同一个印刷框） |
| `"false"` | 两个字段各自有独立可辨认边界，即使拍在同一张照片里 |
| `status=unreadable` | 标签边界被裁切、遮挡或与背景粘连，无法判断归属 |
| 证据 | 至少一条覆盖标签整体边界的 evidence，加上两个字段各自的 evidence |

**`carrier`**（B001 第 2 项、R022）

| 取值 | 判定 |
|---|---|
| `"outer_package"` | 标签直接印在或贴在外包装表面 |
| `"attached_tag"` | 标签是独立的附签/吊牌，通过连接件固定在包装或商品上 |
| 其他载体（说明书、铭牌等） | 目前不在取值里，用 `status="unknown"` + `value=null`，**不要硬塞进两个枚举** |
| 证据 | 一张能同时看到标签与其所依附表面的图 |

**`tag_link_visible`**（B001 第 2 项、R004）

| 取值 | 判定 |
|---|---|
| `"true"` | 同一张图里同时看得到 附签本体 + 连接件 + 被连接的包装或商品，且连接路径首尾都可追踪 |
| `"false"` | 只有附签本体（脱离载体），或连接件可见但另一端出画 |
| `status=unreadable` | 连接处被遮挡或模糊 |
| 证据 | 那张图本身 |

### 8.9 日期前缀：只匹配原文用词

| key | 原文用词（**最长优先**匹配） | 出处 |
|---|---|---|
| `valid_from` | 有效起始日 | B001 第 3 项、R044 |
| `valid_to` | 有效截止日 | 同上 |
| `enable_date` | 启用日 | R017 |
| `deadline_date` | 截止日 | R017 |
| `production_date` | 生产日 / 生产日期 | R042、R058 |

两个坑：

1. `截止日` 是 `有效截止日` 的**子串**，正则必须最长优先，否则证书日期会被 R017 的键吃掉。
2. 不要自扩同义词。规则口径补充说明写明"单条指定精确文字时遵守其约定，不自行扩展同义词"，`生效日期`、`到期日` 这类词没在原文出现，不要加。

**归一化**：只统一分隔符（`2024年2月29日`、`2024/02/29` → `2024-02-29`），**不补全**缺失的年/月/日，不猜。格式不合法就原样发，A 判非法。

### 8.10 B001 第 2 项判定矩阵（A 侧，供 B 对照取证）

先决：B001 适用（`market=Q` 且 `category=桌面灯` 且 `power_mode=可充电`），否则 `not_applicable`。

阈值：**3.0 → 100 mm；3.1 → 80 mm**。尺寸取 `metadata.package_longest_edge_mm`，不从图片估。

| `same_label` | `carrier` | `tag_link_visible` | 与阈值 | 本条结论 |
|---|---|---|---|---|
| `false` | 任意 | 任意 | 任意 | `reject`（两字段不在同一标签） |
| `unreadable` | 任意 | 任意 | 任意 | `ambiguous` |
| `true` | `outer_package` | 任意 | 任意 | `pass`（外包装直接满足，不需要连接证据） |
| `true` | `attached_tag` | `true` | 小于阈值 | `pass` |
| `true` | `attached_tag` | `true` | 大于等于阈值 | `reject`（该尺寸不允许附签） |
| `true` | `attached_tag` | `false` | 小于阈值 | `reject`（连接关系未取证） |
| `true` | `attached_tag` | `false` | 大于等于阈值 | `reject` |
| `true` | `attached_tag` | `unreadable` | 小于阈值 | `ambiguous` |
| `true` | `unknown` | 任意 | 任意 | `ambiguous` |
| `true` | 任意 | 任意 | 尺寸未知 | `ambiguous`（证据不足，`applicability` 仍是 `applicable`） |

优先级：先 `same_label`，再载体，再连接，最后尺寸；尺寸未知不推翻已能确定的 `reject`（与总则的"已证实不满足优先"一致）。

### 8.11 分工：谁负责什么

| 环节 | 负责 | 说明 |
|---|---|---|
| 发事实 | B | 按 8.1 的 key、8.8 的观测标准、8.9 的前缀，输出 `status` + `value` + `evidence`（含 bbox/confidence） |
| 登记 | A | 把新 key 加进 8.1 表，并在 `team_a.py` 加 handler |
| 判定 | A | 阈值、优先级、版本差异、`ambiguous` / `not_applicable` 的区分 |
| 不需要 B 做 | — | 判断"够不够"、比较结论（`number_match` 等）、按版本改阈值 |

所以 B 不用等 handler 写完才发事实：key 和语义定了就可以先抽。目前只有 R014 有 handler，B001 的 handler 会在我写 B001 时加。
