"""Verify that annotation labels come from the same audit as ``infer``.

The rubric asks for one audit chain: ``annotate`` and ``infer`` must share the
built artifacts, the extractor and the judge, so a target's ``label`` is the
whole-unit conclusion ``infer`` reports for the same unit.  This check runs both
commands on the same input, validates the annotations with the official
``validate_annotations.py`` (separate process) and compares against the public
references when they are available.

    python -B tools/check_annotation_team.py
    python -B tools/check_annotation_team.py --input ... --targets ... --references ...

Exit code 0 means: labels agree with ``infer``, every unit was audited exactly
once, and the official validator reported no issues.  Without the OCR runtime
(``rapidocr_onnxruntime``) the check reports ``skipped`` and exits 0 — the real
chain needs the B-side OCR dependency, and CI installs only ``requirements.txt``.
"""

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata


PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_SAMPLE = Path("03_公开开发集") / "标注样例"
DEFAULT_VALIDATOR = Path("02_协议与评分") / "校验工具" / "validate_annotations.py"


def default_official():
    return Path(os.environ.get("O2_OFFICIAL_DIR") or PROJECT / "src" / "official_protocol")


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def write_jsonl(path, rows):
    Path(path).write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def trace_of(path):
    """``app.py annotate`` writes failures into ``<out>.trace.jsonl``."""
    return Path(str(path) + ".trace.jsonl")


