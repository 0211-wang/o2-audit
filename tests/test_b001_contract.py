"""Exercise B001's internal contract through the C pipeline using synthetic adapters."""

import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.pipeline import AuditPipeline
from src.protocol import Protocol


PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "contracts"


class B001ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.object_cases = json.loads((FIXTURES / "b001" / "cases.json").read_text(encoding="utf-8"))
        cls.state_cases = [
            case
            for case in json.loads((FIXTURES / "states.json").read_text(encoding="utf-8"))
            if case["context"]["rule_id"] == "B001"
        ]
        official_dir = os.environ.get("O2_OFFICIAL_DIR")
        cls.protocol = (
            Protocol(Path(official_dir).expanduser().resolve())
            if official_dir
            else SimpleNamespace(prediction_errors=lambda *args: [])
        )

    def setUp(self):
        self.pipeline = AuditPipeline(self.protocol, PROJECT)
        self.artifact = {
            "artifact_version": "synthetic_b001",
            "sha256": "0" * 64,
            "path": "synthetic_policy.json",
            "config": {"mode": "team"},
        }

    def run_contract(self, case, extracted):
        extractor = Mock(return_value=extracted)
        judge = Mock(return_value=case["a_result"])
        with patch.object(self.pipeline, "_adapters", return_value=(extractor, judge)):
            prediction, trace = self.pipeline.run_unit(
                PROJECT / "synthetic_inputs.jsonl", case["context"], self.artifact
            )
        extractor.assert_called_once()
        return prediction, trace, judge

    def assert_completed(self, case, extracted):
        prediction, trace, judge = self.run_contract(case, extracted)
        judge.assert_called_once_with(case["context"], extracted, self.artifact)
        self.assertEqual({field: prediction[field] for field in case["expected"]}, case["expected"])
        self.assertEqual(trace["trace_id"], prediction["trace_id"])
        self.assertNotIn("failed_stage", trace)

    def assert_extract_error(self, case, extracted, code, detail=None):
        prediction, trace, judge = self.run_contract(case, extracted)
        judge.assert_not_called()
        self.assertEqual(prediction["execution_status"], "error")
        self.assertIsNone(prediction["label"])
        self.assertEqual(prediction["error_code"], code)
        self.assertEqual(prediction["evidence"], [])
        self.assertEqual(trace["failed_stage"], "extract")
        self.assertEqual(trace["diagnostic"], detail)

    def test_valid_fixture_objects_and_empty_object_states(self):
        for case in self.object_cases + self.state_cases:
            with self.subTest(case=case["name"]):
                self.assert_completed(case, case["b_result"])

    def test_global_fact_does_not_need_an_object(self):
        case = self.object_cases[0]
        extracted = deepcopy(case["b_result"])
        extracted["facts"].append({
            "key": "package_longest_edge_mm",
            "status": "observed",
            "value": case["context"]["metadata"]["package_longest_edge_mm"],
            "evidence_refs": [],
        })
        self.assert_completed(case, extracted)

    def test_b001_requires_both_collection_arrays(self):
        case = self.object_cases[0]
        for field in ("objects", "relations"):
            with self.subTest(field=field):
                extracted = deepcopy(case["b_result"])
                del extracted[field]
                self.assert_extract_error(case, extracted, "extract_contract_invalid", field)
        extracted = deepcopy(case["b_result"])
        extracted["relations"] = {"label_on_carrier": {}}
        self.assert_extract_error(case, extracted, "extract_contract_invalid", "relations")

    def test_rejects_bad_internal_references_and_relationships_before_judging(self):
        case = self.object_cases[0]
        mutations = (
            ("objects", 1, "object_id", "package"),
            ("objects", 0, "kind", "view"),
            ("objects", 0, "evidence_refs", ["another_units_evidence"]),
            ("facts", 0, "object_id", "another_units_object"),
            ("facts", 0, "evidence_refs", [{"evidence_id": "split_left"}]),
            ("facts", 0, "status", "error"),
            ("facts", 1, "value", "inferred value"),
            ("relations", 0, "from_object_id", "package"),
            ("relations", 0, "to_object_id", "certificate"),
            ("relations", 0, "to_object_id", "another_units_object"),
            ("relations", 0, "status", "unreadable"),
            ("relations", 0, "evidence_refs", ["another_units_evidence"]),
            ("evidence", 0, "bbox", [False, 0, 1, 1]),
        )
        for collection, index, field, value in mutations:
            with self.subTest(collection=collection, index=index, field=field, value=value):
                extracted = deepcopy(case["b_result"])
                extracted[collection][index][field] = value
                self.assert_extract_error(
                    case, extracted, "extract_contract_invalid", f"{collection}[{index}].{field}"
                )
        self.assert_completed(case, case["b_result"])

    def test_rejects_foreign_material_wrong_page_and_duplicate_evidence(self):
        case = self.object_cases[0]
        mutations = (
            ("material_id", "foreign_material", "evidence_material_not_in_input"),
            ("page", True, "evidence_page_not_in_input"),
            ("evidence_id", "split_right", "invalid_evidence_id"),
        )
        for field, value, code in mutations:
            with self.subTest(field=field):
                extracted = deepcopy(case["b_result"])
                extracted["evidence"][0][field] = value
                self.assert_extract_error(case, extracted, code)

    def test_conflicts_reference_evidence_in_the_same_result(self):
        case = self.object_cases[0]
        extracted = deepcopy(case["b_result"])
        conflict = {
            "field": "material_number",
            "left": "QLAB-184207",
            "right": "QLAB-753000",
            "reason": "两份观测记录的字段值不同。",
            "evidence_refs": ["split_right"],
        }
        extracted["conflicts"] = [conflict]
        self.assert_completed(case, extracted)
        conflict["evidence_refs"].append("another_units_evidence")
        self.assert_extract_error(case, extracted, "extract_contract_invalid", "conflicts[0].evidence_refs")

    def test_extractor_failure_does_not_require_object_or_relation_payload(self):
        case = self.object_cases[0]
        extracted = {
            "schema_version": "team-0.2",
            "unit_id": case["context"]["audit_unit_id"],
            "execution_status": "error",
            "error_code": "material_read_failed",
            "error_message": "已提交的合成材料无法读取。",
        }
        self.assert_extract_error(case, extracted, "material_read_failed")


if __name__ == "__main__":
    unittest.main()
