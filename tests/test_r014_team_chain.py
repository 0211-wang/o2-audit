"""Offline check of the real A/B/C adapters using synthetic OCR observations."""

import json
import tempfile
import unittest
from functools import partial
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.evidence.ocr_extractor import extract
from src.pipeline import AuditPipeline


PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "contracts" / "r014"


class R014TeamChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if find_spec("team_a") is None:
            raise unittest.SkipTest("A adapter is not present in this checkout")
        import_module("team_a")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        cases = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
        self.context = cases[0]["context"]
        (self.material,) = self.context["materials"]
        relative = self.material["relative_path"]
        self.image = (FIXTURES / relative).read_bytes()
        (root / relative).parent.mkdir(parents=True)
        (root / relative).write_bytes(self.image)
        self.input_path = root / "audit_inputs.jsonl"
        self.input_path.write_text(json.dumps(self.context) + "\n", encoding="utf-8")
        self.artifact = {
            "artifact_version": "synthetic_r014",
            "sha256": "0" * 64,
            "path": "synthetic_policy.json",
            "rule": {"rule_id": "R014", "version": "3.0", "rule_text": "合成批次号夹具。"},
            "config": {
                "mode": "team",
                "extractor": "src.evidence.ocr_extractor:extract",
                "judge": "team_a:judge",
            },
        }

    def run_chain(self, ocr):
        relative = self.material["relative_path"]
        # Only the external protocol hooks are stubbed. No official validation is run.
        hooks = SimpleNamespace(
            safe_relative=Mock(side_effect=lambda candidate: candidate == relative),
            prediction_errors=Mock(return_value=[]),
        )
        pipeline = AuditPipeline(hooks, PROJECT)
        with patch("src.evidence.ocr_extractor.extract", partial(extract, ocr=ocr)):
            prediction, trace = pipeline.run_unit(self.input_path, self.context, self.artifact)
        hooks.safe_relative.assert_called_once_with(relative)
        hooks.prediction_errors.assert_called_with(
            prediction, self.context, self.artifact["artifact_version"]
        )
        ocr.assert_called_once_with(self.image)
        self.assertEqual(prediction["artifact_version"], self.artifact["artifact_version"])
        self.assertEqual(trace["trace_id"], prediction["trace_id"])
        self.assertEqual(trace["evidence"], prediction["evidence"])
        return prediction, trace

    def test_r014_text_and_unreadable_produce_mapped_predictions(self):
        cases = (
            ("20240229-007", "pass", "batch_number_valid"),
            ("20230229-007", "reject", "batch_number_invalid_date"),
            ("20240229-07", "reject", "batch_number_invalid_format"),
            (None, "ambiguous", "batch_number_unreadable"),
        )
        for value, label, reason_code in cases:
            with self.subTest(value=value):
                lines = None
                if value is not None:
                    polygon = [[0, 0], [1, 0], [1, 1], [0, 1]]
                    lines = [[polygon, f"批次号：{value}", 0.95]]
                prediction, _ = self.run_chain(Mock(return_value=(lines, None)))
                self.assertEqual(prediction["execution_status"], "completed")
                self.assertEqual(prediction["label"], label)
                self.assertEqual(prediction["applicability"], "applicable")
                self.assertEqual(prediction["reason_code"], reason_code)
                (evidence,) = prediction["evidence"]
                self.assertEqual(evidence["material_id"], self.material["material_id"])
                self.assertEqual(evidence["page_index"], self.material["page_index"])
                if value is None:
                    self.assertTrue(evidence["fact"].strip())
                    self.assertNotIn("bbox", evidence)
                else:
                    self.assertEqual(evidence["fact"], f"批次号：{value}")
                    self.assertEqual(evidence["bbox"], [0.0, 0.0, 1.0, 1.0])

    def test_ocr_failure_is_mapped_to_execution_error(self):
        prediction, trace = self.run_chain(Mock(side_effect=RuntimeError("synthetic OCR error")))
        self.assertEqual(prediction["execution_status"], "error")
        self.assertIsNone(prediction["label"])
        self.assertIsNone(prediction["applicability"])
        self.assertEqual(prediction["error_code"], "ocr_failed")
        self.assertEqual(prediction["evidence"], [])
        self.assertEqual(trace["failed_stage"], "extract")
