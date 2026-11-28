"""P4 演练 2：阈值漂移被迭代修正，门禁放行，版本可回滚。

流程（全部走官方 CLI）：

1. 故意用错误配置（B001 3.0 分界 80 毫米）``build`` 漂移基线；
2. 反馈「小包装分界应按规则原文执行」，``iterate`` 应把配置校回 100 毫米；
3. 公开集门禁（``tools/check_iteration_gate.py``）应看到 repair 准确率回升、
   保护集无新增错误，``promotion_eligible`` 为真；
4. version store 演练 activate → rollback（带 ``--expected-active``），
   ``infer --artifacts <store>`` 跟随活动快照，过期请求被拒。

没有官方资料包时输出 ``status: "skipped"`` 并 exit 0。

用法::

    python -B tools/drill_iteration_threshold.py --json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import p4_iteration_common as common  # noqa: E402

#: 90 mm 附签单元：3.0 正确阈值 100 时 pass，漂移成 80 时会误判 reject。
BOUNDARY_UNIT = "u463143f50"


def main(argv=None):
    parser = argparse.ArgumentParser(description="P4 阈值修复迭代演练")
    parser.add_argument("--official-dir", type=Path, default=None)
    parser.add_argument("--work", type=Path, default=common.PROJECT / "runs" / "p4" / "threshold")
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
    b001 = [row for row in rows["inputs"] if row["rule_id"] == "B001"]
    b001_30 = [row for row in b001 if row["rule_version"] == "3.0"]
    work_inputs = common.prepare_inputs(work / "inputs", Path(paths["inputs"]).parent, b001_30)
    boundary = next((row for row in b001_30 if row["audit_unit_id"].startswith(BOUNDARY_UNIT)), None)
    if boundary is None:
        raise common.DrillFailure("找不到边界单元 %s" % BOUNDARY_UNIT)
    gold = {row["audit_unit_id"]: row for row in rows["references"]}

    rules_path = common.write_rows(work / "rules.jsonl", common.rule_rows(official))
    config_path = common.write_config(work / "config-drift.json", drift={"3.0": 80})
    baseline = work / "baseline"
    candidate = work / "candidate"
    common.clean(baseline)
    common.clean(candidate)
    common.run_cli("build", "--rules", rules_path, "--config", config_path,
                   "--out", baseline, official=official)

    baseline_manifest = common.load_json(baseline / "artifact_manifest.json")
    candidate_manifest = {}  # filled after iterate
    entry = next(item for item in baseline_manifest["entries"]
                 if item["rule_id"] == "B001" and item["rule_version"] == "3.0")
    drifted = common.load_json(baseline / entry["path"])
    note("基线确实漂移", drifted["config"]["rules"]["B001"]["thresholds_mm"]["3.0"] == 80,
         "3.0=%s" % drifted["config"]["rules"]["B001"]["thresholds_mm"]["3.0"])

    repair_path = common.write_rows(work_inputs / "repair_inputs.jsonl", b001_30)
    base_sha = common.path_digest(official, baseline)
    feedback_path = common.write_feedback(
        work / "feedback.json", base_sha, "drill-threshold",
        [{"packet_id": "p1", "audit_unit_id": boundary["audit_unit_id"],
          "teacher_proposal": "小包装分界应按规则原文执行，当前配置把 90 毫米附签误判了。",
          "teacher_source": "教师反馈 #7"}],
    )
    common.run_cli("iterate", "--base", baseline, "--feedback", feedback_path,
                   "--input", repair_path, "--out", candidate, official=official)
    report = common.load_json(candidate / "iteration_report.json")
    changes = report.get("changes") or []
    change = changes[0] if len(changes) == 1 else {}
    decisions = {item["packet_id"]: item for item in report.get("decisions", [])}

    note("迭代动作 changed", report.get("action") == "changed", report.get("action"))
    note("反馈被采纳", decisions.get("p1", {}).get("decision") == "accept",
         decisions.get("p1", {}).get("decision"))
    note("改动绑定采纳的 packet", change.get("packet_ids") == ["p1"], str(change.get("packet_ids")))
    note("改动前后配置可追溯",
         (change.get("before_config") or {}).get("rules", {}).get("B001", {})
         .get("thresholds_mm", {}).get("3.0") == 80
         and (change.get("after_config") or {}).get("rules", {}).get("B001", {})
         .get("thresholds_mm", {}).get("3.0") == 100,
         "80 -> 100")
    note("产物哈希随配置改变", change.get("before_sha256") != change.get("after_sha256"),
         (change.get("before_sha256") or "")[:12] + " -> " + (change.get("after_sha256") or "")[:12])

    candidate_manifest = common.load_json(candidate / "artifact_manifest.json")
    baseline_by_key = {(item["rule_id"], item["rule_version"]): item["sha256"]
                       for item in baseline_manifest["entries"]}
    candidate_by_key = {(item["rule_id"], item["rule_version"]): item["sha256"]
                        for item in candidate_manifest["entries"]}
    reused = [key for key in baseline_by_key
              if key != ("B001", "3.0") and baseline_by_key[key] == candidate_by_key.get(key)]
    note("无关规则复用原产物", len(reused) == len(baseline_by_key) - 1,
         "%d/%d 个未受影响产物复用" % (len(reused), len(baseline_by_key) - 1))

    repair_pred = work / "baseline-repair.jsonl"
    common.clean(repair_pred)
    common.run_cli("infer", "--input", repair_path, "--artifacts", baseline,
                   "--out", repair_pred, official=official)
    baseline_verdicts = common.verdict_of(repair_pred)
    note("漂移基线把边界单元判错",
         baseline_verdicts[boundary["audit_unit_id"]][0] == "reject"
         and gold[boundary["audit_unit_id"]]["label"] == "pass",
         str(baseline_verdicts[boundary["audit_unit_id"]]))

    gate_work = work / "gate-work"
    gate_report_path = work / "gate-report.json"
    common.clean(gate_report_path)
    gate_stdout = common.run_script(
        common.PROJECT / "tools" / "check_iteration_gate.py",
        "--base", baseline, "--candidate", candidate,
        "--inputs", paths["inputs"], "--references", paths["references"],
        "--repair-inputs", common.write_rows(work / "gate-repair.jsonl", b001),
        "--work", gate_work, "--out", gate_report_path, "--json",
        official=official,
    )
    gate = json.loads(gate_stdout[gate_stdout.find("{"):])
    note("门禁放行候选", gate.get("promotion_eligible") is True, str(gate.get("promotion_eligible")))
    note("repair 准确率回升",
         (gate.get("repair", {}).get("candidate_accuracy") or 0) > (gate.get("repair", {}).get("baseline_accuracy") or 0),
         "baseline=%s candidate=%s" % (gate.get("repair", {}).get("baseline_accuracy"),
                                       gate.get("repair", {}).get("candidate_accuracy")))
    note("保护集无新增错误", not (gate.get("protected", {}).get("new_error_ids") or []),
         str(gate.get("protected", {}).get("new_error_ids")))
    candidate_verdicts = common.verdict_of(Path(gate["candidate_outputs"]))
    note("候选修正边界结论",
         candidate_verdicts[boundary["audit_unit_id"]][0] == "pass",
         str(candidate_verdicts[boundary["audit_unit_id"]]))

    store = work / "store"
    common.clean(store)
    base_registered = json.loads(common.run_cli("version", "--store", store, "register",
                                                "--artifacts", baseline, official=official))
    cand_registered = json.loads(common.run_cli("version", "--store", store, "register",
                                                "--artifacts", candidate, official=official))
    note("版本库登记两个版本",
         base_registered.get("sha256") == base_sha and cand_registered.get("sha256") != base_sha,
         "")
    activated = json.loads(common.run_cli("version", "--store", store, "activate",
                                          "--sha256", cand_registered["sha256"],
                                          official=official))
    note("候选激活", activated.get("active_sha256") == cand_registered["sha256"]
         and activated.get("previous_sha256") is None, "")
    rolled = json.loads(common.run_cli("version", "--store", store, "rollback",
                                       "--sha256", base_registered["sha256"],
                                       "--expected-active", cand_registered["sha256"],
                                       official=official))
    note("回滚到基线", rolled.get("active_sha256") == base_registered["sha256"], "")
    stale = subprocess.run(
        [sys.executable, "-B", str(common.APP), "version", "--store", str(store), "activate",
         "--sha256", cand_registered["sha256"], "--expected-active", cand_registered["sha256"]],
        cwd=str(common.PROJECT), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    note("过期激活请求被拒", stale.returncode != 0, (stale.stderr or "").strip()[-160:])
    listing = json.loads(common.run_cli("version", "--store", store, "list", official=official))
    note("活动指针与历史一致",
         listing.get("active_sha256") == base_registered["sha256"]
         and [event["action"] for event in listing.get("history", [])] == ["activate", "rollback"],
         str([event["action"] for event in listing.get("history", [])]))

    store_pred = work / "store-repair.jsonl"
    common.clean(store_pred)
    common.run_cli("infer", "--input", repair_path, "--artifacts", store,
                   "--out", store_pred, official=official)
    note("推理跟随回滚后的活动快照",
         common.verdict_of(store_pred) == baseline_verdicts, "")

    evidence = {
        "drill": "threshold",
        "evidence": "B-ITER-01 / B-ITER-03 / B-ITER-04",
        "status": "passed" if all(item["ok"] for item in checks) else "failed",
        "checks": checks,
        "artifacts": {
            "baseline": str(baseline),
            "candidate": str(candidate),
            "iteration_report": str(candidate / "iteration_report.json"),
            "gate_report": str(gate_report_path),
            "version_store": str(store),
        },
    }
    evidence_path = work / "threshold-evidence.json"
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    passed = all(item["ok"] for item in checks)
    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
    else:
        print("P4 阈值修复演练：%s" % ("通过" if passed else "未通过"))
        for item in checks:
            print("  %s %s %s" % ("OK " if item["ok"] else "XX ", item["name"], item["detail"]))
        print("  证据：%s" % evidence_path)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