def run_capture(*args):
    """Run a command and keep its output, whatever the exit code."""
    completed = subprocess.run(
        [sys.executable, "-B", *map(str, args)],
        cwd=str(PROJECT),
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


def run(*args):
    """Run a command that must succeed (build / infer / annotate)."""
    code, stdout, stderr = run_capture(*args)
    if code != 0:
        raise SystemExit(
            "command failed: %s\nstdout:\n%s\nstderr:\n%s" % (" ".join(map(str, args)), stdout, stderr)
        )
    return stdout


def rule_rows(official, tasks):
    """Rule records for every (rule_id, version) the tasks need."""
    wanted = sorted({(task["rule_id"], str(task["rule_version"])) for task in tasks})
    rows, missing = [], []
    package = official / "01_规则包"
    advanced = {}
    path = package / "进阶规则60条.jsonl"
    if path.is_file():
        for row in read_jsonl(path):
            advanced[(row["rule_id"], str(row.get("rule_version", "3.0")))] = row["rule_text"]
    for rule_id, version in wanted:
        basic = package / ("基础规则%s_%s.json" % (rule_id, version))
        if basic.is_file():
            rows.append(dict(rule_id=rule_id, version=version,
                             rule_text=json.loads(basic.read_text(encoding="utf-8"))["rule_text"]))
        elif (rule_id, version) in advanced:
            rows.append(dict(rule_id=rule_id, version=version, rule_text=advanced[(rule_id, version)]))
        else:
            missing.append("%s@%s" % (rule_id, version))
    if missing:
        raise SystemExit("no rule text for: %s" % ", ".join(missing))
    return rows


def normalized_text(value):
    """Gold uses ``unicode_nfkc_strip``; compare values the same way."""
    if value is None:
        return None
    return unicodedata.normalize("NFKC", str(value)).strip()


def iou(first, second):
    if not (isinstance(first, list) and isinstance(second, list) and len(first) == len(second) == 4):
        return 0.0
    try:
        ax0, ay0, ax1, ay1 = (float(value) for value in first)
        bx0, by0, bx1, by1 = (float(value) for value in second)
    except (TypeError, ValueError):
        return 0.0
    inter = max(0.0, min(ax1, bx1) - max(ax0, bx0)) * max(0.0, min(ay1, by1) - max(ay0, by0))
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / union if union > 0 else 0.0


def check(official, sample, config, out_dir):
    tasks_path = sample / "inputs" / "tasks.jsonl"
    targets_path = sample / "inputs" / "targets.jsonl"
    references = sample / "references" / "annotation_gold.jsonl"
    tasks = read_jsonl(tasks_path)
    targets = {target["annotation_id"] for target in read_jsonl(targets_path)}
    gold = {}
    if references.is_file():
        gold = {row["annotation_id"]: row for row in read_jsonl(references)}

    work = Path(out_dir)
    artifacts = work / "artifacts"
    predictions_path = work / "predictions.jsonl"
    annotations_path = work / "annotations.jsonl"
    rules_path = work / "rules.jsonl"
    config_path = work / "config.json"
    # 重跑时清掉上一轮的产物（只动本工具自己生成的名字）。
    if artifacts.exists():
        shutil.rmtree(artifacts)
    for stale in (predictions_path, trace_of(predictions_path),
                  annotations_path, trace_of(annotations_path)):
        if stale.exists():
            stale.unlink()
    write_jsonl(rules_path, rule_rows(official, tasks))
    config_path.write_text(json.dumps(json.loads(Path(config).read_text(encoding="utf-8")),
                                     ensure_ascii=False), encoding="utf-8")

    run(PROJECT / "app.py", "build", "--rules", rules_path, "--config", config_path, "--out", artifacts)
    run(PROJECT / "app.py", "infer", "--input", tasks_path, "--artifacts", artifacts, "--out", predictions_path)
    run(PROJECT / "app.py", "annotate", "--input", tasks_path, "--targets", targets_path,
        "--artifacts", artifacts, "--out", annotations_path)

    predictions = {row["audit_unit_id"]: row for row in read_jsonl(predictions_path)}
    annotations = read_jsonl(annotations_path)
    trace_path = trace_of(annotations_path)
    traces = read_jsonl(trace_path)

    report = {
        "status": "checked",
        "sample": str(sample),
        "units": len(tasks),
        "targets": len(targets),
        "annotations": len(annotations),
        "label_mismatches": [],
        "missing_annotations": [],
        "audit_runs": {},
        "validator": None,
        "gold": {"checked": 0, "label": 0, "status": 0, "value": 0,
                 "bbox_iou": [], "below_minimum": [], "mismatches": []},
    }

    # 1. label 同源：每个目标的 label 必须等于 infer 对同一单位的结论。
    for row in annotations:
        prediction = predictions.get(row["audit_unit_id"])
        if prediction is None:
            report["label_mismatches"].append(
                {"annotation_id": row["annotation_id"], "reason": "unit_missing_from_infer"})
            continue
        if row["label"] != prediction["label"]:
            report["label_mismatches"].append({
                "annotation_id": row["annotation_id"],
                "infer": prediction["label"],
                "annotation": row["label"],
            })
    seen = {row["annotation_id"] for row in annotations}
    report["missing_annotations"] = sorted(targets - seen)

    # 2. 一个单位只审一次：同一单位的所有目标共享同一个 audit_trace_id。
    per_unit = {}
    for trace in traces:
        unit = trace.get("audit_unit_id")
        if unit is None:
            continue
        entry = per_unit.setdefault(unit, {"targets": 0, "audit_traces": 0, "trace_ids": set()})
        entry["targets"] += 1
        if "audit_trace" in trace:
            entry["audit_traces"] += 1
        if trace.get("audit_trace_id"):
            entry["trace_ids"].add(trace["audit_trace_id"])
    report["audit_runs"] = {
        unit: {"targets": entry["targets"], "audit_traces": entry["audit_traces"],
               "trace_ids": len(entry["trace_ids"])}
        for unit, entry in sorted(per_unit.items())
    }

    # 3. 官方校验器：八个字段、材料、源页、bbox 合法性（独立进程）。
    validator = official / DEFAULT_VALIDATOR
    if validator.is_file():
        # 校验器有问题时返回非零，但报告仍在 stdout，这里照样解析。
        code, stdout, stderr = run_capture(validator, "--inputs", tasks_path, "--targets", targets_path,
                                           "--predictions", annotations_path, "--references", references)
        try:
            verdict = json.loads(stdout)
        except json.JSONDecodeError:
            report["validator"] = {"error": (stderr or stdout).strip(), "exit": code}
        else:
            report["validator"] = {
                "exit": code,
                "issues": verdict.get("issues", []),
                "missing": verdict.get("missing", []),
                "score7": verdict.get("score7"),
            }

    # 4. 公开参考：值、状态、label、bbox（IoU≥0.5）。
    for row in annotations:
        reference = gold.get(row["annotation_id"])
        if reference is None:
            continue
        bucket = report["gold"]
        bucket["checked"] += 1
        if row["label"] == reference.get("expected_label"):
            bucket["label"] += 1
        if row["status"] == reference.get("expected_status"):
            bucket["status"] += 1
        if normalized_text(row["value"]) == normalized_text(reference.get("expected_value")):
            bucket["value"] += 1
        bucket["bbox_iou"].append(round(iou(row.get("bbox"), reference.get("expected_bbox")), 4))
        minimum = float(reference.get("bbox_iou_min") or 0.5)
        if bucket["bbox_iou"][-1] < minimum:
            bucket["below_minimum"].append({"annotation_id": row["annotation_id"],
                                            "iou": bucket["bbox_iou"][-1], "min": minimum})
        if row["status"] != reference.get("expected_status") \
                or normalized_text(row["value"]) != normalized_text(reference.get("expected_value")):
            bucket["mismatches"].append({"annotation_id": row["annotation_id"],
                                         "status": row["status"],
                                         "expected_status": reference.get("expected_status"),
                                         "value": row["value"],
                                         "expected_value": reference.get("expected_value")})

    failures = []
    if report["label_mismatches"]:
        failures.append("label 与 infer 不一致：%d 条" % len(report["label_mismatches"]))
    if report["missing_annotations"]:
        failures.append("缺少标注：%s" % ", ".join(report["missing_annotations"]))
    for unit, entry in report["audit_runs"].items():
        if entry["audit_traces"] != 1 or entry["trace_ids"] != 1:
            failures.append("单位 %s 审核次数不是 1（%s）" % (unit, entry))
    if report["validator"] is not None:
        if report["validator"].get("error") or report["validator"].get("issues") \
                or report["validator"].get("missing"):
            failures.append("官方校验未通过")
    if gold and report["gold"]["label"] != report["gold"]["checked"]:
        failures.append("公开参考 label 不一致：%d/%d" % (report["gold"]["label"], report["gold"]["checked"]))
    if report["gold"]["below_minimum"]:
        failures.append("bbox IoU 低于下限：%s" % report["gold"]["below_minimum"])
    report["failures"] = failures
    report["passed"] = not failures
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-dir", type=Path)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--config", type=Path, default=PROJECT / "config" / "team.json")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--keep", action="store_true", help="Keep the generated artifacts and outputs")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if importlib.util.find_spec("rapidocr_onnxruntime") is None:
        print(json.dumps({"status": "skipped",
                          "reason": "rapidocr_onnxruntime 未安装：真实标注链路需要 B 侧 OCR 运行时",
                          "hint": "python -m pip install -r requirements-ocr.txt"}, ensure_ascii=False))
        return 0

    official = (args.official_dir or default_official()).resolve()
    sample = (args.sample or official / DEFAULT_SAMPLE).resolve()
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        report = check(official, sample, args.config.resolve(), args.out)
    else:
        with tempfile.TemporaryDirectory(prefix="o2-annotation-team-") as temporary:
            report = check(official, sample, args.config.resolve(), Path(temporary).resolve())
            if not args.keep:
                report["workdir"] = None
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("标注 label 与 infer 同源：%s" % ("通过" if report["passed"] else "失败"))
        print("  单位 %d / 目标 %d / 标注 %d" % (report["units"], report["targets"], report["annotations"]))
        if report["gold"]["checked"]:
            gold = report["gold"]
            print("  公开参考：label %d/%d、status %d/%d、value %d/%d、bbox IoU %s"
                  % (gold["label"], gold["checked"], gold["status"], gold["checked"],
                     gold["value"], gold["checked"], gold["bbox_iou"]))
            for mismatch in gold["mismatches"]:
                print("  · %s status=%s（期望 %s）value=%r（期望 %r）"
                      % (mismatch["annotation_id"], mismatch["status"], mismatch["expected_status"],
                         mismatch["value"], mismatch["expected_value"]))
        if report["validator"] is not None:
            validator = report["validator"]
            if validator.get("error"):
                print("  官方校验：失败（%s）" % validator["error"].splitlines()[0])
            else:
                print("  官方校验：issues=%d missing=%d exit=%s"
                      % (len(validator.get("issues", [])), len(validator.get("missing", [])),
                         validator.get("exit")))
        for failure in report["failures"]:
            print("  - %s" % failure)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
