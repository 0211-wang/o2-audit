"""C contract checks using synthetic fixtures."""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from src.mocks import load_mocks
from src.pipeline import StageError, _adapter_result, _official_evidence


PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "contracts"
PNG_PATH = FIXTURES / "r014" / "assets" / "placeholder.png"


class CContractTests(unittest.TestCase):
    """Exercise C's adapter checks and mapping before official validation."""

    @classmethod
    def setUpClass(cls):
        cls.r014_cases = json.loads((FIXTURES / "r014" / "cases.json").read_text(encoding="utf-8"))
        cls.state_cases = json.loads((FIXTURES / "states.json").read_text(encoding="utf-8"))
        cls.b001_cases = json.loads((FIXTURES / "b001" / "cases.json").read_text(encoding="utf-8"))

    def test_mock_fixtures_follow_the_internal_contract(self):
        extract, judge = load_mocks(PROJECT)
        png = PNG_PATH.read_bytes()
        for case in self.r014_cases + self.state_cases:
            with self.subTest(case=case["name"]):
                context = case["context"]
                expected = case["expected"]
                unit_id = context["audit_unit_id"]
                reader = Mock(return_value=png)
                extracted = extract(context, reader)
                if expected["execution_status"] == "error":
                    with self.assertRaises(StageError) as failure:
                        _adapter_result("extract", extracted, unit_id)
                    self.assertEqual(failure.exception.code, expected["error_code"])
                    reader.assert_not_called()
                    continue

                _adapter_result("extract", extracted, unit_id)
                if context["materials"]:
                    reader.assert_called_once_with(context["materials"][0]["material_id"])
                else:
                    reader.assert_not_called()
                judged = _adapter_result("judge", judge(context, extracted, None), unit_id)
                self.assertEqual(judged["verdict"], expected["label"])
                self.assertEqual(judged["applicability"], expected["applicability"])
                self.assertEqual(judged["reason_code"], expected["reason_code"])
                self.assertEqual(_official_evidence(context, extracted, judged), expected["evidence"])

    def test_b001_fixture_objects_relations_and_evidence(self):
        endpoints = {
            "label_on_carrier": ("label", {"package", "tag"}),
            "tag_attached_to_package": ("tag", {"package"}),
        }
        for case in self.b001_cases:
            with self.subTest(case=case["name"]):
                context = case["context"]
                unit_id = context["audit_unit_id"]
                extracted = _adapter_result("extract", case["b_result"], unit_id)
                judged = _adapter_result("judge", case["a_result"], unit_id)
                evidence_ids = {item["evidence_id"] for item in extracted["evidence"]}
                kinds = {item["object_id"]: item["kind"] for item in extracted["objects"]}
                self.assertEqual(len(kinds), len(extracted["objects"]))
                for fact in extracted["facts"]:
                    self.assertIn(fact["object_id"], kinds)
                for relation in extracted["relations"]:
                    source, targets = endpoints[relation["kind"]]
                    self.assertEqual(kinds.get(relation["from_object_id"]), source)
                    self.assertIn(kinds.get(relation["to_object_id"]), targets)
                    self.assertIn(relation["status"], ("observed", "absent", "unknown"))
                for field in ("facts", "objects", "relations"):
                    for item in extracted[field]:
                        for ref in item["evidence_refs"]:
                            self.assertIsInstance(ref, str)
                            self.assertIn(ref, evidence_ids)
                self.assertEqual(
                    {
                        "execution_status": judged["execution_status"],
                        "label": judged["verdict"],
                        "applicability": judged["applicability"],
                        "reason_code": judged["reason_code"],
                        "evidence": _official_evidence(context, extracted, judged),
                    },
                    case["expected"],
                )

    def test_rejects_wrong_unit_and_missing_result_array(self):
        case = self.r014_cases[0]
        unit_id = case["context"]["audit_unit_id"]
        invalid_extract = dict(case["b_result"], unit_id="different_unit")
        invalid_judge = dict(case["a_result"], evidence_refs=None)
        for stage, result in (("extract", invalid_extract), ("judge", invalid_judge)):
            with self.subTest(stage=stage):
                with self.assertRaises(StageError) as failure:
                    _adapter_result(stage, result, unit_id)
                self.assertEqual(failure.exception.code, f"{stage}_contract_invalid")

    def test_rejects_incorrect_source_and_unknown_evidence_reference(self):
        case = self.r014_cases[0]
        context = case["context"]
        for key, value, code in (
            ("material_id", "other_material", "evidence_material_not_in_input"),
            ("page", context["materials"][0]["page_index"] + 1, "evidence_page_not_in_input"),
        ):
            with self.subTest(field=key):
                extracted = deepcopy(case["b_result"])
                extracted["evidence"][0][key] = value
                with self.assertRaises(StageError) as failure:
                    _official_evidence(context, extracted, case["a_result"])
                self.assertEqual(failure.exception.code, code)

        bad_refs = dict(case["a_result"], evidence_refs=["unknown_evidence"])
        with self.assertRaises(StageError) as failure:
            _official_evidence(context, case["b_result"], bad_refs)
        self.assertEqual(failure.exception.code, "invalid_evidence_reference")
