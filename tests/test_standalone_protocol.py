"""Verify the five official commands run standalone without O2_OFFICIAL_DIR."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from src.protocol import DEFAULT_OFFICIAL_DIR, Protocol


PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "contracts" / "r014"
OFFICIAL_HASH_VECTOR = "bcb026addbbf331ea2a1773165296633951bf79d37f3ee90da16324668765f8c"


class StandaloneProtocolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def run_cli(self, *args, extra_pythonpath=None):
        env = os.environ.copy()
        env.pop("O2_OFFICIAL_DIR", None)
        env["PYTHONIOENCODING"] = "utf-8"
        if extra_pythonpath:
            existing = env.get("PYTHONPATH")
            env["PYTHONPATH"] = os.pathsep.join(p for p in (str(extra_pythonpath), existing) if p)
        return subprocess.run(
            [sys.executable, "-B", str(PROJECT / "app.py"), *map(str, args)],
            cwd=self.root,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=45,
            check=False,
        )

    def test_bundled_artifact_hash_matches_official_vector(self):
        fixture = self.root / "hash_fixture"
        (fixture / "中文").mkdir(parents=True)
        (fixture / "a.txt").write_bytes(b"a\n")
        (fixture / "中文" / "b.txt").write_bytes(b"b")
        protocol = Protocol()
        self.assertEqual(protocol.official_dir, DEFAULT_OFFICIAL_DIR)
        self.assertEqual(protocol.path_digest(fixture), OFFICIAL_HASH_VECTOR)

    def test_five_official_commands_work_without_o2_official_dir(self):
        cases = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
        task = cases[0]["context"]
        material = task["materials"][0]
        shutil.copytree(FIXTURES / "assets", self.root / "assets")
        inputs_path = self.root / "inputs.jsonl"
        inputs_path.write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")

        rules_path = self.root / "rules.jsonl"
        rules_path.write_text(
            json.dumps({"rule_id": "R014", "version": "3.0", "rule_text": "Synthetic R014."}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (self.root / "standalone_adapters.py").write_text(
            "def extract(context, read_material):\n"
            "    m = context['materials'][0]\n"
            "    read_material(m['material_id'])\n"
            "    return dict(schema_version='team-0.2', unit_id=context['audit_unit_id'], execution_status='completed',\n"
            "                facts=[], evidence=[dict(evidence_id='ev1', material_id=m['material_id'], page=m['page_index'],\n"
            "                evidence_text='批次号：20240229-007')], missing_materials=[], conflicts=[], warnings=[])\n"
            "def judge(context, b_result, artifact):\n"
            "    return dict(schema_version='team-0.2', unit_id=context['audit_unit_id'], execution_status='completed',\n"
            "                verdict='pass', applicability='applicable', reason_code='ok', reason='Valid batch.',\n"
            "                evidence_refs=['ev1'], hit_rules=[], rule_results=[])\n"
            "def annotate(context, target, read_material):\n"
            "    read_material(target['material_id'])\n"
            "    return dict(value='批次号：20240229-007', status='value', bbox=[0.1, 0.2, 0.7, 0.4])\n",
            encoding="utf-8",
        )
        config_path = self.root / "config.json"
        config_path.write_text(
            json.dumps({
                "mode": "team",
                "extractor": "standalone_adapters:extract",
                "judge": "standalone_adapters:judge",
                "annotator": "standalone_adapters:annotate",
            }),
            encoding="utf-8",
        )

        # 1. build (no --official-dir, no O2_OFFICIAL_DIR)
        artifacts = self.root / "artifacts"
        built = self.run_cli("build", "--rules", rules_path, "--config", config_path, "--out", artifacts)
        self.assertEqual(built.returncode, 0, built.stderr)

        # 2. infer
        predictions = self.root / "predictions.jsonl"
        inferred = self.run_cli(
            "infer", "--input", inputs_path, "--artifacts", artifacts, "--out", predictions,
            extra_pythonpath=self.root,
        )
        self.assertEqual(inferred.returncode, 0, inferred.stderr)
        pred_row = json.loads(predictions.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((pred_row["execution_status"], pred_row["label"]), ("completed", "pass"))

        # 3. annotate
        targets_path = self.root / "targets.jsonl"
        targets_path.write_text(
            json.dumps({
                "annotation_id": "ann_1",
                "audit_unit_id": task["audit_unit_id"],
                "material_id": material["material_id"],
                "page_index": material["page_index"],
                "target": "提取批次号完整行",
                "value_type": "string_or_null",
                "normalization": "unicode_nfkc_strip",
                "bbox_format": "normalized_xyxy",
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        annotations = self.root / "annotations.jsonl"
        annotated = self.run_cli(
            "annotate", "--input", inputs_path, "--targets", targets_path, "--artifacts", artifacts,
            "--out", annotations, extra_pythonpath=self.root,
        )
        self.assertEqual(annotated.returncode, 0, annotated.stderr)
        ann_row = json.loads(annotations.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((ann_row["status"], ann_row["label"]), ("value", "pass"))

        # 4. iterate
        base_sha = Protocol().path_digest(artifacts)
        feedback_path = self.root / "feedback.json"
        feedback_path.write_text(
            json.dumps({
                "schema_version": "1.3.1",
                "feedback_id": "fb_standalone",
                "base_artifact_sha256": base_sha,
                "items": [{
                    "packet_id": "pkt_1",
                    "audit_unit_id": task["audit_unit_id"],
                    "teacher_proposal": "No change needed.",
                    "teacher_source": "synthetic",
                }],
            }),
            encoding="utf-8",
        )
        candidate = self.root / "candidate"
        iterated = self.run_cli(
            "iterate", "--base", artifacts, "--feedback", feedback_path, "--input", inputs_path, "--out", candidate,
        )
        self.assertEqual(iterated.returncode, 0, iterated.stderr)
        self.assertEqual(json.loads((candidate / "iteration_report.json").read_text())["action"], "no_change")

        # 5. evaluate (verifies inputs_dir in context as well as quality plugin)
        refs_path = self.root / "references.jsonl"
        refs_path.write_text(
            json.dumps({
                "audit_unit_id": task["audit_unit_id"],
                "rule_id": "R014",
                "rule_version": "3.0",
                "label": "pass",
                "applicability": "applicable",
            }) + "\n",
            encoding="utf-8",
        )
        report_path = self.root / "report.json"
        evaluated = self.run_cli(
            "evaluate", "--plugin", "quality", "--inputs", inputs_path, "--outputs", predictions,
            "--references", refs_path, "--out", report_path,
        )
        self.assertEqual(evaluated.returncode, 0, evaluated.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["metrics"]["accuracy"], 1.0)

        # Verify context exposes read-only inputs_dir for evidence plugins
        probe_dir = self.root / "probe_plugins"
        probe_dir.mkdir()
        (probe_dir / "ctx_probe.json").write_text(json.dumps({
            "plugin_id": "ctx_probe", "plugin_version": "1.0.0",
            "input_schema_version": "1.3.1", "entrypoint": "ctx_probe:evaluate",
        }), encoding="utf-8")
        (probe_dir / "ctx_probe.py").write_text(
            "def evaluate(inputs, outputs, references, context):\n"
            "    return {'plugin_id': 'ctx_probe', 'plugin_version': '1.0.0', 'input_schema_version': '1.3.1',\n"
            "            'metrics': {'has_inputs_dir': bool(context.get('inputs_dir'))},\n"
            "            'diagnostics': [{'inputs_dir': context.get('inputs_dir')}], 'errors': []}\n",
            encoding="utf-8",
        )
        probe_out = self.root / "probe.json"
        probed = self.run_cli(
            "evaluate", "--plugin", "ctx_probe", "--plugin-dir", probe_dir,
            "--inputs", inputs_path, "--outputs", predictions, "--references", refs_path, "--out", probe_out,
        )
        self.assertEqual(probed.returncode, 0, probed.stderr)
        probe_report = json.loads(probe_out.read_text(encoding="utf-8"))
        self.assertTrue(probe_report["metrics"]["has_inputs_dir"])
        self.assertEqual(probe_report["diagnostics"][0]["inputs_dir"], str(self.root))

    @unittest.skipIf(os.name == "nt", "POSIX shell entrypoint")
    def test_run_sh_help(self):
        env = dict(os.environ, PYTHON=sys.executable)
        env.pop("O2_OFFICIAL_DIR", None)
        completed = subprocess.run(
            [str(PROJECT / "run.sh"), "--help"],
            cwd=self.root,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("build", completed.stdout)

    def test_check_env_reports_core_and_61_handlers(self):
        completed = subprocess.run(
            [sys.executable, "-B", str(PROJECT / "tools" / "check_env.py")],
            cwd=PROJECT,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertTrue(report["ok"])
        self.assertTrue(report["core"]["bundled_protocol_hash_ok"])
        self.assertTrue(report["rules"]["all_61_handlers"])
        self.assertEqual(report["rules"]["handler_count"], 61)
        self.assertEqual(report["rules"]["sop_files"], 62)
        for slot in ("extractor", "judge", "annotator", "iteration_decider"):
            self.assertTrue(report["config_adapters"][slot])

    def test_check_env_rejects_incomplete_team_config(self):
        from tools.check_env import check_environment

        incomplete = self.root / "incomplete_team.json"
        incomplete.write_text(
            json.dumps(
                {
                    "mode": "team",
                    "extractor": "src.evidence.ocr_full:extract",
                    "judge": "team_a:judge",
                    "annotator": "src.evidence.annotate_extractor:annotate",
                }
            ),
            encoding="utf-8",
        )
        report = check_environment(require_ocr=False, config_path=incomplete)
        self.assertFalse(report["ok"])
        self.assertTrue(any("incomplete_team_config" in err for err in report["errors"]), report)

    def test_trailing_official_dir_flag_accepted_on_subcommands(self):
        bundled = PROJECT / "src" / "official_protocol"
        cases = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
        task = cases[0]["context"]
        shutil.copytree(FIXTURES / "assets", self.root / "assets")
        inputs_path = self.root / "inputs.jsonl"
        inputs_path.write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
        rules_path = self.root / "rules.jsonl"
        rules_path.write_text(
            json.dumps({"rule_id": "R014", "version": "3.0", "rule_text": "Synthetic R014."}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        config_path = self.root / "mock_config.json"
        config_path.write_text(json.dumps({"mode": "mock"}), encoding="utf-8")
        artifacts_dir = self.root / "trailing_artifacts"
        predictions_path = self.root / "trailing_predictions.jsonl"
        build_run = self.run_cli(
            "build",
            "--rules",
            str(rules_path),
            "--config",
            str(config_path),
            "--out",
            str(artifacts_dir),
            "--official-dir",
            str(bundled),
        )
        self.assertEqual(build_run.returncode, 0, build_run.stderr)
        infer_run = self.run_cli(
            "infer",
            "--input",
            str(inputs_path),
            "--artifacts",
            str(artifacts_dir),
            "--out",
            str(predictions_path),
            "--official-dir",
            str(bundled),
        )
        self.assertEqual(infer_run.returncode, 0, infer_run.stderr)
        self.assertTrue(predictions_path.is_file())

    def test_product_store_connect_closes_sqlite_handle(self):
        import sqlite3
        from src.product.store import ProductStore

        store = ProductStore(self.root / "ws_close_check")
        with store._connect() as conn:
            row = conn.execute("SELECT 1").fetchone()
            self.assertEqual(row[0], 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
