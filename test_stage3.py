"""Verify local RapidOCR on the four official R014 development images."""

import argparse
import os
import unittest
from pathlib import Path

from src.artifacts import material_reader
from src.evidence.ocr_extractor import extract
from src.pipeline import _adapter_result, _official_evidence
from src.protocol import Protocol


class PublicR014OcrTests(unittest.TestCase):
    official_dir = os.getenv("O2_OFFICIAL_DIR")

    def test_public_examples(self):
        if self.official_dir is None:
            self.skipTest("Set O2_OFFICIAL_DIR to verify the public originals")
        official = Path(self.official_dir).expanduser().resolve()
        protocol = Protocol(official)
        dev = official / "03_公开开发集"
        input_path = dev / "inputs" / "audit_inputs.jsonl"
        tasks = [row for row in protocol.read_rows(input_path, missing_ok=False) if row["rule_id"] == "R014"]
        references = protocol.read_rows(dev / "references" / "audit_gold.jsonl", missing_ok=False)
        gold = {row["audit_unit_id"]: row for row in references if row["rule_id"] == "R014"}
        self.assertEqual(len(tasks), 4)
        self.assertEqual({task["audit_unit_id"] for task in tasks}, set(gold))

        for task in tasks:
            uid = task["audit_unit_id"]
            reference = gold[uid]
            with self.subTest(case=reference["case_name"]):
                source = reference["evidence"][0]
                expected = source["visible_facts"][0]
                extracted = extract(task, material_reader(input_path, task, protocol))
                result = _adapter_result("extract", extracted, uid)
                (fact,) = result["facts"]
                self.assertEqual(fact["key"], "batch_number")
                self.assertEqual(fact["status"], "observed" if expected["readable"] else "unreadable")
                expected_value = expected["text"].partition("：")[2] if expected["readable"] else None
                self.assertEqual(fact["value"], expected_value)
                (evidence,) = _official_evidence(task, result, {"evidence_refs": fact["evidence_refs"]})
                self.assertEqual(evidence["material_id"], source["material_id"])
                self.assertEqual(evidence["page_index"], source["page_index"])
                if expected["readable"]:
                    self.assertIn(expected_value, evidence["fact"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-dir", type=Path, default=os.getenv("O2_OFFICIAL_DIR"))
    args = parser.parse_args()
    if args.official_dir is None:
        parser.error("Set O2_OFFICIAL_DIR or pass --official-dir")
    PublicR014OcrTests.official_dir = args.official_dir
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PublicR014OcrTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
