"""End-to-end CLI checks using synthetic contract cases and the official validator."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


from src.protocol import resolve_official_dir

PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "contracts"


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.official_dir = resolve_official_dir(os.environ.get("O2_OFFICIAL_DIR"))
        cls.r014_cases = json.loads(
            (FIXTURES / "r014" / "cases.json").read_text(encoding="utf-8")
        )
        cls.state_cases = json.loads(
            (FIXTURES / "states.json").read_text(encoding="utf-8")
        )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.input_path = self.workspace / "input.jsonl"
        self.config_path = self.workspace / "config.json"
        self.rules_path = self.workspace / "rules.jsonl"
        self.artifacts = self.workspace / "artifacts"
        self.predictions = self.workspace / "predictions.jsonl"
        self.trace = self.workspace / "predictions.jsonl.trace.jsonl"
        self.config_path.write_text('{"mode":"mock"}\n', encoding="utf-8")
        write_jsonl(
            self.rules_path,
            [
                {"rule_id": "R014", "version": "3.0", "rule_text": "Synthetic R014 fixture."},
                {"rule_id": "B001", "version": "3.0", "rule_text": "Synthetic B001 state fixture."},
            ],
        )
        shutil.copytree(FIXTURES / "r014" / "assets", self.workspace / "assets")

    def run_cli(self, *args):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        pythonpath = [str(self.workspace), env.get("PYTHONPATH")]
        env["PYTHONPATH"] = os.pathsep.join(part for part in pythonpath if part)
        return subprocess.run(
            [sys.executable, "-B", str(PROJECT / "app.py"), *map(str, args)],
            cwd=self.workspace,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )

    def build(self):
        completed = self.run_cli(
            "--official-dir",
            self.official_dir,
            "build",
            "--rules",
            self.rules_path,
            "--config",
            self.config_path,
            "--out",
            self.artifacts,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        manifest = self.artifacts / "artifact_manifest.json"
        return json.loads(manifest.read_text(encoding="utf-8"))["entries"]

    def infer(self):
        return self.run_cli(
            "infer",
            "--input",
            self.input_path,
            "--artifacts",
            self.artifacts,
            "--out",
            self.predictions,
        )

    def assert_no_predictions(self):
        if self.predictions.exists():
            self.assertEqual(read_jsonl(self.predictions), [])

    def test_shared_mock_contract_and_fault_isolation(self):
        cases = self.r014_cases + self.state_cases
        write_jsonl(self.input_path, [case["context"] for case in cases])
        entries = self.build()
        by_rule = {(entry["rule_id"], entry["rule_version"]): entry for entry in entries}
        self.assertEqual(set(by_rule), {("R014", "3.0"), ("B001", "3.0")})
        for entry in entries:
            policy = self.artifacts / entry["path"]
            self.assertEqual(hashlib.sha256(policy.read_bytes()).hexdigest(), entry["sha256"])

        completed = self.infer()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        predictions = read_jsonl(self.predictions)
        traces = read_jsonl(self.trace)
        unit_ids = [case["context"]["audit_unit_id"] for case in cases]
        self.assertEqual([row["audit_unit_id"] for row in predictions], unit_ids)
        self.assertEqual([row["audit_unit_id"] for row in traces], unit_ids)
        self.assertEqual(len({row["trace_id"] for row in predictions}), len(cases))
        for case, prediction, trace in zip(cases, predictions, traces):
            with self.subTest(case=case["name"]):
                context = case["context"]
                for key, expected in case["expected"].items():
                    self.assertEqual(prediction[key], expected, key)
                self.assertEqual(prediction["rule_id"], context["rule_id"])
                self.assertEqual(prediction["rule_version"], context["rule_version"])
                entry = by_rule[(context["rule_id"], context["rule_version"])]
                self.assertEqual(prediction["artifact_version"], entry["artifact_version"])
                self.assertEqual(trace["artifact_sha256"], entry["sha256"])
                for key in ("trace_id", "artifact_version", "execution_status", "evidence"):
                    self.assertEqual(trace[key], prediction[key], key)
                source_pages = {
                    (material["material_id"], material["page_index"])
                    for material in context["materials"]
                }
                for evidence in prediction["evidence"]:
                    self.assertIn((evidence["material_id"], evidence["page_index"]), source_pages)

    def test_duplicate_json_key_rejects_the_batch(self):
        self.build()
        write_jsonl(self.input_path, [self.r014_cases[0]["context"]])
        with self.input_path.open("a", encoding="utf-8") as stream:
            stream.write('{"audit_unit_id":"first","audit_unit_id":"second"}\n')
        completed = self.infer()
        self.assertNotEqual(completed.returncode, 0)
        self.assert_no_predictions()

    def test_tampered_policy_rejects_inference(self):
        entries = self.build()
        entry = next(entry for entry in entries if entry["rule_id"] == "R014")
        with (self.artifacts / entry["path"]).open("ab") as stream:
            stream.write(b"\n")
        write_jsonl(self.input_path, [self.r014_cases[0]["context"]])
        completed = self.infer()
        self.assertNotEqual(completed.returncode, 0)
        self.assert_no_predictions()

    def test_unbound_rule_keeps_healthy_predictions_without_fabricating_version(self):
        self.build()
        healthy = self.r014_cases[0]["context"]
        unbound = dict(healthy, audit_unit_id="test_unbound_version", rule_version="9.9")
        write_jsonl(self.input_path, [unbound, healthy])
        completed = self.infer()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(
            [row["audit_unit_id"] for row in read_jsonl(self.predictions)],
            [healthy["audit_unit_id"]],
        )
        failed_trace = next(
            row for row in read_jsonl(self.trace) if row["audit_unit_id"] == unbound["audit_unit_id"]
        )
        self.assertIsNone(failed_trace["artifact_version"])
        self.assertIsNone(failed_trace["artifact_sha256"])

    def test_team_adapters_use_real_artifact_and_material_reader(self):
        (self.workspace / "test_team_adapters.py").write_text(
            textwrap.dedent(
                """
                def extract(context, read_material):
                    material = context["materials"][0]
                    assert read_material(material["material_id"]).startswith(bytes.fromhex("89504e47"))
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", facts=[], missing_materials=[],
                        conflicts=[], warnings=[], evidence=[dict(
                            evidence_id="e1", material_id=material["material_id"],
                            source="package_image", location="包装正面",
                            page=material["page_index"], evidence_text="合成材料",
                            bbox=None, confidence=None,
                        )],
                    )

                def judge(context, extracted, artifact):
                    assert extracted["evidence"][0]["evidence_id"] == "e1"
                    assert artifact["rule"]["rule_id"] == context["rule_id"]
                    assert artifact["rule"]["version"] == context["rule_version"]
                    assert artifact["rule"]["rule_text"] == "Synthetic R014 fixture."
                    assert artifact["config"]["mode"] == "team"
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", verdict="pass",
                        applicability="applicable", reason_code="synthetic_check",
                        reason="通过合成接入测试", evidence_refs=["e1"],
                        hit_rules=[], rule_results=[],
                    )
                """
            ),
            encoding="utf-8",
        )
        self.config_path.write_text(
            json.dumps({
                "mode": "team",
                "extractor": "test_team_adapters:extract",
                "judge": "test_team_adapters:judge",
            }),
            encoding="utf-8",
        )
        self.build()
        context = dict(self.r014_cases[0]["context"], audit_unit_id="test_team_context")
        write_jsonl(self.input_path, [context])
        completed = self.infer()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        (prediction,) = read_jsonl(self.predictions)
        self.assertEqual(prediction["audit_unit_id"], context["audit_unit_id"])
        self.assertEqual(prediction["execution_status"], "completed")
        self.assertEqual(prediction["reason_code"], "synthetic_check")
        self.assertEqual(prediction["evidence"], [{
            "material_id": context["materials"][0]["material_id"],
            "page_index": context["materials"][0]["page_index"],
            "fact": "合成材料",
        }])

    def test_missing_team_adapter_fails_without_mock_fallback(self):
        self.config_path.write_text(
            json.dumps({
                "mode": "team",
                "extractor": "nonexistent_o2_test_adapter:extract",
                "judge": "nonexistent_o2_test_adapter:judge",
            }),
            encoding="utf-8",
        )
        self.build()
        context = self.r014_cases[0]["context"]
        write_jsonl(self.input_path, [context])
        completed = self.infer()
        self.assertNotEqual(completed.returncode, 0)
        (prediction,) = read_jsonl(self.predictions)
        self.assertEqual(prediction["audit_unit_id"], context["audit_unit_id"])
        self.assertEqual(prediction["execution_status"], "error")
        self.assertIsNone(prediction["label"])

    def test_judge_evidence_items_strict_validation_and_trace(self):
        from src.pipeline import StageError, _judge_evidence_items

        material = self.r014_cases[0]["context"]["materials"][0]
        context = self.r014_cases[0]["context"]
        valid = [{
            "material_id": material["material_id"],
            "page_index": material["page_index"],
            "fact": "圆标：闭合空心圆",
            "bbox": [0.1, 0.2, 0.4, 0.5],
        }]
        accepted = _judge_evidence_items(context, valid, set())
        self.assertEqual(accepted, valid)

        # Reject boolean page_index even when True == 1
        bad_page = [{**valid[0], "page_index": True}]
        with self.assertRaises(StageError) as ctx_page:
            _judge_evidence_items(context, bad_page, set())
        self.assertEqual(ctx_page.exception.code, "judge_contract_invalid")
        self.assertEqual(ctx_page.exception.detail, "evidence_items[0].page_index")

        # Reject out-of-range or NaN bbox
        for bad_box in ([0.5, 0.2, 0.4, 0.5], [0.0, 0.0, float("nan"), 0.5], [0.0, 0.0, 1.2, 0.5], [0.1, 0.2]):
            with self.assertRaises(StageError) as ctx_box:
                _judge_evidence_items(context, [{**valid[0], "bbox": bad_box}], set())
            self.assertEqual(ctx_box.exception.code, "judge_contract_invalid")
            self.assertEqual(ctx_box.exception.detail, "evidence_items[0].bbox")

        # End-to-end: valid evidence_items merges into prediction.evidence and trace.judge_evidence_items
        (self.workspace / "test_judge_ev_adapters.py").write_text(
            textwrap.dedent(
                """
                def extract(context, read_material):
                    m = context["materials"][0]
                    read_material(m["material_id"])
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", facts=[], evidence=[],
                        missing_materials=[], conflicts=[], warnings=[],
                    )

                def judge(context, b_result, artifact):
                    m = context["materials"][0]
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", verdict="pass",
                        applicability="applicable", reason_code="hollow_circle_complete",
                        reason="图形检测通过", evidence_refs=[],
                        evidence_items=[dict(
                            material_id=m["material_id"], page_index=m["page_index"],
                            fact="圆标：闭合空心圆", bbox=[0.2, 0.2, 0.5, 0.5],
                        )],
                        hit_rules=[], rule_results=[],
                    )
                """
            ),
            encoding="utf-8",
        )
        self.config_path.write_text(
            json.dumps({
                "mode": "team",
                "extractor": "test_judge_ev_adapters:extract",
                "judge": "test_judge_ev_adapters:judge",
            }),
            encoding="utf-8",
        )
        self.build()
        context = dict(self.r014_cases[0]["context"], audit_unit_id="test_judge_ev_unit")
        write_jsonl(self.input_path, [context])
        completed = self.infer()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        (prediction,) = read_jsonl(self.predictions)
        (trace,) = read_jsonl(self.trace)
        self.assertEqual(prediction["execution_status"], "completed")
        self.assertEqual(len(prediction["evidence"]), 1)
        self.assertEqual(prediction["evidence"][0]["bbox"], [0.2, 0.2, 0.5, 0.5])
        self.assertEqual(trace["judge_evidence_items"], prediction["evidence"])

    def test_cache_key_binds_rule_version_and_material_bytes(self):
        """B-BUILD-03: cache key includes rule_version, artifact_sha256, and material SHA-256."""
        from src.artifacts import load_artifacts
        from src.pipeline import AuditPipeline
        from src.protocol import Protocol

        (self.workspace / "cache_probe_adapters.py").write_text(
            textwrap.dedent(
                """
                CALLS = []
                def extract(context, read_material):
                    m = context["materials"][0]
                    raw = read_material(m["material_id"])
                    CALLS.append((context["audit_unit_id"], context["rule_version"], len(raw)))
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", facts=[], objects=[], relations=[],
                        missing_materials=[], conflicts=[], warnings=[],
                        evidence=[dict(
                            evidence_id="ev1", material_id=m["material_id"],
                            source="package_image", location="正面", page=m["page_index"],
                            evidence_text="型号：EDU-753", bbox=[0.1, 0.1, 0.5, 0.3], confidence=0.95,
                        )],
                    )
                def judge(context, b_result, artifact):
                    threshold = artifact["config"]["rules"]["B001"]["thresholds_mm"][context["rule_version"]]
                    verdict = "pass" if threshold >= 100 else "reject"
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", verdict=verdict, applicability="applicable",
                        reason_code="threshold_check", reason=f"阈值 {threshold}mm",
                        evidence_refs=["ev1"], hit_rules=[], rule_results=[],
                    )
                """
            ),
            encoding="utf-8",
        )
        write_jsonl(
            self.rules_path,
            [
                {"rule_id": "B001", "version": "3.0", "rule_text": "B001 3.0 threshold 100mm."},
                {"rule_id": "B001", "version": "3.1", "rule_text": "B001 3.1 threshold 80mm."},
            ],
        )
        self.config_path.write_text(
            json.dumps({
                "mode": "team",
                "extractor": "cache_probe_adapters:extract",
                "judge": "cache_probe_adapters:judge",
                "rules": {"B001": {"thresholds_mm": {"3.0": 100, "3.1": 80}}},
            }),
            encoding="utf-8",
        )
        self.build()

        old_sys_path = list(sys.path)
        sys.path.insert(0, str(self.workspace))
        try:
            import importlib
            probe = importlib.import_module("cache_probe_adapters")
            protocol = Protocol(self.official_dir)
            artifacts = load_artifacts(self.artifacts, protocol)
            pipeline = AuditPipeline(protocol, PROJECT)

            base_ctx = dict(self.r014_cases[0]["context"], rule_id="B001", rule_version="3.0")
            pred_30_a, trace_30_a = pipeline.run_unit(self.input_path, dict(base_ctx, audit_unit_id="u_30_a"), artifacts[("B001", "3.0")])
            pred_30_b, trace_30_b = pipeline.run_unit(self.input_path, dict(base_ctx, audit_unit_id="u_30_b"), artifacts[("B001", "3.0")])
            self.assertFalse(trace_30_a["cache_hit"])
            self.assertTrue(trace_30_b["cache_hit"])
            self.assertEqual(trace_30_a["cache_key"], trace_30_b["cache_key"])
            self.assertEqual(len(probe.CALLS), 1)

            # Different rule_version (3.1) on the exact same image MUST NOT reuse 3.0's cached pass!
            ctx_31 = dict(base_ctx, audit_unit_id="u_31", rule_version="3.1")
            pred_31, trace_31 = pipeline.run_unit(self.input_path, ctx_31, artifacts[("B001", "3.1")])
            self.assertFalse(trace_31["cache_hit"])
            self.assertNotEqual(trace_31["cache_key"], trace_30_a["cache_key"])
            self.assertEqual(pred_30_a["label"], "pass")
            self.assertEqual(pred_31["label"], "reject")
            self.assertEqual(len(probe.CALLS), 2)

            # Mutating material image bytes on 3.0 MUST change cache_key and invalidate cache!
            mat_rel = base_ctx["materials"][0]["relative_path"]
            mat_file = self.workspace / mat_rel
            mat_file.write_bytes(mat_file.read_bytes() + b"\x00")
            _, trace_30_mutated = pipeline.run_unit(self.input_path, dict(base_ctx, audit_unit_id="u_30_c"), artifacts[("B001", "3.0")])
            self.assertFalse(trace_30_mutated["cache_hit"])
            self.assertNotEqual(trace_30_mutated["cache_key"], trace_30_a["cache_key"])
            self.assertEqual(len(probe.CALLS), 3)
        finally:
            sys.path[:] = old_sys_path


if __name__ == "__main__":
    unittest.main()
