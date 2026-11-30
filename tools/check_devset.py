"""Run the official public development set end-to-end through our own chain.

The scoring rubric's quality term (Q) is measured on the official ``03_公开开发集``:
64 teaching units whose reference predictions are shipped alongside the gold
labels.  The gate's public-case tests already exercise the judge contracts on
those cases, but they never run the full three-stage chain (``build`` ->
``infer`` with real OCR -> official metric).  This checker does exactly that and
reports the numbers the rubric would use:

* combines the official advanced rules and both B001 versions into one rule set;
* builds artifacts from that rule set with ``config/team.json`` (real adapters);
* runs ``infer`` over ``03_公开开发集/inputs/audit_inputs.jsonl`` (real images);
* scores the predictions with the package's own ``metric_reference.py`` against
  ``references/audit_gold.jsonl``;
* compares label/applicability with the shipped ``reference_predictions.jsonl``.

Exit code is 0 only when every unit is correct (Q == 1.0) with no execution
errors, invalid or missing records.  Scratch files go to the system temp dir, or
to the git-ignored ``runs/.tmp`` when the shell's temp path is unusable; neither
the tracked repository nor the read-only package is modified.

Usage::

    O2_OFFICIAL_DIR=/path/to/package python -B tools/check_devset.py
    python -B tools/check_devset.py --official-dir /path/to/package --report /tmp/devset.json
"""

import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEV_DIR = pathlib.Path("03_公开开发集")
B001_FILES = ("基础规则B001_3.0.json", "基础规则B001_3.1.json")


def _run(args, **kwargs):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    kwargs.setdefault("cwd", str(REPO_ROOT))
    return subprocess.run(args, env=env, capture_output=True, text=True, encoding="utf-8", **kwargs)


def _checked(result, what):
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-8:]
        raise RuntimeError("%s failed (exit %s): %s" % (what, result.returncode, " | ".join(tail)))
    return result


def resolve_official(value):
    if value:
        return pathlib.Path(value).expanduser().resolve()
    env = os.environ.get("O2_OFFICIAL_DIR")
    if env:
        return pathlib.Path(env).expanduser().resolve()
    return None


def _combined_rules(official, target):
    rows = []
    advanced = official / "01_规则包" / "进阶规则60条.jsonl"
    for line in advanced.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    for name in B001_FILES:
        rows.append(json.loads((official / "01_规则包" / name).read_text(encoding="utf-8")))
    with target.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(rows)


def _load_map(path, key="audit_unit_id"):
    rows = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                row = json.loads(line)
                rows[row[key]] = row
    return rows


def run_check(official, config=None, report_path=None):
    """Run build -> infer -> official metric.  Returns the report dict."""
    dev = official / DEV_DIR
    inputs = dev / "inputs" / "audit_inputs.jsonl"
    gold = dev / "references" / "audit_gold.jsonl"
    reference = dev / "reference_predictions.jsonl"
    for path in (inputs, gold, reference, dev / "metric_reference.py"):
        if not path.exists():
            raise FileNotFoundError("Official dev-set file missing: %s" % path)

    config = pathlib.Path(config) if config else REPO_ROOT / "config" / "team.json"
    # Some harness shells export a mangled TEMP that Python cannot resolve; the
    # fallback lands in the current directory.  Keep scratch files under the
    # git-ignored runs/ tree instead of the repository root.
    base = pathlib.Path(tempfile.gettempdir())
    if not base.is_dir() or base.resolve() == REPO_ROOT:
        base = REPO_ROOT / "runs" / ".tmp"
        base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="o2-devset-", dir=base) as tmp:
        tmp = pathlib.Path(tmp)
        rules = tmp / "rules_all.jsonl"
        rule_count = _combined_rules(official, rules)
        build_dir = tmp / "build"
        _checked(
            _run([sys.executable, "-B", str(REPO_ROOT / "app.py"), "build",
                  "--rules", str(rules), "--config", str(config), "--out", str(build_dir)], timeout=180),
            "build",
        )
        predictions = tmp / "predictions.jsonl"
        infer = _checked(
            _run([sys.executable, "-B", str(REPO_ROOT / "app.py"), "infer",
                  "--input", str(inputs), "--artifacts", str(build_dir), "--out", str(predictions)], timeout=1800),
            "infer",
        )
        metric = _checked(
            _run([sys.executable, "-B", str(dev / "metric_reference.py"),
                  "--inputs", str(inputs), "--references", str(gold), "--predictions", str(predictions)], timeout=300),
            "metric",
        )
        report = json.loads(metric.stdout)
        report["units"] = report.get("all")
        report["rules"] = rule_count
        try:
            summary = json.loads((infer.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            summary = {}
        report["infer_units"] = summary.get("units")
        report["infer_execution_errors"] = summary.get("execution_errors")
        ours = _load_map(predictions)
        ref = _load_map(reference)
        report["reference_label_diffs"] = sum(
            1 for uid, row in ours.items()
            if uid in ref and (row.get("label"), row.get("applicability")) != (ref[uid].get("label"), ref[uid].get("applicability"))
        )
        report["reference_diffs_detail"] = sorted(
            uid for uid, row in ours.items()
            if uid in ref and (row.get("label"), row.get("applicability")) != (ref[uid].get("label"), ref[uid].get("applicability"))
        )
        report["ok"] = bool(
            report.get("all")
            and report.get("all") == report.get("correct")
            and report.get("quality") == 1.0
            and report.get("error") == 0
            and report.get("invalid") == 0
            and report.get("missing") == 0
        )
        if report_path:
            pathlib.Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--official-dir", default=None, help="Extracted official package root (defaults to O2_OFFICIAL_DIR)")
    parser.add_argument("--config", default=None, help="Team config JSON (defaults to config/team.json)")
    parser.add_argument("--report", default=None, help="Optional path to write the full report JSON")
    args = parser.parse_args(argv)
    official = resolve_official(args.official_dir)
    if official is None or not (official / DEV_DIR / "inputs" / "audit_inputs.jsonl").exists():
        print(json.dumps({"ok": False, "error": "official package not found; pass --official-dir or set O2_OFFICIAL_DIR"}),
              file=sys.stderr)
        return 2
    report = run_check(official, config=args.config, report_path=args.report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
