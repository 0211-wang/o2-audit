"""Verify the real R014 team CLI on public inputs and a copied-material fault."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from runpy import run_path
from unicodedata import normalize


PROJECT = Path(__file__).resolve().parents[1]


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _run(cwd, script, *args):
    env = dict(os.environ)
    env.pop("O2_OFFICIAL_DIR", None)
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(script), *map(str, args)],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
    )
    if result.returncode:
        detail = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        command = " ".join(map(str, args))
        raise ValueError(f"{script.name} {command} exited {result.returncode}\n{detail}")
    return result.stdout


def _index(rows, name):
    indexed = {row["audit_unit_id"]: row for row in rows}
    _require(len(indexed) == len(rows), f"Duplicate audit_unit_id in {name}")
    return indexed


def _checked_run(run_dir, validator, inputs, output, tasks, entry, read_rows):
    report = json.loads(_run(run_dir, validator, "--inputs", inputs, "--predictions", output))
    _require(
        report["protocol_version"] == "1.3.1" and not report["issues"] and not report["missing_ids"],
        f"Official validator rejected {output.name}: {report}",
    )
    predictions = _index(read_rows(output, False), output.name)
    trace_path = output.with_name(output.name + ".trace.jsonl")
    traces = _index(read_rows(trace_path, False), trace_path.name)
    _require(predictions.keys() == traces.keys() == tasks.keys(), f"Unit mismatch in {output.name}")
    trace_ids = set()
    for uid, prediction in predictions.items():
        trace = traces[uid]
        trace_id = prediction["trace_id"]
        _require(trace_id not in trace_ids, f"Duplicate trace_id in {output.name}: {trace_id}")
        trace_ids.add(trace_id)
        _require(
            prediction["artifact_version"] == entry["artifact_version"]
            and trace["artifact_sha256"] == entry["sha256"]
            and trace["artifact_path"] == entry["path"],
            f"Artifact binding mismatch for {uid} in {output.name}",
        )
        _require(
            trace["sample_id"] == tasks[uid]["sample_id"] and trace["mode"] == "team"
            and all(trace.get(key) == value for key, value in prediction.items()),
            f"Trace does not match prediction for {uid} in {output.name}",
        )
    return predictions, traces


def _check_public_predictions(predictions, references):
    _require(predictions.keys() == references.keys(), "Public predictions and references cover different units")
    summary = []
    for uid, prediction in predictions.items():
        reference = references[uid]
        case = reference["case_name"]
        _require(
            prediction["execution_status"] == "completed"
            and all(prediction[key] == reference[key] for key in ("label", "applicability")),
            f"{case}: expected {reference['label']}/{reference['applicability']}, got "
            f"{prediction['execution_status']} {prediction['label']}/{prediction['applicability']}",
        )
        for source in reference["evidence"]:
            matching = [
                item for item in prediction["evidence"]
                if item["material_id"] == source["material_id"] and item["page_index"] == source["page_index"]
            ]
            _require(matching, f"{case}: no evidence on the expected material and source page")
            texts = [normalize("NFKC", item["fact"]) for item in matching]
            for fact in source["visible_facts"]:
                if fact["readable"]:
                    expected = normalize("NFKC", fact["text"]).partition(":")[2].strip()
                    _require(
                        expected and any(expected in text for text in texts),
                        f"{case}: evidence omits the readable batch number",
                    )
        summary.append({"case": case, "label": prediction["label"], "applicability": prediction["applicability"]})
    return summary


def _verify(official, scratch):
    protocol_name = "02_协议与评分"
    official_protocol = official / protocol_name
    tools = official_protocol / "校验工具"
    contracts = run_path(str(tools / "contracts.py"))
    read_rows = contracts["read_rows"]
    path_digest = run_path(str(tools / "artifact_hash.py"))["path_digest"]
    validator = tools / "validate_submission.py"
    run_dir = scratch / "r014"
    inputs = run_dir / "audit_inputs.jsonl"
    artifacts = run_dir / "artifacts"
    app = PROJECT / "app.py"

    runtime_root = scratch / "protocol"
    runtime_protocol = runtime_root / protocol_name
    for relative in ("input.schema.json", "output.schema.json", "校验工具/contracts.py", "校验工具/artifact_hash.py"):
        destination = runtime_protocol / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(official_protocol / relative, destination)

    _run(scratch, PROJECT / "prepare_r014.py", "--official-dir", official, "--mode", "public", "--out", run_dir)
    tasks = _index(read_rows(inputs, False), inputs.name)
    _require(len(tasks) == 4, "Expected four public R014 units")
    _run(run_dir, app, "--official-dir", runtime_root, "build", "--rules", run_dir / "rules.jsonl",
         "--config", run_dir / "config.json", "--out", artifacts)
    manifest = artifacts / "artifact_manifest.json"
    entries = contracts["strict_loads"](manifest.read_text(encoding="utf-8"))["entries"]
    _require(len(entries) == 1, "Expected one R014 manifest entry")
    entry = entries[0]
    _require((entry["rule_id"], entry["rule_version"]) == ("R014", "3.0"), "Expected an R014@3.0 artifact")
    relative = entry["path"]
    _require(contracts["safe_relative"](relative), "Unsafe artifact path in the manifest")
    root_sha256 = path_digest(artifacts)
    _require(path_digest(artifacts / relative) == entry["sha256"], "Manifest entry hash does not match artifact")

    normal = run_dir / "predictions.jsonl"
    fault = run_dir / "fault.jsonl"
    infer_args = ("--official-dir", runtime_root, "infer", "--input", inputs, "--artifacts", artifacts, "--out")
    _run(run_dir, app, *infer_args, normal)
    predictions, _ = _checked_run(run_dir, validator, inputs, normal, tasks, entry, read_rows)

    fault_uid = next(iter(tasks))
    material = tasks[fault_uid]["materials"][0]
    relative = material["relative_path"]
    material_path = run_dir / relative
    uses = sum(item["relative_path"] == relative for task in tasks.values() for item in task["materials"])
    _require(
        uses == 1 and material_path.resolve().is_relative_to(run_dir) and not material_path.is_symlink(),
        "The injected fault needs a copied material unique to one audit unit",
    )
    material_path.unlink()
    _run(run_dir, app, *infer_args, fault)
    faults, fault_traces = _checked_run(run_dir, validator, inputs, fault, tasks, entry, read_rows)
    _require(path_digest(artifacts) == root_sha256, "Inference changed the built artifact directory")

    failed = faults[fault_uid]
    _require(
        failed["execution_status"] == "error" and failed["label"] is None
        and failed["error_code"] == "material_read_failed" and fault_traces[fault_uid]["failed_stage"] == "extract",
        f"Expected one traced material read failure for {fault_uid}",
    )
    stable_fields = ("execution_status", "label", "applicability", "reason_code", "reason", "evidence")
    for uid in tasks.keys() - {fault_uid}:
        _require(
            all(faults[uid][key] == predictions[uid][key] for key in stable_fields),
            f"Healthy unit changed after material fault: {uid}",
        )

    gold = official / "03_公开开发集" / "references" / "audit_gold.jsonl"
    references = _index([row for row in read_rows(gold, False) if row["rule_id"] == "R014"], gold.name)
    return {
        "protocol_version": "1.3.1",
        "artifact_root_sha256": root_sha256,
        "public_cases": _check_public_predictions(predictions, references),
        "injected_fault": {
            "audit_unit_id": fault_uid,
            "error_code": failed["error_code"],
            "healthy_units": len(tasks) - 1,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-dir", type=Path, default=os.environ.get("O2_OFFICIAL_DIR"))
    args = parser.parse_args()
    if args.official_dir is None:
        parser.error("Set O2_OFFICIAL_DIR or pass --official-dir")
    try:
        with tempfile.TemporaryDirectory(prefix="o2-r014-public-") as temporary:
            report = _verify(args.official_dir.expanduser().resolve(), Path(temporary).resolve())
    except (OSError, ValueError) as exc:
        parser.exit(1, f"check_r014_public: {exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
