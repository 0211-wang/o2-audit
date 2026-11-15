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
