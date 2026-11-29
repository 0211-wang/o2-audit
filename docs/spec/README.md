# O2 AI 商品审核官 · 三人团队工程规范 v1.1

本包是面向三人并行开发的执行方案。A 负责规则、规则导入、原文追溯和反馈判断。B 负责多模态提取、标注、证据回查和证据依据插件。C 负责官方命令、版本、插件运行器、结论质量插件和集成。将本包的 Markdown 一起放入仓库的 `docs/` 可保留导航链接。项目代码与官方材料在团队仓库和官方题包中另行准备。

## 文档导航

| 顺序 | 文档 | 谁先读 / 解决什么 |
| --- | --- | --- |
| 1 | [团队分工与 RACI](01_团队分工与RACI.md) | 全员：谁执行、谁拍板、交接什么 |
| 2 | [技术栈与跨平台环境](02_技术栈与跨平台环境.md) | 全员：M5 Mac、Windows 与目标 Linux 如何统一环境 |
| 3 | [架构与目录规范](03_架构与目录规范.md) | A/B/C：代码怎样分层、数据怎样流动、产物如何绑定 |
| 4 | [官方与内部接口契约及字段映射](04_接口契约与字段映射.md) | 全员：上下文、B→A、A→C、官方输出和标注；先读此文档再联调 |
| 5 | [Git、PR、版本与交接](05_Git版本与交接.md) | 全员：PR 门禁、manifest、哈希、冻结、候选、回滚 |
| 6 | [实施与验收计划](06_实施与验收计划.md) | 全员：七天原型及后续完整项目阶段 |
| 7 | [测试与官方协议一致性](07_测试与协议一致性.md) | 全员：可执行官方自测、边界矩阵、指标、16 项验收 |
| 8 | [交付封存清单](08_交付封存清单.md) | 全员：提交前核对与交接信息 |

## 开工顺序

1. **首日确认资料和可运行接口。** 全员使用同一版官方题包，核对赛题说明、规则总则和执行协议，在官方包根目录跑 `python 04_最小对接样例/smoke.py`（Windows 可用 `py -3`）。把 R014 的输入、BResult、AResult 和预期输出放到 `tests/fixtures/contracts/r014/`。C 在仓库 README 记录共享校验命令，B 用公开原图验证真实模型或 OCR 的接入。
2. **接口定下后，各自开发。** A 用 B 的 Mock 开发规则判定，B 从公开图片抽取批次号、材料 ID 和源页，C 用 A/B 的 Mock 跑 `build`、`infer`、错误隔离和官方校验。共享测试区分明确不适用、适用条件未知、已适用但证据不足和执行失败。[接口契约](04_接口契约与字段映射.md)
3. **首周验收 R014。** 跑完四个真实公开单元和一次模拟执行故障，核对结论、适用性、证据来源、实际产物版本和哈希，由一位队友在新环境复跑。下一里程碑做 B001 双版本、跨材料关联和标注，然后按规则族扩展并并行推进产品和插件。[实施计划](06_实施与验收计划.md)

## 五类官方命令契约

这是**参数规范**，大写项是占位说明，执行时必须替换成实际路径和插件 ID；以各自工程的 `app.py` 或可执行入口承接子命令。

```text
build --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
infer --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL
annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
iterate --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON
```

`build/infer/annotate/iterate` 不读取参考答案；`evaluate` 在独立进程中只接公开自评标签或组织方插件夹具。正式隐藏集真值交由组织方可信评分器；标注与审核是两份不同输出契约。输入材料路径相对相应输入 JSONL 所在目录。

## 特别纠正与优先级

- 原内部示例 `reject + not_applicable` 错误。明确不适用必须 `pass + not_applicable + rule_not_applicable`；适用条件未知为 `ambiguous + unknown`；已适用但证据不足可为 `ambiguous + applicable`；执行失败为 `error + label:null + error_code`。
- 队长内部 `unit_id`、`verdict`、`evidence_refs` 不是官方输出：C 必须映射官方字段，查证据来源、源页和可选区域，并补齐产物版本、trace、耗时及成本字段；不能把内部 JSON 原样输出。
- 普通审核 evidence 的 bbox 可省略但不能为 null；标注 bbox 必填。官方 Schema 与 `contracts.py` 均需通过；与实际输入、manifest、规则语义及证据内容的核对不能省略。
- 以最新经组织方确认的官方规则、协议、schema、校验器和答疑为最高依据；本文件是依据当前上传资料形成的建议。若官方内容相互冲突或有新版本，记录差异并向组织方澄清。队长文档的分工/先 Mock 思路保留，旧命令、内部示例和宽范围依赖约束按本套规范修正。

## 资料与本次核对范围

修订依据为协议 **1.3.1** 的本地解压副本。已按官方 `文件SHA256.json` 核对 168 个文件，并对照赛题说明、执行与评分协议、产品验收细则、规则原文和公开开发集。R014 对应《逐例讲解》示例 29–32，B001 的 90 mm 与 79 mm 版本对照对应示例 9–12。

本包交付工程文档。仓库初始化、共享测试实现、真实模型接入与跨平台验证列入[实施计划](06_实施与验收计划.md)。
