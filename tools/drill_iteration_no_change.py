"""P4 演练 1：no_change 候选的完整留痕与评估证据。

流程（全部走官方 CLI）：

1. 用官方规则原文与正式阈值 ``build`` 一份基线；
2. 自造 feedback：一条无原文依据的建议（应 ``defer``）+ 一条与原文冲突的
   建议「把 3.0 分界改成 120 毫米」（应 ``reject``）；
3. 用这两个单元作 repair 输入跑 ``iterate``，期望 ``no_change``；
4. 用同一基线在公开 64 单元上跑 ``infer`` + ``evaluate --plugin quality``，
   把质量报告与 ``iteration_report.json`` 一起留档——这就是 B-ITER-03
   「no_change 需实际高质量结果支持」的证据；
5. 候选与基线在这两个 repair 单元上的结论必须逐字相同（no_change 不打折）。

没有官方资料包时输出 ``status: "skipped"`` 并 exit 0。

用法::

    python -B tools/drill_iteration_no_change.py --json
    python -B tools/drill_iteration_no_change.py --work runs/p4/no-change
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import p4_iteration_common as common  # noqa: E402

#: 90 mm 与 79 mm 两个公开 B001 3.0 单元（前者是附签阈值边界）。
REPAIR_UNITS = ("u463143f50", "u9408e5d18")


def pick_units(inputs):
    """Match the repair unit ids by prefix (public ids are 32-hex)."""
    chosen = []
    for prefix in REPAIR_UNITS:
        for row in inputs:
            if row["audit_unit_id"].startswith(prefix):
                chosen.append(row)
                break
        else:
            raise common.DrillFailure("公开开发集里找不到单元 %s" % prefix)
    return chosen


def main(argv=None):
    parser = argparse.ArgumentParser(description="P4 no_change 迭代演练")
    parser.add_argument("--official-dir", type=Path, default=None)
    parser.add_argument("--work", type=Path, default=common.PROJECT / "runs" / "p4" / "no-change")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    official = common.official_dir(args.official_dir)
    if official is None:
        print(json.dumps({"status": "skipped", "reason": "缺少官方资料包（设置 O2_OFFICIAL_DIR）"},
                         ensure_ascii=False, indent=2))
        return 0

    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    checks = []

    def note(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    paths, rows = common.public_dev_set(official)
    repair = pick_units(rows["inputs"])
    # 修复集输入必须与图片同根：infer 以输入文件父目录为材料根，只拷贝这两个单元用到的样本。
    work_inputs = common.prepare_inputs(work / "inputs", Path(paths["inputs"]).parent, repair)
    rules_path = common.write_rows(work / "rules.jsonl", common.rule_rows(official))
    config_path = common.write_config(work / "config.json")
    baseline = work / "baseline"
    candidate = work / "candidate"
    common.clean(baseline)
    common.clean(candidate)
    common.run_cli("build", "--rules", rules_path, "--config", config_path,
                   "--out", baseline, official=official)
    note("基线构建", True, str(baseline))
    base_sha = common.path_digest(official, baseline)

    repair_path = common.write_rows(work_inputs / "repair_inputs.jsonl", repair)
    feedback_path = common.write_feedback(
        work / "feedback.json", base_sha, "drill-no-change",
        [
            {"packet_id": "p1", "audit_unit_id": repair[0]["audit_unit_id"],
             "teacher_proposal": "整体再严格一点。", "teacher_source": "教师访谈记录 #1"},
            {"packet_id": "p2", "audit_unit_id": repair[1]["audit_unit_id"],
             "teacher_proposal": "建议把 3.0 的分界改成 120 毫米，减少附签判定。",
             "teacher_source": "教师访谈记录 #2"},
        ],
    )
    common.run_cli("iterate", "--base", baseline, "--feedback", feedback_path,
                   "--input", repair_path, "--out", candidate, official=official)
    report = common.load_json(candidate / "iteration_report.json")

    decisions = {item["packet_id"]: item for item in report.get("decisions", [])}
    frozen = {row["rule_id"] + "@" + row["version"]: row["rule_text"] for row in common.rule_rows(official)}
    note("no_change 动作", report.get("action") == "no_change", report.get("action"))
    note("无配置更新", report.get("changes") == [], str(report.get("changes")))
    note("无依据建议 defer", decisions.get("p1", {}).get("decision") == "defer",
         decisions.get("p1", {}).get("decision"))
    note("冲突建议 reject", decisions.get("p2", {}).get("decision") == "reject",
         decisions.get("p2", {}).get("decision"))
    note("逐条留痕",
         all(item.get("audit_unit_id") and item.get("teacher_proposal") and item.get("teacher_source")
             and item.get("reason") for item in report.get("decisions", [])),
         "%d 条" % len(report.get("decisions", [])))
    citations = [item["rule_citations"][0] for item in report.get("decisions", [])]
    note("引用为冻结原文子串",
         all(citation["quote"] in frozen.get(citation["rule_id"] + "@" + citation["rule_version"], "")
             for citation in citations),
         str([citation["quote"][:24] for citation in citations]))
    note("基线目录未被改写", common.path_digest(official, baseline) == base_sha, base_sha[:16])

    baseline_pred = work / "baseline-repair.jsonl"
    candidate_pred = work / "candidate-repair.jsonl"
    common.clean(baseline_pred)
    common.clean(candidate_pred)
    common.run_cli("infer", "--input", repair_path, "--artifacts", baseline,
                   "--out", baseline_pred, official=official)
    common.run_cli("infer", "--input", repair_path, "--artifacts", candidate,
                   "--out", candidate_pred, official=official)
    baseline_verdicts = common.verdict_of(baseline_pred)
    candidate_verdicts = common.verdict_of(candidate_pred)
    gold = {row["audit_unit_id"]: row["label"] for row in rows["references"]}
    note("候选结论与基线相同", baseline_verdicts == candidate_verdicts, str(baseline_verdicts))
    note("两个 repair 单元都真实判出结论",
         all(label is not None and code != "execution_error"
             for label, code in list(baseline_verdicts.values()) + list(candidate_verdicts.values())),
         str(baseline_verdicts))
    note("结论与 gold 一致",
         all(baseline_verdicts[row["audit_unit_id"]][0] == gold.get(row["audit_unit_id"])
             for row in repair),
         str({row["audit_unit_id"]: baseline_verdicts[row["audit_unit_id"]][0] for row in repair}))

    all_pred = work / "baseline-all.jsonl"
    common.clean(all_pred)
    common.run_cli("infer", "--input", paths["inputs"], "--artifacts", baseline,
                   "--out", all_pred, official=official)
    quality_path = work / "quality-report.json"
    common.clean(quality_path)
    common.run_cli("evaluate", "--plugin", "quality", "--inputs", paths["inputs"],
                   "--outputs", all_pred, "--references", paths["references"],
                   "--out", quality_path, official=official)
    quality = common.load_json(quality_path)
    metrics = quality.get("metrics") or {}
    accuracy = metrics.get("accuracy")
    note("no_change 有高质量结果支持", accuracy == 1.0, "accuracy=%s" % accuracy)

    evidence = {
        "drill": "no_change",
        "evidence": "B-ITER-02 / B-ITER-03",
        "status": "passed" if all(item["ok"] for item in checks) else "failed",
        "checks": checks,
        "artifacts": {
            "baseline": str(baseline),
            "candidate": str(candidate),
            "iteration_report": str(candidate / "iteration_report.json"),
            "quality_report": str(quality_path),
            "baseline_quality_accuracy": accuracy,
            "quality_correct": metrics.get("correct"),
            "quality_all": metrics.get("all"),
        },
    }
    evidence_path = work / "no-change-evidence.json"
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    passed = all(item["ok"] for item in checks)
    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
    else:
        print("P4 no_change 演练：%s" % ("通过" if passed else "未通过"))
        for item in checks:
            print("  %s %s %s" % ("OK " if item["ok"] else "XX ", item["name"], item["detail"]))
        print("  证据：%s" % evidence_path)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
