"""B-to-C contract regressions built on local synthetic images and recognized text."""

import json
import os
import tempfile
import unittest
from copy import deepcopy
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from src.artifacts import material_reader
from src.evidence.ocr_extractor import extract
from src.pipeline import AuditPipeline, StageError, _adapter_result, _official_evidence
from src.protocol import Protocol


PROJECT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = PROJECT / "tests" / "fixtures" / "contracts" / "r014"
MALFORMED_BATCH = "２０２４０２２９／００７"


def ocr_line(text):
    return [[[0, 0], [1, 0], [1, 1], [0, 1]], text, 0.95]


class R014ContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        input_root = Path(temporary.name).resolve()
        self.input_path = input_root / "audit_inputs.jsonl"
        self.case = json.loads((FIXTURE_DIR / "cases.json").read_text(encoding="utf-8"))[0]
        self.context = deepcopy(self.case["context"])
        self.material = self.context["materials"][0]
        self.material["page_index"] = 3
        self.material_path = input_root / self.material["relative_path"]
        self.material_path.parent.mkdir()
        self.png = (FIXTURE_DIR / self.material["relative_path"]).read_bytes()
        self.material_path.write_bytes(self.png)
        self.context["materials"].insert(0, {
            "material_id": "synthetic_certificate",
            "role": "certificate_pages",
            "relative_path": "assets/unneeded.png",
            "media_type": "image/png",
            "page_index": 1,
        })
        self.write_context()
        self.path_check = Mock(return_value=True)
        self.reader = material_reader(self.input_path, self.context, Mock(safe_relative=self.path_check))

    def write_context(self):
        self.input_path.write_text(json.dumps(self.context) + "\n", encoding="utf-8")

    def judge(self, context, extracted, artifact):
        (fact,) = extracted["facts"]
        observed = fact["status"] == "observed"
        return dict(
            self.case["a_result"],
            unit_id=context["audit_unit_id"],
            verdict="pass" if observed else "ambiguous",
            evidence_refs=fact["evidence_refs"],
        )

    def test_observed_and_unreadable_evidence_round_trip(self):
        unit_id = self.context["audit_unit_id"]
        unrelated_line = ocr_line("生产日期：20320229-753")
        scenarios = (
            ("leading_zero", [ocr_line("批次号：20240229-007")], "20240229-007"),
            ("malformed", [unrelated_line, ocr_line(f"批次号：{MALFORMED_BATCH}")], MALFORMED_BATCH),
            ("empty_scan", None, None),
            ("wrong_field", [unrelated_line], None),
        )
        for name, ocr_lines, value in scenarios:
            with self.subTest(scenario=name):
                self.path_check.reset_mock()
                ocr = Mock(return_value=(ocr_lines, None))
                extracted = _adapter_result(
                    "extract", extract(self.context, self.reader, ocr=ocr), unit_id
                )
                self.path_check.assert_called_once_with(self.material["relative_path"])
                ocr.assert_called_once_with(self.png)
                (fact,) = extracted["facts"]
                (source,) = extracted["evidence"]
                self.assertEqual(fact["key"], "batch_number")
                self.assertEqual(fact["status"], "observed" if value is not None else "unreadable")
                self.assertEqual(fact["value"], value)
                self.assertEqual(fact["evidence_refs"], [source["evidence_id"]])
                self.assertEqual(source["source"], "package_image")
                self.assertEqual(source["material_id"], self.material["material_id"])
                self.assertEqual(source["page"], self.material["page_index"])
                self.assertTrue(source["evidence_text"].strip())

                expected_evidence = {
                    "material_id": self.material["material_id"],
                    "page_index": self.material["page_index"],
                    "fact": source["evidence_text"],
                }
                if value is None:
                    self.assertIsNone(source["bbox"])
                else:
                    expected_evidence["bbox"] = [0.0, 0.0, 1.0, 1.0]
                    self.assertEqual(source["bbox"], expected_evidence["bbox"])
                    self.assertEqual(source["confidence"], 0.95)
                    self.assertIn(value, source["evidence_text"])

                judged = _adapter_result("judge", self.judge(self.context, extracted, None), unit_id)
                self.assertEqual(_official_evidence(self.context, extracted, judged), [expected_evidence])

    def assert_extract_error(self, result, code):
        self.assertEqual(result["unit_id"], self.context["audit_unit_id"])
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], code)
        self.assertTrue(result["error_message"].strip())
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["evidence"], [])
        with self.assertRaises(StageError) as failure:
            _adapter_result("extract", result, self.context["audit_unit_id"])
        self.assertEqual(failure.exception.code, code)

    def test_unavailable_material_does_not_call_recognizer(self):
        self.material_path.unlink()
        ocr = Mock()
        self.assert_extract_error(
            extract(self.context, self.reader, ocr=ocr), "material_read_failed"
        )
        ocr.assert_not_called()

    def test_corrupt_png_does_not_call_recognizer(self):
        self.material_path.write_bytes(b"invalid image data")
        ocr = Mock()
        self.assert_extract_error(
            extract(self.context, self.reader, ocr=ocr), "corrupt_image"
        )
        ocr.assert_not_called()

    def test_truncated_jpeg_does_not_call_recognizer(self):
        encoded = BytesIO()
        Image.new("RGB", (16, 16), "#ff0441").save(encoded, "JPEG")
        truncated = encoded.getvalue()[:-10]
        with Image.open(BytesIO(truncated)) as image:
            self.assertEqual(image.size, (16, 16))
            with self.assertRaises(OSError):
                image.load()
        self.material.update(media_type="image/jpeg", relative_path="assets/truncated.jpg")
        (self.input_path.parent / self.material["relative_path"]).write_bytes(truncated)
        self.write_context()
        ocr = Mock()
        reader = material_reader(self.input_path, self.context, Mock(safe_relative=self.path_check))
        self.assert_extract_error(
            extract(self.context, reader, ocr=ocr), "corrupt_image"
        )
        ocr.assert_not_called()

    def test_ocr_exception_reports_explicit_execution_error(self):
        ocr = Mock(side_effect=RuntimeError("synthetic OCR failure"))
        self.assert_extract_error(extract(self.context, self.reader, ocr=ocr), "ocr_failed")
        ocr.assert_called_once_with(self.png)

    def test_audit_pipeline_with_official_protocol_if_available(self):
        official_dir = os.getenv("O2_OFFICIAL_DIR")
        if not official_dir:
            self.skipTest("The optional CLI protocol test needs O2_OFFICIAL_DIR")
        protocol = Protocol(Path(official_dir).expanduser().resolve())
        pipeline = AuditPipeline(protocol, PROJECT)
        artifact = {
            "artifact_version": "synthetic_contract_test",
            "sha256": "0" * 64,
            "path": "synthetic_policy.json",
            "config": {"mode": "team"},
        }
        self.assertEqual(protocol.input_errors(self.context), [])
        ocr = Mock(return_value=([ocr_line("批次号：20240229-007")], None))
        adapters = (partial(extract, ocr=ocr), self.judge)
        with patch.object(pipeline, "_adapters", return_value=adapters):
            prediction, trace = pipeline.run_unit(self.input_path, self.context, artifact)
        ocr.assert_called_once_with(self.png)
        self.assertEqual(prediction["execution_status"], "completed")
        self.assertEqual(prediction["label"], "pass")
        self.assertEqual(prediction["artifact_version"], artifact["artifact_version"])
        self.assertEqual(trace["trace_id"], prediction["trace_id"])
        self.assertEqual(trace["evidence"], prediction["evidence"])
        self.assertEqual(protocol.prediction_errors(prediction, self.context, artifact["artifact_version"]), [])
