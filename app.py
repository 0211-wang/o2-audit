"""O2 official execution adapters."""

import argparse
import json
import os
import sys
import sqlite3
from collections import Counter
from pathlib import Path

from src.annotation import run_annotations
from src.artifacts import _JSON_LIMIT, _read_bytes, _rule_key, build, load_artifacts, rule_config
from src.batch import batch_build, batch_status
from src.dependencies import analyze_config_impact
from src.evaluation import DEFAULT_PLUGINS, evaluate_command
from src.iteration import iterate
from src.pipeline import AuditPipeline
from src.product import serve_command
from src.protocol import Protocol
from src.versions import resolve_artifacts, version_command


PROJECT_DIR = Path(__file__).resolve().parent


def _write_run(output, trace_path, predictions, traces):
    output.parent.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        with output.open("x", encoding="utf-8", newline="\n") as predictions_file:
            created.append(output)
            with trace_path.open("x", encoding="utf-8", newline="\n") as trace_file:
                created.append(trace_path)
                for stream, rows in ((predictions_file, predictions), (trace_file, traces)):
                    for row in rows:
                        stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    except (OSError, ValueError):
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _reject_overwrite(output, trace_path, artifacts):
    for path in (output, trace_path):
        if path.exists() or path.is_symlink():
            raise ValueError(f"Run output already exists: {path}")
        if path.resolve().is_relative_to(artifacts.resolve()):
            raise ValueError(f"Run output cannot be inside the artifact directory: {path}")


def _infer(args, protocol):
    output = args.out
    trace_path = output.with_name(output.name + ".trace.jsonl")
    _reject_overwrite(output, trace_path, args.artifacts)
    artifacts = load_artifacts(args.artifacts, protocol)
    contexts = protocol.read_rows(args.input, missing_ok=False)
    if not contexts:
        raise ValueError("Input JSONL contains no audit units")

    def usable_unit_id(context):
        return context.get("audit_unit_id") if isinstance(context, dict) else None

    unit_ids = (usable_unit_id(context) for context in contexts)
    duplicates = {uid for uid, count in Counter(uid for uid in unit_ids if isinstance(uid, str)).items() if count > 1}
    pipeline = AuditPipeline(protocol, PROJECT_DIR)
    predictions, traces = [], []
    unresolved = 0
    for index, context in enumerate(contexts, start=1):
        uid = usable_unit_id(context)
        issues = protocol.input_errors(context)
        if isinstance(uid, str) and uid in duplicates:
            issues.append("duplicate_input_id")
        artifact = None
        if not issues:
            artifact = artifacts.get((context["rule_id"], context["rule_version"]))
            if artifact is None:
                issues.append("artifact_not_found")
        if issues:
            traces.append(
                {
                    "input_record": index,
                    "audit_unit_id": uid if isinstance(uid, str) else None,
                    "execution_status": "unresolved",
                    "artifact_version": None,
                    "artifact_sha256": None,
                    "diagnostic": issues,
                }
            )
            unresolved += 1
            continue
        prediction, trace = pipeline.run_unit(args.input, context, artifact)
        predictions.append(prediction)
        traces.append(trace)
        if trace.get("failed_stage") == "adapters":
            unresolved += 1

    _write_run(output, trace_path, predictions, traces)
    errors = sum(row["execution_status"] == "error" for row in predictions)
    print(
        json.dumps(
            {"units": len(contexts), "predictions": len(predictions), "execution_errors": errors, "trace": str(trace_path)},
            ensure_ascii=False,
        )
    )
    if unresolved:
        print(f"{unresolved} unit(s) could not start. See {trace_path}.", file=sys.stderr)
    return int(bool(unresolved))


