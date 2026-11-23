# team_a F06 判定说明（R031–R036 警示与说明内容）

## 1. 覆盖范围

| 规则 | 标题 | 要求 | 公开真值 |
| --- | --- | --- | --- |
| R031 | 固定警示完整出现 | 包装完整出现“仅供练习使用”六个汉字，允许字符间换行，不允许缺字、同音替换或只写“练习用” | 无 |
| R032 | 限制性文案不得自相矛盾 | 同一包装不得同时出现“仅供室内使用”与“适合室外长期放置” | 无 |
| R033 | 步骤顺序明确 | 组装说明按顺序标明“1 连接底座”“2 固定主体”“3 检查连接” | 无 |
| R034 | 例外场景说明 | 可收纳拆卸的商品须同时给出“使用时不可拆卸”与“收纳时可拆卸”，不得互换 | 无 |
| R035 | 语言声明与关键句一致 | 中文须“保持干燥”，英文须“Keep dry”（大小写精确），双语两句都要 | DEV-40 ~ DEV-43 |
| R036 | 否定词完整保留 | 需要“请勿倒置”的包装不能只写“请倒置”或“倒置” | 无 |

## 2. 共用机制

### 2.1 文本的两个视图（`_f06_text`）

只收集 `package_photos` / `instruction_photos` 材料的 `evidence_text`（经
`_split_field_segments` 分段），产出两个视图：

- **compacted**：去掉全部空白后拼接——R031 的“允许字符间换行”即“仅供练习”与
  “使用”可以分在两行；
- **spaced**：空白压成一个空格后拼接——R035 的“Keep dry”必须保留词间空格，
  且英文按原文精确比较大小写。

含掩码（`{MASK}` / `…` / `***` 等）的片段不进两个视图，只置 `unreadable` 标志。

### 2.2 判定顺序

全部遵守总则：**确证违规（reject）优先于未知（ambiguous）**。

1. 已读出的文字足以确认违规 → reject；
2. 已读出的文字足以确认满足 → pass；
3. 结论依赖的文字在不可读区域里 → ambiguous。

典型例子：R031 已读到完整六字 → pass，即使同图其他行不可读；反之缺字且存在
不可读行 → ambiguous（缺的那一笔可能被遮挡）。

## 3. 逐条判定

### R031 固定警示完整出现

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| compacted 含“仅供练习使用” | pass | `practice_notice_complete` |
| 含“练习用”/“仅供练习”/“练习使”，或“仅供”与“使用”同时出现但非完整六字 | reject | `practice_notice_incomplete` |
| 完全没有相关字样 | reject | `practice_notice_missing` |
| 存在不可读行且未确认完整 | ambiguous | `practice_notice_unreadable` |

### R032 限制性文案不得自相矛盾

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 两句都明确可见 | reject | `usage_statement_conflict` |
| 只出现一句或都没有 | pass | `usage_statements_consistent` |
| 存在不可读行且未确认矛盾 | ambiguous | `usage_statement_unreadable` |

### R033 步骤顺序明确

按 `(\d+)\s*(连接底座|固定主体|检查连接)` 在 compacted 文本中找步骤标记。

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 三步齐全、编号为 1/2/3、顺序正确 | pass | `steps_in_order` |
| 缺某个步骤名 | reject | `step_missing` |
| 编号重复 | reject | `step_number_duplicated` |
| 编号不是 1/2/3 | reject | `step_number_invalid` |
| 步骤出现顺序与 1/2/3 对应顺序不符 | reject | `step_order_reversed` |
| 缺步骤且存在不可读行 | ambiguous | `steps_unreadable` |

### R034 例外场景说明

适用性由申报的 `declared_detachable`（兼容 `detachable_in_storage` /
`can_detach_in_storage`）决定。

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 申报字段缺失 | ambiguous | `detachable_declaration_unknown` |
| 明确不可拆卸 | pass + not_applicable | `rule_not_applicable` |
| 两句完整 | pass | `detachable_notice_complete` |
| 出现互换写法（使用时可拆卸 / 收纳时不可拆卸） | reject | `detachable_notice_swapped` |
| 缺任一条件 | reject | `detachable_notice_missing` |
| 存在不可读行且未确认完整 | ambiguous | `detachable_notice_unreadable` |

