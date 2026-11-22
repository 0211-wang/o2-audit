# B001 共享契约草案

`cases.json` 使用与 R014 相同的 `{name, context, b_result, a_result, expected}` 结构。三例的字段和图像内容均为合成观测，材料路径仅作示意。运行契约检查时由 Mock 提供 `b_result`，不可将这些路径用作 OCR 输入。

| 用例 | 预期 `label / applicability` | 核对点 |
| --- | --- | --- |
| `split_fields_across_two_labels` | `reject / applicable` | 150 mm 的外包装同图有两张独立清晰标签。左侧仅有型号，右侧仅有材料编号，不能合并两个对象上的字段。 |
| `attached_tag_connection_observed` | `pass / applicable` | 3.1 的 79 mm 包装可使用附签。两个字段同属附签上的一张标签，连接同图可见，证明编号、覆盖型号和有效期符合。 |
| `attached_tag_connection_unknown` | `ambiguous / applicable` | 只改变连接是否可确认。遮挡处对应 `unknown`，其余字段和证明符合。 |

按团队 v1.1 的 `team-0.2` 对象与关系列表核对。对象 ID 只在当前单元内有效，证据引用是当前 `b_result.evidence` 中的字符串 ID。证明文件中的材料编号暂用 A 侧词表的 `certificate_no`，由 A 比较包装或附签的 `material_number`。示例 `reason_code` 与事实键由三方评审确认。

`expected` 只列要断言的官方输出字段。完整预测还需要当前输入的 ID 和规则版本，以及运行层生成的 `artifact_version`、`trace_id`、`latency_ms` 与 `cost_units`。内部证据无坐标时用 `bbox: null`，映射到官方证据时省略该字段。
