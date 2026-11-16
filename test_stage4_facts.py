"""Stage 4 prototype smoke checks against deterministic OCR text."""

import unittest
from unittest.mock import patch

from src.evidence.ocr_stage4 import OCRExtractor


class Stage4FactsTests(unittest.TestCase):
    def extract(self, texts):
        extractor = OCRExtractor()
        with patch.object(extractor, "_run_ocr", return_value=texts) as run_ocr:
            result = extractor.extract(
                "synthetic-label.jpg",
                evidence_id="ev_label",
                material_id="mat_label",
                page=3,
                unit_id="unit_label",
            )
        run_ocr.assert_called_once_with("synthetic-label.jpg")
        self.assertEqual(result["schema_version"], "team-0.2")
        self.assertEqual(result["unit_id"], "unit_label")
        self.assertEqual(result["execution_status"], "completed")
        return result

    def test_multifield_observations_have_evidence(self):
        texts = [
            "生产日期：2024-02-29",
            "批次号：20240229-007",
            "型号：AB12345",
            "材料编号：MAT-00042",
        ]
        result = self.extract(texts)
        self.assertEqual(
            {fact["key"]: (fact["status"], fact["value"]) for fact in result["facts"]},
            {
                "batch_number": ("observed", "20240229-007"),
                "model": ("observed", "AB12345"),
                "material_number": ("observed", "MAT-00042"),
                "date": ("observed", "2024-02-29"),
                "void_mark": ("observed", "false"),
            },
        )
        (evidence,) = result["evidence"]
        self.assertEqual(evidence["material_id"], "mat_label")
        self.assertEqual(evidence["page"], 3)
        self.assertEqual(evidence["evidence_text"], " ".join(texts))

    def test_empty_ocr_marks_batch_number_unreadable(self):
        result = self.extract([])
        (batch,) = result["facts"]
        self.assertEqual(batch["key"], "batch_number")
        self.assertEqual(batch["status"], "unreadable")
        self.assertIsNone(batch["value"])

    def test_void_marker_is_observed(self):
        result = self.extract(["VOID", "批次号：20320229-753", "Model: ABC12345"])
        (void_mark,) = [fact for fact in result["facts"] if fact["key"] == "void_mark"]
        self.assertEqual(void_mark["status"], "observed")
        self.assertEqual(void_mark["value"], "true")

    def test_each_fact_references_the_current_evidence(self):
        result = self.extract(["批次号：20320229-75"])
        (evidence,) = result["evidence"]
        self.assertEqual(evidence["evidence_id"], "ev_label")
        self.assertTrue(result["facts"])
        for fact in result["facts"]:
            with self.subTest(key=fact["key"]):
                self.assertEqual(fact["evidence_refs"], [evidence["evidence_id"]])


if __name__ == "__main__":
    unittest.main()
