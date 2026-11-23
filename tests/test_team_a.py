"""Unit checks for the A-side judge adapter (team_a.py).

These run offline: no OCR, no model, no official package. The last test class
reuses the published validator when O2_OFFICIAL_DIR is set, so an AResult is
verified to survive the same contract check the CLI applies.
"""

import json
import os
import sys
import unittest
from itertools import permutations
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

    def test_observed_but_blank_value_is_unreadable_not_invalid(self):
        # An empty observation is missing information, not proven non-compliance.
        result = judge("")
        self.assertEqual(result["verdict"], "ambiguous")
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
        # R019 lives in F04 and is not implemented yet; keep this probe on a rule
        # that stays unimplemented so the loud-failure path keeps its coverage.
        result = judge(
            "20240229-007",
            context=make_context(rule_id="R019"),
            b_result=make_b_result(),
            artifact=make_artifact(rule_id="R019"),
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

    def test_duplicate_evidence_id_is_an_error_not_a_silent_collapse(self):
        # Aligned with src/pipeline.py:72-73 (StageError("invalid_evidence_id")).
        # judge() must not silently keep only the last line of evidence.
        b_result = make_b_result()
        b_result["evidence"].append(dict(b_result["evidence"][0]))
        b_result["evidence"][1]["evidence_text"] = "材料编号：QLAB-753826"
        result = judge(b_result=b_result)
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], "invalid_evidence_id")
        self.assertNotIn("verdict", result)

    def test_blank_evidence_id_is_an_error(self):
        b_result = make_b_result()
        b_result["evidence"][0]["evidence_id"] = "  "
        result = judge(b_result=b_result)
        self.assertEqual(result["execution_status"], "error")
        self.assertEqual(result["error_code"], "invalid_evidence_id")


def make_multi_b_result(unit="unit-1", entries=()):
    """Build a B result with one batch_number fact per material, in the given order."""
    facts, evidence = [], []
    for index, (status, value) in enumerate(entries, start=1):
        evidence_id = "ev-%d" % index
        facts.append({
            "fact_id": "fact-%d" % index,
            "name": "batch_number",
            "status": status,
            "value": value,
            "evidence_refs": [evidence_id],
        })
        evidence.append({
            "evidence_id": evidence_id,
            "source": "package_image",
            "material_id": "mat-%d" % index,
            "page": 1,
            "bbox": [0.1, 0.2, 0.9, 0.4],
            "location": "包装正面",
            "evidence_text": "批次号：%s" % (value or ""),
            "confidence": 0.9,
        })
    return {
        "schema_version": "team-0.2",
        "unit_id": unit,
        "execution_status": "completed",
        "facts": facts,
        "evidence": evidence,
        "missing_materials": [],
        "conflicts": [],
        "warnings": [],
    }