def _annotate(args, protocol):
    output = args.out
    trace_path = output.with_name(output.name + ".trace.jsonl")
    _reject_overwrite(output, trace_path, args.artifacts)
    artifacts = load_artifacts(args.artifacts, protocol)
    rows, traces = run_annotations(args.input, args.targets, artifacts, protocol, PROJECT_DIR)
    _write_run(output, trace_path, rows, traces)
    failures = len(traces) - len(rows)
    print(
        json.dumps(
            {"targets": len(traces), "annotations": len(rows), "execution_errors": failures, "trace": str(trace_path)},
            ensure_ascii=False,
        )
    )
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--official-dir",
        type=Path,
        default=None,
        help="Optional extracted official package root; defaults to O2_OFFICIAL_DIR or the bundled 1.3.1 protocol",
    )
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--official-dir",
        dest="_sub_official_dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Optional extracted official package root; defaults to O2_OFFICIAL_DIR or the bundled 1.3.1 protocol",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build", parents=[sub_common], help="Build versioned rule/config artifacts")
    for name in ("rules", "config", "out"):
        build_command.add_argument(f"--{name}", type=Path, required=True)
    infer_command = commands.add_parser("infer", parents=[sub_common], help="Run the A/B adapters and write official predictions")
    for name in ("input", "artifacts", "out"):
        infer_command.add_argument(f"--{name}", type=Path, required=True)
    annotate_command = commands.add_parser("annotate", parents=[sub_common], help="Extract annotation targets using the active rule artifacts")
    for name in ("input", "targets", "artifacts", "out"):
        annotate_command.add_argument(f"--{name}", type=Path, required=True)
    evaluate = commands.add_parser("evaluate", parents=[sub_common], help="Run registered evaluation plugins on a frozen input set")
    evaluate.add_argument("--plugin", action="append", required=True, help="Registered plugin ID (repeatable)")
    for name in ("inputs", "outputs", "references", "out"):
        evaluate.add_argument(f"--{name}", type=Path, required=True)
    evaluate.add_argument("--plugin-dir", type=Path, default=DEFAULT_PLUGINS)
    evaluate.add_argument("--artifacts", type=Path, help="Optional built artifact root or version store to verify artifact_version binding")
    evaluate.add_argument("--baseline-outputs", type=Path, help="Earlier predictions for the same tasks")
    evaluate.add_argument("--repair-inputs", type=Path, help="Public repair tasks within the evaluation batch")
    impact = commands.add_parser("impact", parents=[sub_common], help="Analyze transitive shared-capability and rule-parameter rebuild scope")
    for name in ("rules", "before-config", "after-config"):
        impact.add_argument(f"--{name}", type=Path, required=True)
    impact.add_argument("--out", type=Path, help="Optional JSON report path")
    iteration = commands.add_parser("iterate", parents=[sub_common], help="Build a separate candidate bound to teacher feedback")
    for name in ("base", "feedback", "input", "out"):
        iteration.add_argument(f"--{name}", type=Path, required=True)
    version = commands.add_parser("version", parents=[sub_common], help="Register, activate and roll back persistent artifact snapshots")
    version.add_argument("--store", type=Path, required=True)
    actions = version.add_subparsers(dest="action", required=True)
    register = actions.add_parser("register", parents=[sub_common])
    register.add_argument("--artifacts", type=Path, required=True)
    actions.add_parser("list", parents=[sub_common])
    for action in ("activate", "rollback"):
        select = actions.add_parser(action, parents=[sub_common])
        select.add_argument("--sha256", required=True)
        select.add_argument("--expected-active")
    batch = commands.add_parser("batch-build", parents=[sub_common], help="Build per-rule jobs with persistent retry and recovery")
    for name in ("rules", "config", "store", "out"):
        batch.add_argument(f"--{name}", type=Path, required=True)
    batch.add_argument("--limit", type=int, help="Process this many unfinished jobs, then checkpoint")
    batch.add_argument("--retry-failed", action="store_true")
    status = commands.add_parser("batch-status", parents=[sub_common], help="Inspect persistent batch jobs and attempts")
    status.add_argument("--store", type=Path, required=True)
    status.add_argument("--batch-id", required=True)
    status.add_argument("--status", choices=("pending", "running", "completed", "error"))
    serve = commands.add_parser("serve", parents=[sub_common], help="Start the local offline product Web UI and REST API")
    serve.add_argument("--workspace", type=Path, default=Path("runs/product-ui"))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--plugin-dir", type=Path, default=DEFAULT_PLUGINS)
    args = parser.parse_args()
    official_dir = getattr(args, "_sub_official_dir", None) or args.official_dir
    if official_dir is None and os.environ.get("O2_OFFICIAL_DIR"):
        official_dir = Path(os.environ["O2_OFFICIAL_DIR"])
    args.official_dir = official_dir

    try:
        if args.command == "serve":
            return serve_command(args)
        protocol = Protocol(args.official_dir)
        if args.command == "batch-build":
            if args.limit is not None and args.limit < 1:
                raise ValueError("--limit must be positive")
            report = batch_build(args, protocol)
            print(json.dumps({"batch_id": report["batch_id"], "total": report["total"],
                              "counts": report["counts"], "import_errors": report["import_errors"],
                              "complete": report["complete"], "run": report["run"]}, ensure_ascii=False))
            return int(bool(report["import_errors"]) or bool(report["counts"].get("error")))
        if args.command == "batch-status":
            print(json.dumps(batch_status(args), ensure_ascii=False))
            return 0
        if args.command == "impact":
            rule_pairs = []
            seen_pairs = set()
            for row in protocol.read_rows(args.rules, missing_ok=False):
                pair = _rule_key(row)
                if pair in seen_pairs:
                    raise ValueError(f"Duplicate rule: {pair[0]}@{pair[1]}")
                seen_pairs.add(pair)
                rule_pairs.append(pair)
            before_cfg = protocol.strict_loads(_read_bytes(args.before_config, limit=_JSON_LIMIT).decode("utf-8"))
            after_cfg = protocol.strict_loads(_read_bytes(args.after_config, limit=_JSON_LIMIT).decode("utf-8"))
            impact_report = analyze_config_impact(
                sorted(rule_pairs),
                before_cfg,
                after_cfg,
                effective_config_fn=rule_config,
            )
            encoded_impact = json.dumps(impact_report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            if args.out is not None:
                if args.out.exists() or args.out.is_symlink():
                    raise ValueError(f"Impact output already exists: {args.out}")
                args.out.parent.mkdir(parents=True, exist_ok=True)
                with args.out.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(encoded_impact)
            print(encoded_impact, end="")
            return 0
        if args.command in ("infer", "annotate"):
            args.artifacts = resolve_artifacts(args.artifacts, protocol)
        if args.command == "version":
            print(json.dumps(version_command(args, protocol), ensure_ascii=False))
            return 0
        if args.command == "build":
            build(args.rules, args.config, args.out, protocol)
            print(args.out / "artifact_manifest.json")
            return 0
        if args.command == "annotate":
            return _annotate(args, protocol)
        if args.command == "evaluate":
            return evaluate_command(args, protocol)
        if args.command == "iterate":
            report = iterate(args, protocol)
            print(json.dumps({"action": report["action"], "candidate": str(args.out)}, ensure_ascii=False))
            return 0
        return _infer(args, protocol)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"o2: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