### R035 语言声明与关键句一致

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| language_mode 缺失或非 中文/英文/双语 | ambiguous | `language_mode_unknown` |
| 所需关键句（组）都按原文出现 | pass | `statement_present` |
| 关键句缺失（英文大小写不一致也按缺失） | reject | `statement_missing` |
| 关键句区域不可读 | ambiguous | `statement_unreadable` |

英文比较在 spaced 视图上做大小写敏感的 `"Keep dry" in spaced`：`keep dry` 与
`Keep Dry` 都不符合；中文“保持干燥”不能代替英文（DEV-43）。

### R036 否定词完整保留

| 状态 | 结论 | reason_code |
| --- | --- | --- |
| 出现“请勿倒置” | pass | `negation_preserved` |
| 出现“请倒置”或“倒置”但无“勿” | reject | `negation_missing` |
| 没有任何“倒置”提示 | pass + not_applicable | `rule_not_applicable` |
| 存在不可读行且没有任何可读的倒置提示 | ambiguous | `negation_unreadable` |

## 4. 证据策略

- 全部证据来自 B 的 `evidence` 行文本（`evidence_text`），不用 `facts`——B 暂未给
  这些句子发类型化键，等 B 提供 `text_block` / 句级事实后再切换到 typed 路径。
- evidence_refs 传参与判定的所有可读证据行（`_f06_text` 收集到的 refs）；不可读行
  的 ref 也一并带上（见 `_f06_text` 的实现）。
- 版本隔离：六条只支持 3.0，其他版本返回 `rule_version_unsupported`。

## 5. 对 B 的字段要求

| 内容 | 现有输出 | 建议 |
| --- | --- | --- |
| 警示句/说明句 | 无类型化键，仅行文本 | 提供 `text_block`（段落级）或按句发 `warning_text` 事实 |
| 遮挡行 | `{MASK}` 行文本 | 保持现状即可，A 已把掩码行当作 unreadable 处理 |

## 6. 测试

`tests/test_team_a_f06.py` 共 42 例：

| 组 | 例数 | 覆盖 |
| --- | --- | --- |
| R031 | 7 | 完整、跨行完整、只写练习用、缺字、同音替换、完全缺失、不可读 |
| R032 | 5 | 两句矛盾、只一句 ×2、都没有、不可读 |
| R033 | 7 | 顺序正确、缺步骤、编号重复、次序颠倒、编号非法、全缺、不可读 |
| R034 | 7 | 不适用、两句完整、互换、缺一句、全缺、申报缺、不可读 |
| R035 | 9 | 中文有/无、英文精确/小写/中文代替、双语齐全/缺一句、mode 缺失、不可读 |
| R036 | 5 | 完整否定、请倒置、倒置、无提示 not_applicable、不可读 |
| 版本隔离 | 1 | 3.1 → error |
| R035 公开 | 2 | DEV-40 ~ DEV-43 逐例等于 gold（`["pass","pass","reject","reject"]`） |

## 7. 已知边界

1. **警示句没有类型化键**：整族依赖行文本恢复。OCR 把“仅供练习使用”识别成
   别的同音字时会按“同音替换”判 reject（规则原文如此），但 OCR 漏字且没有掩码
   标记时会判成缺失 reject——这是证据层限制，不是判定缺口。
2. **R033 只认三句固定步骤文案**：组装说明如果用了同义措辞（如“安装底座”），
   会按步骤缺失 reject。规则原文逐字引用三句，A 不自扩同义词。
3. **R034 适用性靠 `declared_detachable`**：元数据字典里最接近“可在收纳状态
   拆卸”的字段；若组织方用了别的键名，A 会落到 ambiguous。
4. **R035 英文精确比较**：只认 `Keep dry` 一个写法，任何大小写/词形差异都 reject，
   与规则“按原文精确比较”一致。
5. **R036 无任何“倒置”提示判 not_applicable**：规则原文没有给出“需要请勿倒置”
   的适用条件字段，A 以“包装是否出现倒置提示”作为触发条件；完全没有提示时不施加
   约束。若隐藏集对此有专门 metadata 键，需要补对应适用性判断。
6. **同图多材料**：警示句出现在 `instruction_photos` 与 `package_photos` 都会被
   收集，两处内容合并判（R031 完整句只需任一处出现）。
