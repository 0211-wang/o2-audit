"""Execute registered evaluation plugins in separate Python processes."""

import importlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path


SCHEMA = "1.3.1"
DEFAULT_PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def _report(plugin_id, version, *, error=None, detail=None):
    errors = [] if error is None else [{"code": error, "detail": detail}]
    return {
        "plugin_id": plugin_id, "plugin_version": version, "input_schema_version": SCHEMA,
        "metrics": {}, "diagnostics": [], "errors": errors,
    }


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _worker():
    payload = json.load(sys.stdin)
    sys.path[:0] = [payload["plugin_dir"], str(Path(__file__).resolve().parents[1]), payload["protocol_tools"]]
    manifest = payload["manifest"]
    plugin_id, version = manifest["plugin_id"], manifest["plugin_version"]
    args = payload["args"]
    before = _serialize(args)
    try:
        module, function = manifest["entrypoint"].split(":")
        with redirect_stdout(sys.stderr):
            evaluate = getattr(importlib.import_module(module), function)
            sys.path.insert(0, payload["protocol_tools"])
            report = evaluate(*args)
    except Exception as exc:
        report = _report(plugin_id, version, error="plugin_failed", detail=f"{type(exc).__name__}: {exc}")

    try:
        mutated = before != _serialize(args)
    except (TypeError, ValueError, RecursionError):
        mutated = True
    if mutated:
        report = _report(plugin_id, version, error="plugin_input_mutated")
    try:
        encoded = _serialize(report)
    except (TypeError, ValueError, RecursionError):
        encoded = _serialize(_report(plugin_id, version, error="plugin_invalid_output"))
    print(encoded)


def _run(plugin_id, directory, protocol_tools, arguments, timeout, strict_loads):
    version = "unknown"
    try:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", plugin_id):
            raise ValueError("Invalid plugin ID")
        manifest = strict_loads((directory / f"{plugin_id}.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("plugin_id") != plugin_id:
            raise ValueError("Manifest plugin_id mismatch")
        if not isinstance(manifest.get("plugin_version"), str) or not manifest["plugin_version"].strip():
            raise ValueError("Missing plugin_version")
        version = manifest["plugin_version"]
        if manifest.get("input_schema_version") != SCHEMA:
            raise ValueError("Unsupported input_schema_version")
        if type(manifest.get("enabled", True)) is not bool:
            raise ValueError("enabled must be a boolean")
        if not manifest.get("enabled", True):
            report = _report(plugin_id, version)
            report["diagnostics"].append({"code": "plugin_disabled"})
            return report
        entry = manifest.get("entrypoint")
        if not isinstance(entry, str) or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", entry):
            raise ValueError("Invalid plugin entrypoint")
    except (OSError, ValueError) as exc:
        return _report(plugin_id, version, error="plugin_manifest_error", detail=str(exc))

    payload = {
        "manifest": manifest, "protocol_tools": str(protocol_tools),
        "plugin_dir": str(directory), "args": arguments,
    }
    with tempfile.TemporaryDirectory(prefix="o2-evaluate-") as scratch:
        try:
            child = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve())],
                cwd=scratch, input=_serialize(payload), capture_output=True, encoding="utf-8",
                errors="replace", timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            return _report(plugin_id, version, error="plugin_timeout", detail=f"{timeout:g}s")
    if child.returncode:
        return _report(plugin_id, version, error="plugin_failed", detail=f"Process exit {child.returncode}")
    try:
        report = strict_loads(child.stdout)
        if not isinstance(report, dict):
            raise ValueError("Expected a JSON report object")
        expected = {"plugin_id": plugin_id, "plugin_version": version, "input_schema_version": SCHEMA}
        if any(report.get(key) != value for key, value in expected.items()):
            raise ValueError("Plugin report identity differs from its manifest")
        for key, kind in (("metrics", dict), ("diagnostics", list), ("errors", list)):
            if not isinstance(report.get(key), kind):
                raise ValueError(f"Invalid report field {key}")
        _serialize(report)  # Reject non-finite numbers, including numeric overflow.
        return report
    except (ValueError, RecursionError) as exc:
        return _report(plugin_id, version, error="plugin_invalid_output", detail=str(exc))


def evaluate_command(args, protocol):
    if args.out.exists() or args.out.is_symlink():
        raise ValueError(f"Evaluation output already exists: {args.out}")
    timeout = os.environ.get("PLUGIN_TIMEOUT_SECONDS")
    if timeout is not None:
        timeout = float(timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("PLUGIN_TIMEOUT_SECONDS must be positive and finite")
    inputs, outputs, references = [
        protocol.read_rows(path, missing_ok=False) for path in (args.inputs, args.outputs, args.references)
    ]
    context = {
        "schema_version": SCHEMA,
        "purpose": "evaluation",
        "inputs_dir": str(args.inputs.resolve().parent),
    }
    if getattr(args, "artifacts", None):
        from .artifacts import load_artifacts
        from .versions import resolve_artifacts

        resolved_artifacts = load_artifacts(resolve_artifacts(args.artifacts, protocol), protocol)
        context["artifact_versions"] = {
            f"{rid}@{ver}": item["artifact_version"]
            for (rid, ver), item in resolved_artifacts.items()
        }
    if args.baseline_outputs:
        context["baseline_outputs"] = protocol.read_rows(args.baseline_outputs, missing_ok=False)
    if args.repair_inputs:
        repair_tasks = protocol.read_rows(args.repair_inputs, missing_ok=False)
        if any(protocol.input_errors(task) for task in inputs + repair_tasks):
            raise ValueError("Repair comparison requires valid audit inputs")
        scheduled = {task["audit_unit_id"]: task for task in inputs}
        if any(task != scheduled.get(task.get("audit_unit_id")) for task in repair_tasks):
            raise ValueError("Repair tasks must belong to this frozen evaluation batch")
        context["repair_unit_ids"] = [task["audit_unit_id"] for task in repair_tasks]
    directory = args.plugin_dir.resolve()
    protocol_tools = protocol.tools_dir
    reports = [
        _run(plugin_id, directory, protocol_tools, [inputs, outputs, references, context], timeout, protocol.strict_loads)
        for plugin_id in args.plugin
    ]
    output = reports[0] if len(reports) == 1 else {"reports": reports}
    encoded = json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    stream = args.out.open("x", encoding="utf-8")
    try:
        with stream:
            stream.write(encoded)
    except OSError:
        args.out.unlink(missing_ok=True)
        raise
    print(args.out)
    return int(any(report["errors"] for report in reports))


if __name__ == "__main__":
    _worker()
