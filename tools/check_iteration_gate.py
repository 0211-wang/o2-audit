"""Run the published repair/protected iteration gate on public development data.

The organizer's iteration contract freezes a baseline, compares a candidate on a
repair set and an isolated protection set, and only promotes the candidate when

* the protection set gains no new joint errors,
* the repair set does not lose accuracy,
* neither side introduces execution failures, and
* both comparisons are complete (no invalid or missing outputs).

This tool reproduces that gate locally on the public development set: it runs the
baseline and the candidate artifacts over the same tasks, then calls the official
``quality.gate`` through the registered ``iteration_gate`` plugin.

Usage::

    python -B tools/check_iteration_gate.py \\
        --base runs/baseline --candidate runs/candidate \\
        --inputs "$O2_OFFICIAL_DIR/03_公开开发集/inputs/audit_inputs.jsonl" \\
        --references "$O2_OFFICIAL_DIR/03_公开开发集/references/audit_gold.jsonl" \\
        --repair-inputs runs/p4/repair_inputs.jsonl \\
        --work runs/p4/gate-work --out runs/p4/gate-report.json

The repair set should be the frozen rules the feedback may touch (B001 in this
project); every other scheduled unit is the protection set.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "app.py"


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def run_capture(*args: str) -> tuple[int, str, str]:
    """Run the CLI in a child process and capture both streams."""
    proc = subprocess.run(
        [sys.executable, "-B", str(APP), *args],
        cwd=str(REPO),
        capture_output=True,
    )
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", errors="replace"),
        proc.stderr.decode("utf-8", errors="replace"),
    )


def run_or_fail(label: str, *args: str) -> str:
    code, stdout, stderr = run_capture(*args)
    if code != 0:
        raise SystemExit(
            "%s 失败（exit %d）\n%s\n%s" % (label, code, stdout.strip()[-2000:], stderr.strip()[-2000:])
        )
    return stdout.strip()


def clean(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()
    trace = Path(str(path) + ".trace.jsonl")
    if trace.exists():
        trace.unlink()


def file_digest(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def infer(label: str, inputs: Path, artifacts: Path, out: Path, *, force: bool = False) -> None:
    """Run ``infer`` once per (inputs, artifact manifest) pair.

    公开集两轮推理各要几分钟，重跑门禁时按内容哈希复用已有预测，避免重复付费。
    """
    if out.is_file() and not force:
        print("%s：复用已有预测 %s" % (label, out.name), file=sys.stderr)
        return
    clean(out)
    run_or_fail(label, "infer", "--input", str(inputs), "--artifacts", str(artifacts), "--out", str(out))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Public repair/protected iteration gate.")
    parser.add_argument("--base", type=Path, required=True, help="Frozen baseline artifact directory")
    parser.add_argument("--candidate", type=Path, required=True, help="Candidate artifact directory")
    parser.add_argument("--inputs", type=Path, required=True, help="All scheduled audit inputs (repair + protected)")
    parser.add_argument("--references", type=Path, required=True, help="Public references for the same batch")
    parser.add_argument("--repair-inputs", type=Path, required=True, help="Repair subset of the scheduled inputs")
    parser.add_argument("--work", type=Path, required=True, help="Scratch directory for predictions")
    parser.add_argument("--out", type=Path, required=True, help="Gate report (JSON)")
    parser.add_argument("--json", action="store_true", help="Print the machine-readable summary")
    parser.add_argument("--force", action="store_true", help="Re-run inference even when cached predictions exist")
    args = parser.parse_args(argv)

    for path in (args.base, args.candidate):
        if not (path / "artifact_manifest.json").is_file():
            raise SystemExit(f"缺少产物清单：{path / 'artifact_manifest.json'}")

    inputs = read_jsonl(args.inputs)
    references = read_jsonl(args.references)
    repair = read_jsonl(args.repair_inputs)
    scheduled = {row["audit_unit_id"] for row in inputs}
    if {row["audit_unit_id"] for row in references} != scheduled:
        raise SystemExit("参考集与调度输入不一致")
    repair_ids = {row["audit_unit_id"] for row in repair}
    if not repair_ids or not repair_ids <= scheduled:
        raise SystemExit("repair 子集为空或不在调度输入内")

    args.work.mkdir(parents=True, exist_ok=True)
    key_inputs = file_digest(args.inputs)
    baseline_out = args.work / ("baseline-%s-%s.jsonl" % (key_inputs, file_digest(args.base / "artifact_manifest.json")))
    candidate_out = args.work / ("candidate-%s-%s.jsonl" % (key_inputs, file_digest(args.candidate / "artifact_manifest.json")))
    infer("基线推理", args.inputs, args.base, baseline_out, force=args.force)
    infer("候选推理", args.inputs, args.candidate, candidate_out, force=args.force)

    clean(args.out)
    run_or_fail(
        "门禁评估",
        "evaluate", "--plugin", "iteration_gate",
        "--inputs", str(args.inputs),
        "--outputs", str(candidate_out),
        "--references", str(args.references),
        "--baseline-outputs", str(baseline_out),
        "--repair-inputs", str(args.repair_inputs),
        "--out", str(args.out),
    )
    report = json.loads(args.out.read_text(encoding="utf-8"))
    metrics = report.get("metrics") or {}
    diagnostics = {item.get("set"): item for item in report.get("diagnostics") or []}
    protected = diagnostics.get("protected") or {}
    repair_diag = diagnostics.get("repair") or {}
    failures = [
        item.get("new_execution_failure_ids")
        for item in report.get("diagnostics") or []
        if "new_execution_failure_ids" in item
    ]

    promotion = bool(metrics.get("promotion_eligible"))
    summary = {
        "passed": promotion,
        "promotion_eligible": promotion,
        "comparison_inputs_valid": bool(metrics.get("comparison_inputs_valid")),
        "repair": {
            "units": len(repair_ids),
            "baseline_accuracy": repair_diag.get("baseline_accuracy"),
            "candidate_accuracy": repair_diag.get("candidate_accuracy"),
            "new_error_ids": repair_diag.get("new_error_ids") or [],
        },
        "protected": {
            "units": len(scheduled) - len(repair_ids),
            "baseline_accuracy": protected.get("baseline_accuracy"),
            "candidate_accuracy": protected.get("candidate_accuracy"),
            "new_error_ids": protected.get("new_error_ids") or [],
        },
        "new_execution_failure_ids": failures[0] if failures else [],
        "report": str(args.out),
        "baseline_outputs": str(baseline_out),
        "candidate_outputs": str(candidate_out),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("公开 repair/protected 迭代门禁：%s" % ("通过" if promotion else "未通过"))
        print("  repair 集 %d 单元：baseline=%.4f candidate=%.4f 新增错误=%s" % (
            summary["repair"]["units"],
            summary["repair"]["baseline_accuracy"] or 0.0,
            summary["repair"]["candidate_accuracy"] or 0.0,
            summary["repair"]["new_error_ids"] or "无",
        ))
        print("  保护集 %d 单元：baseline=%.4f candidate=%.4f 新增错误=%s" % (
            summary["protected"]["units"],
            summary["protected"]["baseline_accuracy"] or 0.0,
            summary["protected"]["candidate_accuracy"] or 0.0,
            summary["protected"]["new_error_ids"] or "无",
        ))
        print("  新增执行失败：%s" % (summary["new_execution_failure_ids"] or "无"))
        print("  报告：%s" % args.out)
    return 0 if promotion else 1


if __name__ == "__main__":
    raise SystemExit(main())