class MultiMaterialOrderTests(unittest.TestCase):
    """One task may carry several photos: the verdict must not depend on their order."""

    def judge_entries(self, entries):
        context = make_context()
        return team_a.judge(context, make_multi_b_result(entries=entries), make_artifact())

    def assert_order_independent(self, entries, expected_verdict, expected_code):
        baseline = self.judge_entries(entries)
        self.assertEqual(expected_verdict, baseline["verdict"])
        self.assertEqual(expected_code, baseline["reason_code"])
        serialized = json.dumps(baseline, sort_keys=True, ensure_ascii=False)
        for permutation in permutations(entries):
            with self.subTest(order=[value for _, value in permutation]):
                result = self.judge_entries(list(permutation))
                self.assertEqual(
                    serialized, json.dumps(result, sort_keys=True, ensure_ascii=False),
                    "verdict changed when the same photos arrived in a different order",
                )

    def test_same_value_in_two_photos_passes_in_every_order(self):
        self.assert_order_independent(
            [("observed", "20240229-007"), ("observed", "20240229-007")],
            "pass", "batch_number_valid",
        )

    def test_two_different_values_are_a_conflict_in_every_order(self):
        self.assert_order_independent(
            [("observed", "20240229-007"), ("observed", "20240229-07")],
            "ambiguous", "batch_number_conflict",
        )

    def test_conflict_reason_lists_values_in_a_stable_order(self):
        result = self.judge_entries([
            ("observed", "20240229-007"),
            ("observed", "20230101-001"),
        ])
        self.assertIn("20230101-001、20240229-007", result["reason"])

    def test_one_readable_view_is_enough(self):
        self.assert_order_independent(
            [("observed", "20240229-007"), ("unreadable", None)],
            "pass", "batch_number_valid",
        )

    def test_absent_face_does_not_erase_an_observed_value(self):
        self.assert_order_independent(
            [("absent", None), ("observed", "20240229-007")],
            "pass", "batch_number_valid",
        )

    def test_all_faces_absent_is_a_missing_field(self):
        self.assert_order_independent(
            [("absent", None), ("absent", None)],
            "reject", "batch_number_missing",
        )

    def test_absent_plus_unreadable_is_ambiguous(self):
        self.assert_order_independent(
            [("absent", None), ("unreadable", None)],
            "ambiguous", "batch_number_unreadable",
        )

    def test_three_photos_never_flip_the_verdict(self):
        entries = [
            ("observed", "20240229-007"),
            ("observed", "20240229-007"),
            ("unreadable", None),
        ]
        self.assert_order_independent(entries, "pass", "batch_number_valid")

    def test_evidence_refs_stay_sorted_and_deduplicated(self):
        b_result = make_multi_b_result(entries=[("observed", "20240229-007")] * 2)
        b_result["facts"][0]["evidence_refs"] = ["ev-2", "ev-1"]
        b_result["facts"][1]["evidence_refs"] = ["ev-1", "ev-missing"]
        result = team_a.judge(make_context(), b_result, make_artifact())
        self.assertEqual(["ev-1", "ev-2"], result["evidence_refs"])


class InputShapeToleranceTests(unittest.TestCase):
    """B may change how a BResult spells things; the judge must keep working."""

    def test_evidence_refs_as_objects_are_accepted(self):
        b_result = make_b_result(value="20240229-007")
        b_result["facts"][0]["evidence_refs"] = [{"evidence_id": "ev-1", "page": 1}]
        result = team_a.judge(make_context(), b_result, make_artifact())
        self.assertEqual("pass", result["verdict"])
        self.assertEqual(["ev-1"], result["evidence_refs"])

    def test_relations_as_a_dict_do_not_break_the_judge(self):
        b_result = make_b_result(value="20240229-007")
        b_result["relations"] = {
            "same_label": {"value": "true", "status": "observed", "evidence_refs": ["ev-1"]},
            "carrier": {"value": "attached_tag", "status": "observed", "evidence_refs": ["ev-1"]},
        }
        result = team_a.judge(make_context(), b_result, make_artifact())
        self.assertEqual("pass", result["verdict"])

    def test_relations_as_a_list_are_folded_in(self):
        context = make_context()
        b_result = make_b_result(value="20240229-007")
        b_result["relations"] = [
            {"key": "tag_link_visible", "value": "false", "status": "observed", "evidence_refs": []},
        ]
        judged = team_a.judge(context, b_result, make_artifact())
        self.assertEqual("pass", judged["verdict"])

    def test_missing_package_photos_beats_a_missing_fact(self):
        b_result = make_b_result()
        b_result["facts"] = []
        b_result["evidence"] = []
        b_result["missing_materials"] = ["package_photos"]
        result = team_a.judge(make_context(), b_result, make_artifact())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("batch_number_not_submitted", result["reason_code"])

    def test_a_relation_reusing_a_fact_name_is_merged_as_a_value(self):
        # B should not reuse a fact name for a relation, but if it happens the
        # judge must treat the second value as conflicting evidence, not ignore it.
        b_result = make_b_result(value="20240229-007")
        b_result["relations"] = {"batch_number": {"value": "20240229-01", "status": "observed"}}
        judged = team_a.judge(make_context(), b_result, make_artifact())
        self.assertEqual("ambiguous", judged["verdict"])
        self.assertEqual("batch_number_conflict", judged["reason_code"])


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
