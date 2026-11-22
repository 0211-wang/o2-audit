"""Verify the actual A judge against v1.1 synthetic B001 object fixtures."""

import argparse
from copy import deepcopy
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock, patch


PROJECT = Path(__file__).resolve().parents[1]


def check(official):
    sys.path.insert(0, str(PROJECT))
    from src.artifacts import build, load_artifacts
    from src.pipeline import AuditPipeline
    from src.protocol import Protocol

    a_module = importlib.import_module("team_a")
    if "B001" not in a_module.HANDLERS:
        raise ValueError("A's B001 handler is required for this check")
    cases = json.loads((PROJECT / "tests/fixtures/contracts/b001/cases.json").read_text(encoding="utf-8"))
    connected = next(case for case in cases if case["name"] == "attached_tag_connection_observed")
    for version, size, label in (("3.0", 90, "pass"), ("3.1", 90, "reject"), ("3.0", 79, "pass")):
        case = deepcopy(connected)
        case["name"] = f"tag_{size}mm_v{version}"
        case["context"]["rule_version"] = version
        case["context"]["metadata"]["package_longest_edge_mm"] = size
        case["expected"]["label"] = label
        cases.append(case)
    protocol = Protocol(official)
    results = []
    with tempfile.TemporaryDirectory(prefix="o2-b001-team-") as temporary:
        root = Path(temporary).resolve()
        config = root / "config.json"
        config.write_text(json.dumps({"mode": "team", "extractor": "src.evidence.ocr_stage7:extract",
                                      "judge": "team_a:judge"}), encoding="utf-8")
        build(official / "01_规则包/基础规则版本.jsonl", config, root / "artifacts", protocol)
        artifacts = load_artifacts(root / "artifacts", protocol)
        for case in cases:
            task = case["context"]
            pipeline = AuditPipeline(protocol, PROJECT)
            artifact = artifacts[(task["rule_id"], task["rule_version"])]
            extractor = Mock(return_value=deepcopy(case["b_result"]))
            with patch.object(pipeline, "_adapters", return_value=(extractor, a_module.judge)):
                prediction, trace = pipeline.run_unit(root / "synthetic_inputs.jsonl", task, artifact)
            correct = (prediction["execution_status"] == "completed"
                       and prediction["label"] == case["expected"]["label"]
                       and prediction["applicability"] == case["expected"]["applicability"])
            results.append({
                "case": case["name"], "rule_version": task["rule_version"],
                "expected_label": case["expected"]["label"], "label": prediction["label"],
                "applicability": prediction["applicability"], "reason_code": prediction["reason_code"],
                "execution_status": prediction["execution_status"], "correct": correct,
                "failed_stage": trace.get("failed_stage"),
            })
    return {"scope": "synthetic_b_result_with_real_a_and_c", "cases": results, "passed": all(r["correct"] for r in results)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-dir", type=Path, default=os.environ.get("O2_OFFICIAL_DIR"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.official_dir is None:
        parser.error("Set O2_OFFICIAL_DIR or pass --official-dir")
    try:
        report = check(args.official_dir.resolve())
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(text)
        print(text, end="")
        return int(not report["passed"])
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(1, f"check_b001_team: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
