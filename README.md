# O2 商品审核官 · C 侧 R014 联调起点

C 侧实现 `build`、`infer`、官方输出校验、产物版本绑定和逐单元 trace。B 的 RapidOCR 已接入 C 的材料读取和证据映射。四张公开原图的 OCR 提取可单独验证。完整 `team` 审核还需要 A 的规则判定入口。

## 1. 安装与共享测试

在本目录启动 Python 3.10+ 环境，推荐团队约定的 Python 3.11。把官方题包解压到任意本地目录。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
export O2_OFFICIAL_DIR="/绝对路径/O2_AI商品审核官_资料包"
python -B -m unittest discover -s tests -v
```

Windows PowerShell 中可以执行 `py -3.11 -m venv .venv`，后续命令用 `.\.venv\Scripts\python.exe` 代替 `python`，并执行 `$env:O2_OFFICIAL_DIR = 'C:\路径\O2_AI商品审核官_资料包'`。设置该变量后运行共享测试。CLI 也接受写在子命令前的 `--official-dir`。

GitHub Actions 的 **R014 offline tests** 工作流会在发往 `main` 的 PR 和 `main` 更新时运行离线测试。用合成图片和模拟 OCR，检查 C 的材料读取、B 的结果契约与 C 的证据映射，并验证读图失败、图片损坏和 OCR 异常。以下命令可在本地重复这组测试。

```bash
python -B -m unittest discover -s tests -p test_offline.py -v
python -B -m unittest discover -s tests -p test_r014_contract.py -v
```

官方 Schema 与校验器测试仍使用本节的 `O2_OFFICIAL_DIR`。四张公开原图的联调按第 3 节运行。

## 2. Mock 演示

```bash
python -B prepare_r014.py --official-dir "$O2_OFFICIAL_DIR" --mode mock --out runs/mock-01
python -B app.py build --rules runs/mock-01/rules.jsonl --config runs/mock-01/config.json --out runs/mock-01/artifacts
python -B app.py infer --input runs/mock-01/audit_inputs.jsonl --artifacts runs/mock-01/artifacts --out runs/mock-01/predictions.jsonl
python -B "$O2_OFFICIAL_DIR/02_协议与评分/校验工具/validate_submission.py" --inputs runs/mock-01/audit_inputs.jsonl --predictions runs/mock-01/predictions.jsonl
```

预期有七条预测和七条 trace，其中一条是合成读图故障，校验报告 `issues`、`missing_ids` 均为空。Mock 按合成输入逐条回放。夹具中的 PNG 仅用于测试材料读取，视觉事实来自合成数据。

## 3. A、B 接入和真实图像验收

| 角色 | 接入签名 | 首轮交付 |
| --- | --- | --- |
| B | `src.evidence.ocr_extractor:extract` | 用 C 的 `read_material(material_id)` 回调读取当前材料，返回 `team-0.2` 的 BResult，含材料 ID、源页、批次号原文和状态。 |
| A | `team_a.judge(context, b_result, artifact)` | 返回 `team-0.2` 的 AResult。读取已校验的 `artifact["rule"]` 和 `artifact["config"]`，写 R014 的公历日期及流水号判定，引用 B 的证据 ID。 |

将 A 的模块放在 `app.py` 同层，或在 `config.json` 用 `模块:函数` 配置 `judge`。用 Python 3.11 安装 OCR 依赖后，可以先单独验证 B 与 C。此命令用原图识别，然后在测试中对照官方公开参考。

```bash
python -m pip install -r requirements-ocr.lock
python -B test_stage3.py --official-dir "$O2_OFFICIAL_DIR"
```

RapidOCR 在本地运行。公开参考只由上述测试读取。配置随产物保存，其他模型的密钥通过运行环境注入。

阶段 4 的多字段抽取原型位于 `src/evidence/ocr_stage4.py`。用 `python -B test_stage4_facts.py -v` 验证原型的字段和证据引用。R014 运行入口为 `src.evidence.ocr_extractor:extract`。

夹具形状为 `{name, context, b_result, a_result, expected}`。R014 在 `tests/fixtures/contracts/r014/cases.json`，通用状态在 `tests/fixtures/contracts/states.json`。正式字段及 BResult/AResult 约定参见《O2 三人团队工程规范 v1.1》的 `04_接口契约与字段映射.md`。

```bash
python -B prepare_r014.py --official-dir "$O2_OFFICIAL_DIR" --mode public --out runs/r014-01
# A、B 模块到位后检查 config.json 中的两个入口
python -B app.py build --rules runs/r014-01/rules.jsonl --config runs/r014-01/config.json --out runs/r014-01/artifacts
python -B app.py infer --input runs/r014-01/audit_inputs.jsonl --artifacts runs/r014-01/artifacts --out runs/r014-01/predictions.jsonl
python -B "$O2_OFFICIAL_DIR/02_协议与评分/校验工具/validate_submission.py" --inputs runs/r014-01/audit_inputs.jsonl --predictions runs/r014-01/predictions.jsonl
```

先看校验报告的 `issues` 和 `missing_ids`，再在独立核对环节用官方《逐例讲解》29–32 或公开参考检查每条 `label`、`applicability` 和图像证据。运行目录只复制 R014 的规则、输入与四张原图。要用相同产物重跑，给 `infer --out` 一个新路径。要重建产物，给 `build --out` 一个新目录。macOS 如遇系统临时目录的符号链接，使用物理路径，例如 `/private/tmp`。

## 4. 交接时核对

- 2026-11-14 在 macOS ARM64、Python 3.11.18 环境跑过六项集成测试。Mock 演示生成七条预测，含一次模拟读图失败。官方校验报告的 `issues` 和 `missing_ids` 均为空。
- `artifact_manifest.json` 按规则 ID 和版本记录真实 policy 文件及 SHA-256，`infer` 在运行前重新核对文件摘要。A 的判断函数收到该 policy 的规则与配置。
- `predictions.jsonl.trace.jsonl` 可按 `trace_id` 回查单元、产物摘要、证据以及故障环节。单条执行失败保留为 `error`，同批健康记录继续。无匹配产物时只在 trace 写诊断，命令返回非零。
- 当前产物哈希覆盖规则和配置。联调时记录 A、B 的代码提交及模型配置，正式发布还需冻结适配器代码和运行环境。依赖锁在 macOS ARM64、Python 3.11 上实测，Windows 和 Linux 的安装验证留到对应机器上。
- `annotate`、`iterate`、`evaluate` 和产品验收属于后续里程碑。
