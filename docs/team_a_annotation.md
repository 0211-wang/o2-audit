# 标注 label 与 infer 同源（A 侧交付说明）

本文件说明「`annotate` 与 `infer` 用同一条审核链」在 A 侧怎么落地、怎么验证，以及和 B 侧的接口约束。

## 1. 结论

- 同源不是靠「两边各算一次再对齐」，而是**结构上只有一条链**：`src/annotation.py` 不实现任何判定，每个目标先调用同一个 `AuditPipeline.run_unit(input_path, context, artifact)`，把它的 `prediction["label"]` 直接写进标注行的 `label`。
- 因此同一 `audit_unit_id` 只审一次（`audits` 字典缓存），多个目标共享同一个 `audit_trace_id`；标注行里的 `label` 与 `infer` 对该单元的结论**按定义相等**。
- A 侧只提供判定（`team_a:judge`），标注值由 B 的 `annotate` 适配器给；A 不在标注里写第二套判定。

## 2. 配置

`config/team.json` 必须同时给出三个适配器，且 `annotator` 不参与判定：

```json
{
  "mode": "team",
  "extractor": "src.evidence.ocr_full:extract",
  "judge": "team_a:judge",
  "annotator": "src.evidence.annotate_extractor:annotate",
  "rules": {"B001": {"thresholds_mm": {"3.0": 100, "3.1": 80}}}
}
```

- 缺 `annotator`：每个目标报 `annotator_not_configured`，命令返回非零，不产出伪造标注。
- 适配器返回多余字段（例如自己带 `label`）：报 `annotation_provider_invalid`，防止绕过同源链。
- 适配器返回 `{"value", "status", "bbox"}`；`status` 取值 `value` / `invalid_value` / `unreadable`。

## 3. 命令

```bash
python -B app.py build   --rules RULES_JSONL --config config/team.json --out BUILD_DIR
python -B app.py infer   --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL
python -B app.py annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
```

`infer` 与 `annotate` 指向**同一个** `BUILD_DIR`，这是同源的外部可验证形式。

## 4. 检查器

`tools/check_annotation_team.py` 用真实 A/B 实现跑公开标注样例，并调用官方校验器：

```bash
python -B tools/check_annotation_team.py --json
python -B tools/check_annotation_team.py --official-dir <资料包> --sample <标注样例> --out runs/annotation-team
```

它依次执行 `build` → `infer` → `annotate` → `validate_annotations.py`（独立进程），然后检查四组：

| 组 | 检查 | 失败含义 |
| --- | --- | --- |
| 1 | 每条标注的 `label` == `infer` 对同一 `audit_unit_id` 的 `label` | 同源被破坏 |
| 2 | 每个单元 `audit_traces == 1` 且 `trace_ids == 1` | 同一单元被审了多次或没带追踪 |
| 3 | 官方校验器 `issues` 与 `missing` 为空 | 八个字段 / 材料 / 源页 / bbox 不合法 |
| 4 | 有参考时逐项比对 `label`、`status`、`value` 与 bbox IoU | 与公开真值口径不一致 |

输出 JSON 含 `label_mismatches`、`missing_annotations`、`audit_runs`、`validator`、`gold`、`failures`、`passed`；失败返回非零。

没有 OCR 运行时（`rapidocr_onnxruntime`）时脚本打印 `{"status":"skipped"}` 并返回 0：真实链路依赖 B 的 OCR 依赖，CI 只装 `requirements.txt`。安装方式：`python -m pip install -r requirements-ocr.txt`。

## 5. 公开标注样例口径

`03_公开开发集/标注样例` 三个目标（B001 3.0，review_date 2029-07-12）：

| 目标 | 期望 value | status | label | 说明 |
| --- | --- | --- | --- | --- |
| public-annotation-1 | `型号：EDU-753` | value | pass | 型号行完整可读 |
| public-annotation-2 | 空 | unreadable | ambiguous | 型号行被遮挡 |
| public-annotation-3 | `材料编号：QLAB-75382` | invalid_value | reject | 编号可读但只有 5 位 |

关键点：`label` 是**整条规则**的结论，不是这个字段本身的好坏。第 3 个目标的字段是「可读但非法」，标注状态是 `invalid_value`，而整条规则因为材料编号非法判 `reject`；第 2 个目标字段读不到，规则结论是 `ambiguous` 而不是 `reject`。

## 6. 回归测试

`tests/test_annotation.py::test_label_is_the_same_source_as_infer`：用合成适配器建产物，先 `infer` 再 `annotate`，断言两条标注的 `label` 都等于 `prediction["label"]`、`audit_unit_id` 相同、trace 里 `audit_trace_id` 只有一个值、只有一条 trace 带 `audit_trace`。这条测试不依赖 OCR，CI 能跑。

## 7. 已知边界

1. 同源只保证「label 来自同一次审核」，不保证 B 的 `value/status` 与 gold 一致；后者取决于 B 的 OCR 与 `annotate_extractor`。
2. 检查器第 4 组只在有 `references/annotation_gold.jsonl` 时执行；没有参考时报告 `gold.checked = 0`。
3. `--out` 不传时用临时目录，跑完即删；需要留档时传 `--out` 或 `--keep`。
4. 官方校验器有问题时返回非零但 stdout 仍有 JSON，检查器照常解析并把 `issues` 计入失败，不把校验器退出码当命令故障。
