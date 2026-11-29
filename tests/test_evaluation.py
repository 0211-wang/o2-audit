"""Exercise the official evaluation command, score vectors and process isolation."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from src.evaluation import _run
from src.protocol import resolve_official_dir

PROJECT = Path(__file__).resolve().parents[1]


class PluginRunnerTests(unittest.TestCase):
    def test_worker_rejects_mislabeled_report_and_accepts_registered_plugin(self):
        with tempfile.TemporaryDirectory() as temporary:
            registry = Path(temporary).resolve()
            manifest = dict(plugin_id="probe", plugin_version="1", input_schema_version="1.3.1",
                            entrypoint="probe:evaluate")
            (registry / "probe.json").write_text(json.dumps(manifest), encoding="utf-8")
            (registry / "probe.py").write_text(
                "def evaluate(inputs, outputs, references, context):\n"
                "    return dict(plugin_id='probe', plugin_version=context['version'], input_schema_version='1.3.1',\n"
                "                metrics={'rows': len(outputs)}, diagnostics=[], errors=[])\n",
                encoding="utf-8",
            )
            def run(version):
                return _run("probe", registry, registry, [[], [{}], [], {"version": version}], 5, json.loads)
            self.assertEqual(run("wrong")["errors"][0]["code"], "plugin_invalid_output")
            report = run("1")
            self.assertEqual(report["errors"], [])
            self.assertEqual(report["metrics"]["rows"], 1)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.official = resolve_official_dir(os.environ.get("O2_OFFICIAL_DIR"))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.paths = [self.root / f"{name}.jsonl" for name in ("inputs", "outputs", "references")]
        self.report = self.root / "report.json"

    def write(self, path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def evaluate(self, *extra, plugins=("quality",), timeout=None):
        args = [sys.executable, "-B", str(PROJECT / "app.py"), "--official-dir", str(self.official), "evaluate"]
        for plugin_id in plugins:
            args.extend(["--plugin", plugin_id])
        for flag, path in zip(("--inputs", "--outputs", "--references"), self.paths, strict=True):
            args.extend([flag, str(path)])
        env = os.environ.copy()
        env.pop("PLUGIN_TIMEOUT_SECONDS", None)
        env["PYTHONIOENCODING"] = "utf-8"
        if timeout:
            env["PLUGIN_TIMEOUT_SECONDS"] = str(timeout)
        return subprocess.run(
            [*args, "--out", str(self.report), *map(str, extra)], cwd=self.root, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=45,
        )

    def vector(self):
        inputs, outputs, refs = [], [], []
        for i, label in enumerate(["pass"] * 5 + ["reject", "ambiguous"] + ["pass"] * 3):
            task = dict(audit_unit_id=f"unit{i}", sample_id=f"sample{i}", rule_id="B001",
                        rule_version="3.0" if i % 2 == 0 else "3.1",
                        review_date="2026-01-01", metadata={}, materials=[])
            identity = {key: task[key] for key in ("audit_unit_id", "rule_id", "rule_version")}
            refs.append(dict(identity, label=label, applicability="applicable"))
            outputs.append(dict(identity, execution_status="completed", label="pass" if i < 6 else "ambiguous",
                                applicability="applicable", reason_code="test", reason="Synthetic decision",
                                evidence=[], artifact_version="test", trace_id=f"trace{i}", latency_ms=1, cost_units=None))
            inputs.append(task)
        for path, rows in zip(self.paths, (inputs, outputs, refs), strict=True):
            self.write(path, rows)
        return outputs

    def passed_report(self, *extra):
        run = self.evaluate(*extra)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(self.report.read_text())
        self.assertFalse(report["errors"])
        return report

    def test_regular_vector_and_version_comparison(self):
        outputs = self.vector()
        previous = [row.copy() for row in outputs]
        previous[5]["label"] = "reject"
        previous[0]["rule_version"] = "3.1"
        baseline = self.root / "before.jsonl"
        self.write(baseline, previous)
        report = self.passed_report("--baseline-outputs", baseline)
        metrics = report["metrics"]
        self.assertEqual((metrics["accuracy"], metrics["machine_review_rate"], metrics["machine_accuracy"]),
                         (0.6, 0.6, 5 / 6))
        self.assertEqual(metrics["comparison"], {"fixed": 1, "new_error": 1, "unchanged": 8})
        by_id = {item["audit_unit_id"]: item for item in report["diagnostics"]}
        self.assertEqual(by_id["unit0"]["change"], "fixed")
        self.assertEqual(by_id["unit5"]["change"], "new_error")
        self.assertEqual(by_id["unit0"]["baseline_outcome"], "invalid")

    def test_iteration_gate_rejects_new_protected_error_and_accepts_repair_only_fix(self):
        outputs = self.vector()
        baseline = self.root / "baseline.jsonl"
        repair = self.root / "repair.jsonl"
        self.write(baseline, outputs)
        self.write(repair, [json.loads(self.paths[0].read_text().splitlines()[5])])
        outputs[5]["label"] = "reject"
        self.write(self.paths[1], outputs)
        extra = ("--baseline-outputs", baseline, "--repair-inputs", repair)
        run = self.evaluate(*extra, plugins=("iteration_gate",))
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["metrics"], {"comparison_inputs_valid": True, "promotion_eligible": True})
        self.report = self.root / "regression.json"
        outputs[0]["label"] = "reject"
        self.write(self.paths[1], outputs)
        run = self.evaluate(*extra, plugins=("iteration_gate",))
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(self.report.read_text())
        self.assertFalse(report["metrics"]["promotion_eligible"])
        self.assertEqual(report["diagnostics"][1]["new_error_ids"], ["unit0"])

    def test_invalid_rows_keep_the_frozen_denominator(self):
        rows = self.vector()
        rows[2]["rule_version"] = "wrong"
        rows[3]["label"] = "other"
        rows[4].update(execution_status="error", label=None, applicability=None, error_code="test_failure")
        rows[5].update(label="ambiguous", applicability="unknown")
        self.write(self.paths[1], [rows[1], *rows[1:], dict(rows[-1], audit_unit_id="extra")])
        metrics = self.passed_report()["metrics"]
        self.assertEqual([metrics[key] for key in ("all", "invalid", "missing", "error", "extraneous")],
                         [10, 3, 1, 1, 1])

    def test_empty_group_and_missing_predictions(self):
        self.vector()
        self.write(self.paths[1], [])
        m = self.passed_report()["metrics"]
        self.assertEqual((m["all"], m["missing"], m["accuracy"], m["machine_review_rate"]), (10, 10, 0, 0))
        self.assertIsNone(m["machine_accuracy"])
        self.report = self.root / "empty.json"
        for path in self.paths:
            self.write(path, [])
        report = self.passed_report()
        self.assertEqual(report["metrics"]["all"], 0)
        for key in ("accuracy", "machine_review_rate", "quality"):
            self.assertIsNone(report["metrics"][key])
        self.assertIn({"code": "empty_evaluation_set"}, report["diagnostics"])

    def test_incomplete_references_cannot_shrink_the_denominator(self):
        self.vector()
        lines = self.paths[2].read_text().splitlines()
        self.paths[2].write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        run = self.evaluate()
        self.assertNotEqual(run.returncode, 0)
        report = json.loads(self.report.read_text())
        self.assertEqual(report["metrics"], {})
        self.assertIn("Each scheduled input", report["errors"][0]["detail"])

    def test_official_all_ambiguous_vector(self):
        public = self.official / "03_公开开发集"
        if not public.is_dir():
            self.skipTest("Set O2_OFFICIAL_DIR to run the public dev-set vector")
        self.paths[0] = public / "inputs/audit_inputs.jsonl"
        self.paths[2] = public / "references/audit_gold.jsonl"
        rows = [json.loads(line) for line in (public / "reference_predictions.jsonl").read_text(encoding="utf-8").splitlines()]
        for row in rows:
            row.update(label="ambiguous", applicability="applicable", reason_code="model_review")
        self.write(self.paths[1], rows)
        m = self.passed_report()["metrics"]
        self.assertEqual((m["all"], m["correct"], m["invalid"], m["accuracy"]), (64, 12, 0, 0.1875))
        self.assertAlmostEqual(m["quality"], 0.13125, delta=1e-12)
        self.assertEqual(m["machine_review_rate"], 0)
        self.assertIsNone(m["machine_accuracy"])

    def test_failures_disabled_and_healthy_plugin_in_one_run(self):
        self.vector()
        registry = self.root / "plugins"
        shutil.copytree(PROJECT / "plugins", registry)
        marker = self.root / "disabled-was-called"
        module = registry / "probes.py"
        module.write_text(
            "import os, time\nfrom pathlib import Path\n"
            "def crash(*args): os._exit(7)\n"
            "def mutate(inputs, outputs, references, context): references.clear()\n"
            "def slow(*args): time.sleep(15)\n"
            "def malformed(*args): return {'metrics': {}}\n"
            f"def disabled(*args): Path({str(marker)!r}).touch()\n",
            encoding="utf-8",
        )
        probes = ("crash", "mutate", "slow", "malformed", "disabled")
        for name in probes:
            manifest = dict(plugin_id=name, plugin_version="test", input_schema_version="1.3.1",
                            entrypoint=f"probes:{name}", enabled=name != "disabled")
            (registry / f"{name}.json").write_text(json.dumps(manifest), encoding="utf-8")
        def digests():
            return [hashlib.sha256(path.read_bytes()).hexdigest() for path in self.paths]
        before = digests()
        run = self.evaluate("--plugin-dir", registry, plugins=(*probes, "quality"), timeout=2)
        self.assertEqual(run.returncode, 1, run.stderr)
        reports = json.loads(self.report.read_text())["reports"]
        self.assertEqual([r["plugin_id"] for r in reports], [*probes, "quality"])
        self.assertEqual([r["errors"][0]["code"] for r in reports[:4]],
                         ["plugin_failed", "plugin_input_mutated", "plugin_timeout", "plugin_invalid_output"])
        self.assertFalse(marker.exists())
        self.assertEqual(reports[4]["diagnostics"], [{"code": "plugin_disabled"}])
        self.assertFalse(reports[-1]["errors"])
        self.assertEqual(reports[-1]["metrics"]["correct"], 6)
        self.assertEqual(digests(), before)
