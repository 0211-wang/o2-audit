# -*- coding: utf-8 -*-
"""Cross-team integration: B's full extractor output must

1. survive C's B001 contract validation (``src.pipeline._check_b001_extract``);
2. be consumed by A's judge without hitting ``b001_same_label_unknown``.

Everything runs offline on synthetic OCR lines.
"""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from src.pipeline import _check_b001_extract
from src.evidence.ocr_full import extract as extract_full

PROJECT = Path(__file__).resolve().parents[1]
PNG_BYTES = (PROJECT / "tests" / "fixtures" / "contracts" / "r014" / "assets" / "placeholder.png").read_bytes()

import team_a  # noqa: E402  (repo root module, A's judge)


def line(text, box=((0, 0), (1, 0), (1, 1), (0, 1)), score=0.95):
    return [list(box), text, score]


def material(material_id, role, page=1):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": page,
    }


def b001_context():
    return {
        "audit_unit_id": "unit_b001_full",
        "sample_id": "sample_b001_full",
        "rule_id": "B001",
        "rule_version": "3.0",
        "review_date": "2029-03-01",
        "metadata": {
            "market": "Q",
            "category": "桌面灯",
            "power_mode": "可充电",
            "declared_model": "EDU-753",
            "package_longest_edge_mm": 150,
        },
        "materials": [
            material("pkg_photo", "package_photos"),
            material("cert_page", "certificate_pages"),
        ],
    }


PACKAGE_LINES = [
    line("型号：EDU-753"),
    line("材料编号：QLAB-184207"),
    line("外包装标签"),
]

CERTIFICATE_LINES = [
    line("材料编号：QLAB-184207"),
    line("覆盖型号：EDU-753"),
    line("有效起始日：2025-01-01"),
    line("有效截止日：2027-12-31"),
]


def b001_artifact():
    return {
        "artifact_version": "synthetic_full_b001",
        "sha256": "0" * 64,
        "path": "synthetic_policy.json",
        "rule": {"rule_id": "B001", "version": "3.0", "rule_text": "B001 规则原文"},
        "config": {"mode": "team", "extractor": "src.evidence.ocr_full:extract", "judge": "team_a:judge"},
    }


class B001FullChainTests(unittest.TestCase):
    """B(ocr_full) -> C(pipeline validation) -> A(judge) end to end."""

    def setUp(self):
        self.context = b001_context()
        ocr = Mock(side_effect=[
            (deepcopy(PACKAGE_LINES), None),
            (deepcopy(CERTIFICATE_LINES), None),
        ])
        self.extracted = extract_full(
            deepcopy(self.context), Mock(return_value=PNG_BYTES), ocr=ocr
        )

    def test_output_passes_c_b001_contract(self):
        _check_b001_extract(self.context, self.extracted)

    def test_facts_carry_emitted_object_ids(self):
        object_ids = {obj["object_id"] for obj in self.extracted["objects"]}
        self.assertTrue(object_ids)
        for fact in self.extracted["facts"]:
            if fact.get("object_id") is not None:
                self.assertIn(fact["object_id"], object_ids)

    def test_label_on_carrier_relation_is_well_formed(self):
        relations = self.extracted["relations"]
        self.assertTrue(relations)
        kinds = {obj["object_id"]: obj["kind"] for obj in self.extracted["objects"]}
        for relation in relations:
            self.assertEqual(relation["kind"], "label_on_carrier")
            self.assertEqual(kinds[relation["from_object_id"]], "label")
            self.assertIn(kinds[relation["to_object_id"]], ("package", "tag"))

    def test_certificate_vocabulary_extracted(self):
        grouped = {}
        for fact in self.extracted["facts"]:
            grouped.setdefault(fact["key"], []).append(fact)
        cert_numbers = [f["value"] for f in grouped.get("certificate_no", []) if f["status"] == "observed"]
        covered = [f["value"] for f in grouped.get("covered_models", []) if f["status"] == "observed"]
        self.assertEqual(cert_numbers, ["QLAB-184207"])
        self.assertEqual(covered, ["EDU-753"])
        dates = {f["key"]: f["value"] for f in self.extracted["facts"] if f["key"].startswith("valid_")}
        self.assertEqual(dates, {"valid_from": "2025-01-01", "valid_to": "2027-12-31"})

    def test_judge_does_not_report_same_label_unknown(self):
        result = team_a.judge(deepcopy(self.context), deepcopy(self.extracted), b001_artifact())
        rule_results = {
            item["rule_id"]: item for item in result.get("rule_results", [])
        }
        self.assertNotEqual(result.get("reason_code"), "b001_same_label_unknown")
        for item in result.get("rule_results", []):
            self.assertNotEqual(item.get("reason_code"), "b001_same_label_unknown")

    def test_judge_verdict_matches_official_schema_shape(self):
        result = team_a.judge(deepcopy(self.context), deepcopy(self.extracted), b001_artifact())
        for field in (
            "schema_version", "unit_id", "execution_status", "verdict",
            "applicability", "reason_code", "reason", "evidence_refs",
            "hit_rules", "rule_results",
        ):
            self.assertIn(field, result)
        self.assertEqual(result["unit_id"], self.context["audit_unit_id"])


if __name__ == "__main__":
    unittest.main()
