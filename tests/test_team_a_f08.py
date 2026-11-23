"""Unit checks for the F08 proof-document judges (R043–R048).

The public development set ships gold labels for R048 only, so that rule has a
public-case regression class and the other five are written straight from the
rule text.  Two properties are load-bearing for this family:

* every read is scoped to ``certificate_pages`` materials, so a 材料编号 printed
  on the package label must never stand in for the proof-document number;
* R043 looks for the number on the first source page only, and R048 checks the
  "withdrawal date is not earlier than the issue date" contradiction *before*
  it compares the review date with the withdrawal date.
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

CERT = "mat-cert"
PACKAGE = "mat-package"


def material(material_id, role="certificate_pages", page=1):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": page,
    }


def make_context(
    rule_id,
    *,
    version="3.0",
    review_date="2029-07-11",
    metadata=None,
    materials=None,
    unit="unit-f08",
):
    if materials is None:
        materials = [material(CERT)]
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f08",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": review_date,
        "metadata": dict(metadata or {}),
        "materials": materials,
    }


def make_artifact(rule_id, version="3.0"):
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "规则原文"},
        "config": {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"},
    }


def fact(name, value=None, status="observed", ref="ev-1", index=0):
    return {
        "fact_id": "f-%s-%d" % (name, index),
        "key": name,
        "status": status,
        "value": value,
        "evidence_refs": [ref] if ref else [],
    }


def line_evidence(text, *, material_id=CERT, evidence_id="ev-1", page=1,
                  role="certificate_pages"):
    return {
        "evidence_id": evidence_id,
        "source": role,
        "material_id": material_id,
        "page": page,
        "bbox": [0.1, 0.1, 0.9, 0.2],
        "location": "证明文件字段行",
        "evidence_text": text,
        "confidence": 0.9,
    }


def judge(context, facts=(), evidence=(), missing=(), artifact=None):
    b_result = {
        "schema_version": "team-0.2",
        "unit_id": context["audit_unit_id"],
        "execution_status": "completed",
        "facts": list(facts),
        "evidence": list(evidence),
        "missing_materials": list(missing),
        "conflicts": [],
        "warnings": [],
    }
    if artifact is None:
        artifact = make_artifact(context["rule_id"], context["rule_version"])
    return team_a.judge(context, b_result, artifact)


def verdict(result):
    return result.get("verdict"), result.get("reason_code")


def certificate_facts(number="QLAB-753826", *, version="V2.0", ref="ev-1"):
    """Typed facts a full extractor emits for a clean certificate page."""
    facts = [
        fact("certificate_no", number, ref=ref),
        fact("covered_models", "EDU-753", ref=ref, index=1),
        fact("valid_from", "2029-01-01", ref=ref, index=2),
        fact("valid_to", "2029-12-31", ref=ref, index=3),
    ]
    if version is not None:
        facts.append(fact("void_mark", "false", ref=ref, index=4))
    return facts


def certificate_evidence(*, number=True, version="V2.0", material_id=CERT,
                         evidence_id="ev-1"):
    lines = [
        ("签发日：2029-01-01", evidence_id),
        ("有效起始日：2029-01-01", evidence_id),
        ("有效截止日：2029-12-31", evidence_id),
    ]
    if number:
        lines.append(("材料编号：QLAB-753826", evidence_id))
    if version is not None:
        lines.append(("版本：%s" % version, evidence_id))
    # One evidence record per line: the pipeline keeps evidence in an id-keyed
    # map, so reusing an id silently drops every line but the last.
    return [
        line_evidence(text, material_id=material_id,
                      evidence_id="%s-%d" % (eid, index))
        for index, (text, eid) in enumerate(lines)
    ]


class R043CertificateNumberTests(unittest.TestCase):
    """R043: 证明文件首页须有非空“材料编号”字段。"""

    def test_number_on_first_page_passes(self):
        result = judge(make_context("R043"), facts=certificate_facts(),
                       evidence=certificate_evidence())
        self.assertEqual(("pass", "certificate_number_valid"), verdict(result))
        self.assertTrue(result["evidence_refs"])

    def test_no_certificate_is_undecidable(self):
        context = make_context("R043", materials=[material(PACKAGE, "package_photos")])
        self.assertEqual(
            ("ambiguous", "certificate_not_submitted"),
            verdict(judge(context)),
        )

    def test_missing_number_is_rejected(self):
        facts = [
            fact("certificate_no", None, status="absent"),
            fact("covered_models", "EDU-753", ref="ev-1", index=1),
        ]
        result = judge(make_context("R043"), facts=facts)
        self.assertEqual(("reject", "certificate_number_missing"), verdict(result))

    def test_unreadable_number_is_ambiguous(self):
        result = judge(
            make_context("R043"),
            facts=[fact("certificate_no", None, status="unreadable")],
        )
        self.assertEqual(("ambiguous", "certificate_number_unreadable"), verdict(result))

    def test_number_only_on_a_later_page_is_rejected(self):
        materials = [material(CERT, page=1), material("mat-cert-p2", page=2)]
        facts = [fact("certificate_no", "QLAB-753826", ref="ev-p2")]
        evidence = [
            line_evidence("材料编号：QLAB-753826", material_id="mat-cert-p2",
                          evidence_id="ev-p2", page=2)
        ]
        result = judge(make_context("R043", materials=materials),
                       facts=facts, evidence=evidence)
        self.assertEqual(
            ("reject", "certificate_number_not_on_first_page"), verdict(result)
        )

    def test_two_different_numbers_are_a_conflict(self):
        materials = [material(CERT, page=1), material("mat-cert-p2", page=2)]
        facts = [
            fact("certificate_no", "QLAB-753826", ref="ev-1"),
            fact("certificate_no", "QLAB-753827", ref="ev-p2", index=1),
        ]
        evidence = [
            line_evidence("材料编号：QLAB-753826", evidence_id="ev-1"),
            line_evidence("材料编号：QLAB-753827", material_id="mat-cert-p2",
                          evidence_id="ev-p2", page=2),
        ]
        result = judge(make_context("R043", materials=materials),
                       facts=facts, evidence=evidence)
        self.assertEqual(
            ("ambiguous", "certificate_number_conflict"), verdict(result)
        )

    def test_text_fallback_reads_the_number_without_typed_facts(self):
        result = judge(make_context("R043"), evidence=certificate_evidence())
        self.assertEqual(("pass", "certificate_number_valid"), verdict(result))

    def test_package_material_number_does_not_count(self):
        materials = [
            material(PACKAGE, "package_photos"),
            material(CERT, page=1),
        ]
        evidence = [
            line_evidence("材料编号：QLAB-753826", material_id=PACKAGE,
                          role="package_photos", evidence_id="ev-pkg"),
            line_evidence("签发日：2029-01-01", evidence_id="ev-1"),
        ]
        result = judge(make_context("R043", materials=materials), evidence=evidence)
        self.assertEqual(("reject", "certificate_number_missing"), verdict(result))


class R044ValidityTests(unittest.TestCase):
    """R044: 有效期合法有序，审核基准日落在闭区间内。"""

    def test_covering_period_passes(self):
        result = judge(make_context("R044"), facts=certificate_facts(),
                       evidence=certificate_evidence())
        self.assertEqual(("pass", "validity_valid"), verdict(result))

    def test_review_on_the_end_date_is_inside(self):
        context = make_context("R044", review_date="2029-12-31")
        result = judge(context, facts=certificate_facts())
        self.assertEqual(("pass", "validity_valid"), verdict(result))

    def test_missing_end_date_is_rejected(self):
        facts = [fact("valid_from", "2029-01-01", ref="ev-1")]
        result = judge(make_context("R044"), facts=facts)
        self.assertEqual(("reject", "validity_field_missing"), verdict(result))

    def test_unreadable_date_is_ambiguous(self):
        facts = [
            fact("valid_from", None, status="unreadable", ref="ev-1"),
            fact("valid_to", "2029-12-31", ref="ev-1", index=1),
        ]
        result = judge(make_context("R044"), facts=facts)
        self.assertEqual(("ambiguous", "validity_unreadable"), verdict(result))

    def test_impossible_calendar_date_is_rejected(self):
        facts = [
            fact("valid_from", "2029-02-30", ref="ev-1"),
            fact("valid_to", "2029-12-31", ref="ev-1", index=1),
        ]
        result = judge(make_context("R044"), facts=facts)
        self.assertEqual(("reject", "validity_invalid_date"), verdict(result))

    def test_reversed_period_is_rejected(self):
        facts = [
            fact("valid_from", "2029-12-31", ref="ev-1"),
            fact("valid_to", "2029-01-01", ref="ev-1", index=1),
        ]
        result = judge(make_context("R044"), facts=facts)
        self.assertEqual(("reject", "validity_order_invalid"), verdict(result))

    def test_review_after_the_period_is_rejected(self):
        context = make_context("R044", review_date="2030-01-05")
        result = judge(context, facts=certificate_facts())
        self.assertEqual(("reject", "validity_not_in_period"), verdict(result))

    def test_missing_review_date_is_ambiguous(self):
        context = make_context("R044", review_date=None)
        result = judge(context, facts=certificate_facts())
        self.assertEqual(("ambiguous", "review_date_unknown"), verdict(result))

    def test_no_certificate_is_undecidable(self):
        context = make_context("R044", materials=[material(PACKAGE, "package_photos")])
        self.assertEqual(
            ("ambiguous", "certificate_not_submitted"), verdict(judge(context)),
        )


class R045CoveredModelsTests(unittest.TestCase):
    """R045: 覆盖型号须逐项列出完整型号并包含 declared_model。"""

    def test_listed_model_passes(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        result = judge(context, facts=certificate_facts())
        self.assertEqual(("pass", "covered_models_valid"), verdict(result))

    def test_model_in_a_comma_separated_list_passes(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        facts = [fact("covered_models", "EDU-268, EDU-753", ref="ev-1")]
        self.assertEqual(
            ("pass", "covered_models_valid"), verdict(judge(context, facts=facts)),
        )

    def test_wildcard_is_rejected(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        facts = [fact("covered_models", "EDU-*", ref="ev-1")]
        self.assertEqual(
            ("reject", "covered_model_wildcard"), verdict(judge(context, facts=facts)),
        )

    def test_all_models_phrase_is_rejected(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        facts = [fact("covered_models", "全部型号", ref="ev-1")]
        self.assertEqual(
            ("reject", "covered_model_wildcard"), verdict(judge(context, facts=facts)),
        )

    def test_uncovered_model_is_rejected(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        facts = [fact("covered_models", "EDU-268", ref="ev-1")]
        self.assertEqual(
            ("reject", "covered_model_not_covered"), verdict(judge(context, facts=facts)),
        )

    def test_missing_field_is_rejected(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        facts = [fact("covered_models", None, status="absent", ref="ev-1")]
        self.assertEqual(
            ("reject", "covered_model_missing"), verdict(judge(context, facts=facts)),
        )

    def test_unreadable_field_is_ambiguous(self):
        context = make_context("R045", metadata={"declared_model": "EDU-753"})
        facts = [fact("covered_models", None, status="unreadable", ref="ev-1")]
        self.assertEqual(
            ("ambiguous", "covered_model_unreadable"), verdict(judge(context, facts=facts)),
        )

    def test_unknown_declared_model_is_an_unknown_applicability(self):
        result = judge(make_context("R045"), facts=certificate_facts())
        self.assertEqual(
            ("ambiguous", "declared_model_unknown"), verdict(result)
        )

    def test_model_comparison_uses_the_general_normalisation(self):
        context = make_context("R045", metadata={"declared_model": "edu 753"})
        facts = [fact("covered_models", "EDU-753", ref="ev-1")]
        self.assertEqual(
            ("pass", "covered_models_valid"), verdict(judge(context, facts=facts)),
        )


class R046VoidTests(unittest.TestCase):
    """R046: 清晰作废标记优先 reject；模糊不可确认 ambiguous。"""

    def test_void_mark_is_rejected(self):
        result = judge(
            make_context("R046"), facts=[fact("void_mark", "true", ref="ev-1")],
        )
        self.assertEqual(("reject", "certificate_voided"), verdict(result))

    def test_clean_certificate_passes(self):
        result = judge(
            make_context("R046"),
            facts=[fact("void_mark", "false", ref="ev-1")],
            evidence=certificate_evidence(),
        )
        self.assertEqual(("pass", "certificate_active"), verdict(result))

    def test_unreadable_void_mark_is_ambiguous(self):
        result = judge(
            make_context("R046"),
            facts=[fact("void_mark", None, status="unreadable", ref="ev-1")],
        )
        self.assertEqual(("ambiguous", "void_mark_unreadable"), verdict(result))

    def test_void_text_is_detected_without_typed_facts(self):
        evidence = [line_evidence("本证明文件已作废", evidence_id="ev-1")]
        result = judge(make_context("R046"), evidence=evidence)
        self.assertEqual(("reject", "certificate_voided"), verdict(result))

    def test_package_void_mark_does_not_affect_the_certificate(self):
        materials = [material(PACKAGE, "package_photos"), material(CERT)]
        facts = [fact("void_mark", "true", ref="ev-pkg")]
        evidence = [
            line_evidence("作废", material_id=PACKAGE, role="package_photos",
                          evidence_id="ev-pkg"),
            line_evidence("材料编号：QLAB-753826", evidence_id="ev-1"),
        ]
        result = judge(make_context("R046", materials=materials),
                       facts=facts, evidence=evidence)
        self.assertEqual(("pass", "certificate_active"), verdict(result))

    def test_no_signal_is_ambiguous(self):
        result = judge(make_context("R046"))
        self.assertEqual(("ambiguous", "void_mark_unknown"), verdict(result))


class R047DocumentVersionTests(unittest.TestCase):
    """R047: 证明文件版本须与 required_document_version 完全一致。"""

    def test_matching_version_passes(self):
        context = make_context("R047", metadata={"required_document_version": "V2.0"})
        result = judge(context, facts=certificate_facts(),
                       evidence=certificate_evidence(version="V2.0"))
        self.assertEqual(("pass", "document_version_matches"), verdict(result))

    def test_newer_version_is_still_a_mismatch(self):
        context = make_context("R047", metadata={"required_document_version": "V2.0"})
        result = judge(context, evidence=certificate_evidence(version="V2.1"))
        self.assertEqual(("reject", "document_version_mismatch"), verdict(result))

    def test_missing_version_field_is_rejected(self):
        context = make_context("R047", metadata={"required_document_version": "V2.0"})
        result = judge(context)
        self.assertEqual(("reject", "document_version_missing"), verdict(result))

    def test_missing_requirement_is_undecidable(self):
        result = judge(make_context("R047"), evidence=certificate_evidence())
        self.assertEqual(
            ("ambiguous", "required_document_version_unknown"), verdict(result)
        )

    def test_unreadable_version_is_ambiguous(self):
        context = make_context("R047", metadata={"required_document_version": "V2.0"})
        evidence = [line_evidence("版本：{MASK}", evidence_id="ev-1")]
        self.assertEqual(
            ("ambiguous", "document_version_unreadable"), verdict(judge(context, evidence=evidence)),
        )

    def test_two_different_versions_are_a_conflict(self):
        context = make_context(
            "R047",
            metadata={"required_document_version": "V2.0"},
            materials=[material(CERT, page=1), material("mat-cert-p2", page=2)],
        )
        evidence = [
            line_evidence("版本：V2.0", evidence_id="ev-1"),
            line_evidence("版本：V2.1", material_id="mat-cert-p2",
                          evidence_id="ev-p2", page=2),
        ]
        result = judge(context, evidence=evidence)
        self.assertEqual(("ambiguous", "document_version_conflict"), verdict(result))


class R048WithdrawalTests(unittest.TestCase):
    """R048: 撤回日边界（公开集 4 例的形状）。"""

    def _context(self, withdrawal="2029-07-12", review="2029-07-11"):
        return make_context(
            "R048",
            review_date=review,
            metadata={"withdrawal_date": withdrawal},
        )

    def test_before_withdrawal_with_valid_period_passes(self):
        result = judge(self._context(), evidence=certificate_evidence())
        self.assertEqual(("pass", "valid_before_withdrawal"), verdict(result))

    def test_withdrawal_day_is_rejected(self):
        result = judge(self._context(review="2029-07-12"), evidence=certificate_evidence())
        self.assertEqual(("reject", "after_withdrawal"), verdict(result))

    def test_after_withdrawal_is_rejected(self):
        result = judge(self._context(review="2029-07-13"), evidence=certificate_evidence())
        self.assertEqual(("reject", "after_withdrawal"), verdict(result))

    def test_withdrawal_before_issue_is_ambiguous(self):
        context = make_context(
            "R048",
            review_date="2029-07-11",
            metadata={"withdrawal_date": "2028-12-31"},
        )
        evidence = [
            line_evidence("签发日：2029-01-01", evidence_id="ev-issue"),
            line_evidence("有效起始日：2029-01-01", evidence_id="ev-from"),
            line_evidence("有效截止日：2029-12-31", evidence_id="ev-to"),
        ]
        result = judge(context, evidence=evidence)
        self.assertEqual(("ambiguous", "withdrawal_before_issue"), verdict(result))

    def test_no_withdrawal_date_is_not_applicable(self):
        context = make_context("R048", review_date="2029-07-11")
        result = judge(context, evidence=certificate_evidence())
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_invalid_withdrawal_date_is_ambiguous(self):
        result = judge(self._context(withdrawal="2029-02-30"), evidence=certificate_evidence())
        self.assertEqual(("ambiguous", "withdrawal_date_invalid"), verdict(result))

    def test_before_withdrawal_but_expired_is_rejected(self):
        evidence = [
            line_evidence("签发日：2029-01-01", evidence_id="ev-issue"),
            line_evidence("有效起始日：2029-01-01", evidence_id="ev-from"),
            line_evidence("有效截止日：2029-06-30", evidence_id="ev-to"),
        ]
        result = judge(self._context(), evidence=evidence)
        self.assertEqual(("reject", "validity_not_in_period"), verdict(result))

    def test_unreadable_issue_date_is_ambiguous(self):
        result = judge(self._context(), facts=[fact("issue_date", None, status="unreadable")])
        self.assertEqual(("ambiguous", "issue_date_unreadable"), verdict(result))

    def test_no_certificate_is_undecidable(self):
        context = make_context(
            "R048",
            review_date="2029-07-11",
            metadata={"withdrawal_date": "2029-07-12"},
            materials=[material(PACKAGE, "package_photos")],
        )
        self.assertEqual(
            ("ambiguous", "certificate_not_submitted"), verdict(judge(context)),
        )


class VersionIsolationTests(unittest.TestCase):
    def test_unsupported_version_raises_a_legal_error(self):
        context = make_context("R044", version="9.9")
        result = judge(context, facts=certificate_facts())
        self.assertEqual("error", result.get("execution_status"))
        self.assertEqual("rule_version_unsupported", result.get("error_code"))
        self.assertNotIn("verdict", result)


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "O2_OFFICIAL_DIR is not set")
class R048PublicCaseTests(unittest.TestCase):
    """Gold regression for the four public R048 units (DEV-48 ~ DEV-51)."""

    @classmethod
    def setUpClass(cls):
        root = Path(os.environ["O2_OFFICIAL_DIR"]) / "03_公开开发集"
        with (root / "inputs" / "audit_inputs.jsonl").open(encoding="utf-8") as handle:
            cls.inputs = [json.loads(line) for line in handle if line.strip()]
        with (root / "references" / "audit_gold.jsonl").open(encoding="utf-8") as handle:
            cls.gold = {
                item["audit_unit_id"]: item
                for item in (json.loads(line) for line in handle if line.strip())
            }

    def _cases(self):
        return [
            item for item in self.inputs
            if item.get("rule_id") == "R048" and item["audit_unit_id"] in self.gold
        ]

    def test_public_labels_match_the_gold(self):
        cases = self._cases()
        self.assertEqual(4, len(cases))
        expected = {"DEV-48": "pass", "DEV-49": "reject",
                    "DEV-50": "reject", "DEV-51": "ambiguous"}
        labels = []
        for item in sorted(cases, key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"]):
            gold = self.gold[item["audit_unit_id"]]
            materials = [
                material(entry["material_id"], entry.get("role", "certificate_pages"),
                         entry.get("page_index", 1))
                for entry in item["materials"]
            ]
            evidence = []
            for index, block in enumerate(gold["evidence"]):
                text = "；".join(
                    fact_block["text"] if fact_block.get("readable") else "{MASK}"
                    for fact_block in block.get("visible_facts") or []
                )
                evidence.append(line_evidence(
                    text,
                    material_id=block["material_id"],
                    evidence_id="ev-%d" % index,
                    page=block.get("page_index", 1),
                ))
            context = make_context(
                "R048",
                review_date=item.get("review_date"),
                metadata=item.get("metadata") or {},
                materials=materials,
                unit=item["audit_unit_id"],
            )
            result = judge(context, evidence=evidence)
            self.assertEqual("completed", result.get("execution_status"))
            self.assertEqual(gold["label"], result.get("verdict"),
                             msg="%s" % gold.get("case_name"))
            labels.append(result.get("verdict"))
        self.assertEqual(["pass", "reject", "reject", "ambiguous"], labels)


if __name__ == "__main__":
    unittest.main()
