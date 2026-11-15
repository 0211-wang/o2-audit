"""Unit checks for the A-side judge adapter (team_a.py).

These run offline: no OCR, no model, no official package. The last test class
reuses the published validator when O2_OFFICIAL_DIR is set, so an AResult is
verified to survive the same contract check the CLI applies.
"""

import json
import os
import sys
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import team_a  # noqa: E402


def make_context(unit="unit-1", rule_id="R014", version="3.0"):
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-1",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": "2026-01-31",
        "metadata": {},
        "materials": [
            {
                "material_id": "mat-1",
                "role": "package_photos",
                "relative_path": "assets/placeholder.png",
                "media_type": "image/png",
                "page_index": 1,
            }
        ],
    }


def make_artifact(rule_id="R014", version="3.0"):
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "R014 规则原文"},
        "config": {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"},
    }


def make_b_result(unit="unit-1", status="observed", value=None, refs=("ev-1",)):
    facts = [{
        "fact_id": "fact-1",
        "name": "batch_number",
        "status": status,
        "value": value,
        "evidence_refs": list(refs),
    }]
    return {
        "schema_version": "team-0.2",
        "unit_id": unit,
        "execution_status": "completed",
        "facts": facts,
        "evidence": [{
            "evidence_id": "ev-1",
            "source": "package_image",
            "material_id": "mat-1",
            "page": 1,
            "bbox": [0.1, 0.2, 0.9, 0.4],
            "location": "包装正面",
            "evidence_text": "批次号：%s" % (value or ""),
            "confidence": 0.9,
        }],
        "missing_materials": [],
        "conflicts": [],
        "warnings": [],
    }


def judge(value=None, status="observed", refs=("ev-1",), context=None, b_result=None, artifact=None):
    context = context or make_context()
    b_result = b_result if b_result is not None else make_b_result(
        context["audit_unit_id"], status, value, refs
    )
    return team_a.judge(context, b_result, artifact or make_artifact())


class BatchNumberFormatTests(unittest.TestCase):
    def test_valid_leap_day_passes(self):
        result = judge("20240229-007")
        self.assertEqual(result["execution_status"], "completed")
        self.assertEqual(result["verdict"], "pass")
        self.assertEqual(result["applicability"], "applicable")
        self.assertEqual(result["reason_code"], "batch_number_valid")
        self.assertEqual(result["evidence_refs"], ["ev-1"])
        self.assertEqual(result["hit_rules"], ["R014"])
        self.assertEqual(result["rule_results"][0]["status"], "pass")

    def test_full_width_digits_are_normalised_before_checking(self):
        # NFKC turns ２０２４０２２９－００７ into the ASCII form.
        self.assertEqual(judge("２０２４０２２９－００７")["verdict"], "pass")

    def test_surrounding_spaces_do_not_change_the_value(self):
        self.assertEqual(judge("  20240229-007  ")["verdict"], "pass")

    def test_non_leap_day_is_rejected(self):
        result = judge("20310229-007")
        self.assertEqual(result["verdict"], "reject")
        self.assertEqual(result["reason_code"], "batch_number_invalid_date")

    def test_impossible_calendar_days_are_rejected(self):
        for value in ("20241301-007", "20240230-007", "20240000-007"):
            with self.subTest(value=value):
                self.assertEqual(judge(value)["verdict"], "reject")

    def test_serial_must_be_exactly_three_digits(self):
        for value in ("20240229-07", "20240229-0007", "20240229-abc", "20240229-0077"):
            with self.subTest(value=value):
                result = judge(value)
                self.assertEqual(result["verdict"], "reject")
                self.assertEqual(result["reason_code"], "batch_number_invalid_format")

    def test_hyphen_must_be_a_single_half_width_character(self):
        for value in ("20240229007", "20240229--007", "20240229_007", "2024/02/29-007"):
            with self.subTest(value=value):
                self.assertEqual(judge(value)["verdict"], "reject")

    def test_empty_observed_value_is_not_a_pass(self):
        result = judge("")
        self.assertEqual(result["verdict"], "reject")
        self.assertEqual(result["reason_code"], "batch_number_unreadable")


class FactStatusTests(unittest.TestCase):
    def test_unreadable_is_ambiguous_not_error(self):
        result = judge(status="unreadable")
        self.assertEqual(result["verdict"], "ambiguous")
        self.assertEqual(result["applicability"], "applicable")
        self.assertEqual(result["reason_code"], "batch_number_unreadable")

    def test_absent_field_is_rejected_when_the_view_is_complete(self):
        result = judge(status="absent")
        self.assertEqual(result["verdict"], "reject")
        self.assertEqual(result["reason_code"], "batch_number_missing")

    def test_unsubmitted_package_is_ambiguous(self):
        result = judge(status="not_submitted")
        self.assertEqual(result["verdict"], "ambiguous")
        self.assertEqual(result["reason_code"], "batch_number_not_submitted")

    def test_missing_fact_is_ambiguous(self):
        b_result = make_b_result(refs=[])
        b_result["facts"] = []
        self.assertEqual(judge(b_result=b_result)["reason_code"], "batch_number_unknown")

    def test_unknown_status_is_ambiguous(self):
        self.assertEqual(judge(status="something_else")["verdict"], "ambiguous")


class ContractTests(unittest.TestCase):
    def test_evidence_refs_never_point_at_missing_evidence(self):
        result = judge("20240229-007", refs=("ev-1", "ev-missing"))
        self.assertEqual(result["evidence_refs"], ["ev-1"])

    def test_all_unknown_refs_drop_to_empty(self):
        result = judge("20240229-007", refs=("ev-missing",))
        self.assertEqual(result["evidence_refs"], [])

    def test_result_uses_the_documented_field_names(self):
        result = judge("20240229-007")
        self.assertEqual(
            set(result),
            {
                "schema_version", "unit_id", "execution_status", "verdict",
                "applicability", "reason_code", "reason", "evidence_refs",
                "hit_rules", "rule_results",
            },
        )
        self.assertEqual(result["schema_version"], "team-0.2")
        self.assertEqual(result["unit_id"], "unit-1")

    def test_unimplemented_rule_fails_loudly(self):
        result = judge(
            "20240229-007",
            context=make_context(rule_id="R007"),
            b_result=make_b_result(),
            artifact=make_artifact(rule_id="R007"),
        )
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], "rule_not_implemented")

    def test_version_mismatch_is_refused(self):
        result = judge(
            "20240229-007",
            context=make_context(version="3.1"),
            artifact=make_artifact(version="3.0"),
        )
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], "rule_version_mismatch")

    def test_rule_mismatch_is_refused(self):
        result = judge(
            "20240229-007",
            context=make_context(rule_id="R007"),
            artifact=make_artifact(rule_id="R014"),
        )
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], "rule_artifact_mismatch")

    def test_b_error_is_propagated_as_error(self):
        b_result = {"execution_status": "error", "error_code": "ocr_failed"}
        result = judge(b_result=b_result)
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], "b_execution_error")


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "Set O2_OFFICIAL_DIR for the published validator")
class PublishedValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.protocol import Protocol
        cls.protocol = Protocol(Path(os.environ["O2_OFFICIAL_DIR"]).expanduser().resolve())

    def test_predictions_built_from_a_results_pass_the_official_contract(self):
        for value, expected in (("20240229-007", "pass"), ("20310229-007", "reject")):
            with self.subTest(value=value):
                context = make_context()
                b_result = make_b_result(value=value)
                judged = team_a.judge(context, b_result, make_artifact())
                prediction = {
                    "audit_unit_id": context["audit_unit_id"],
                    "rule_id": context["rule_id"],
                    "rule_version": context["rule_version"],
                    "execution_status": "completed",
                    "label": judged["verdict"],
                    "applicability": judged["applicability"],
                    "reason_code": judged["reason_code"],
                    "reason": judged["reason"],
                    "evidence": [{
                        "material_id": "mat-1",
                        "page_index": 1,
                        "fact": "批次号：%s" % value,
                        "bbox": [0.1, 0.2, 0.9, 0.4],
                    }],
                    "artifact_version": "sha256-" + "0" * 64,
                    "trace_id": "trace-1",
                    "latency_ms": 0,
                    "cost_units": None,
                }
                self.assertEqual(expected, judged["verdict"])
                self.assertEqual([], self.protocol.prediction_errors(prediction, context, "sha256-" + "0" * 64))


if __name__ == "__main__":
    unittest.main()
