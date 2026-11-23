"""Unit checks for the B001 judge (六项判定 + 3.0/3.1 阈值隔离).

Every case is built from a B-style fact set, so the tests describe the rule
rather than the OCR. The last block reuses the published validator when
``O2_OFFICIAL_DIR`` is set.
"""

import os
import sys
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import team_a  # noqa: E402


EVIDENCE_BY_MATERIAL = {
    "package_photos": "ev-pkg",
    "tag_photos": "ev-tag",
    "certificate_pages": "ev-cert",
}


def material(material_id, role):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": 1,
    }


def make_context(
    version="3.0",
    market="Q",
    category="桌面灯",
    power_mode="可充电",
    declared_model="EDU-753",
    size_mm=120,
    review_date="2029-03-01",
    roles=("package_photos", "certificate_pages"),
    unit="unit-b001",
):
    materials = []
    for role in roles:
        materials.append(material("mat-" + role, role))
    metadata = {}
    if market is not None:
        metadata["market"] = market
    if category is not None:
        metadata["category"] = category
    if power_mode is not None:
        metadata["power_mode"] = power_mode
    if declared_model is not None:
        metadata["declared_model"] = declared_model
    if size_mm is not None:
        metadata["package_longest_edge_mm"] = size_mm
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-b001",
        "rule_id": "B001",
        "rule_version": version,
        "review_date": review_date,
        "metadata": metadata,
        "materials": materials,
    }


def make_artifact(version="3.0", rule_id="B001", config=None):
    policy_config = {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"}
    if isinstance(config, dict):
        policy_config.update(config)
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "B001 规则原文"},
        "config": policy_config,
    }


def fact(name, status="observed", value=None, ref="ev-pkg", index=0):
    return {
        "fact_id": "f-%s-%d" % (name, index),
        "name": name,
        "status": status,
        "value": value,
        "evidence_refs": [ref] if ref else [],
        "ref": ref,
    }


def make_b_result(context, facts, relations=None, missing=(), extra_evidence=(), objects=()):
    """Wrap facts in a BResult whose evidence covers every referenced material."""
    evidence = []
    for item in context["materials"]:
        evidence.append({
            "evidence_id": EVIDENCE_BY_MATERIAL[item["role"]],
            "source": item["role"],
            "material_id": item["material_id"],
            "page": 1,
            "bbox": [0.1, 0.1, 0.9, 0.2],
            "location": "指定视图",
            "evidence_text": "占位文本（%s）" % item["role"],
            "confidence": 0.9,
        })
    for item in extra_evidence:
        evidence.append(item)
    payload = {
        "schema_version": "team-0.2",
        "unit_id": context["audit_unit_id"],
        "execution_status": "completed",
        "facts": facts,
        "evidence": evidence,
        "missing_materials": list(missing),
        "conflicts": [],
        "warnings": [],
    }
    if relations is not None:
        payload["relations"] = relations
    if objects:
        payload["objects"] = list(objects)
    return payload


def conforming_facts(number="QLAB-753826", declared="EDU-753", certificate_number=None):
    """A fact set that satisfies all six items under 3.0 with outer packaging."""
    return [
        fact("model", value=declared, ref="ev-pkg"),
        fact("material_number", value=number, ref="ev-pkg"),
        fact("material_number", value=certificate_number or number, ref="ev-cert", index=1),
        fact("covered_models", value=declared, ref="ev-cert"),
        fact("valid_from", value="2029-01-01", ref="ev-cert"),
        fact("valid_to", value="2029-07-12", ref="ev-cert"),
        fact("void_mark", value="false", ref="ev-pkg"),
    ]


def conforming_relations(carrier="outer_package", same_label=True, link=True):
    return {
        "same_label": {"value": same_label, "status": "observed", "evidence_refs": ["ev-pkg"]},
        "carrier": {"value": carrier, "status": "observed", "evidence_refs": ["ev-pkg"]},
        "tag_link_visible": {"value": link, "status": "observed", "evidence_refs": ["ev-pkg"]},
    }


def judge(context, facts, relations=None, missing=(), extra_evidence=(), objects=(), artifact=None):
    b_result = make_b_result(context, facts, relations, missing, extra_evidence, objects)
    if artifact is None:
        artifact = make_artifact(context["rule_version"])
    return team_a.judge(context, b_result, artifact)


class ConformingUnitTests(unittest.TestCase):
    def test_a_complete_unit_passes_with_all_six_items(self):
        context = make_context()
        result = judge(context, conforming_facts(), conforming_relations())
        self.assertEqual("completed", result["execution_status"])
        self.assertEqual("pass", result["verdict"])
        self.assertEqual("applicable", result["applicability"])
        self.assertEqual("requirements_met", result["reason_code"])
        self.assertEqual(["B001"], result["hit_rules"])
        items = result["rule_results"][0]["items"]
        self.assertEqual(["1", "2", "3", "4"], [item["item"] for item in items])
        self.assertTrue(all(item["status"] == "pass" for item in items))

    def test_evidence_is_never_empty_for_an_applicable_unit(self):
        result = judge(make_context(), conforming_facts(), conforming_relations())
        self.assertTrue(result["evidence_refs"])


class ApplicabilityTests(unittest.TestCase):
    def test_a_known_false_condition_is_not_applicable(self):
        context = make_context(category="台灯")
        result = judge(context, conforming_facts(), conforming_relations())
        self.assertEqual("pass", result["verdict"])
        self.assertEqual("not_applicable", result["applicability"])
        self.assertEqual("rule_not_applicable", result["reason_code"])
        self.assertEqual([], result["evidence_refs"])

    def test_an_unknown_condition_is_ambiguous_with_unknown_applicability(self):
        context = make_context(power_mode=None)
        result = judge(context, conforming_facts(), conforming_relations())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("unknown", result["applicability"])
        self.assertEqual("applicability_unknown", result["reason_code"])

    def test_market_comparison_ignores_case(self):
        context = make_context(market="q")
        result = judge(context, conforming_facts(), conforming_relations())
        self.assertEqual("pass", result["verdict"])
        self.assertEqual("applicable", result["applicability"])


class VersionIsolationTests(unittest.TestCase):
    def _tag_unit(self, version, size_mm):
        context = make_context(version=version, size_mm=size_mm)
        return judge(context, conforming_facts(), conforming_relations(carrier="attached_tag"))

    def test_the_same_tag_is_allowed_by_3_0_and_rejected_by_3_1(self):
        self.assertEqual("pass", self._tag_unit("3.0", 90)["verdict"])
        rejected = self._tag_unit("3.1", 90)
        self.assertEqual("reject", rejected["verdict"])
        self.assertEqual("tag_not_allowed", rejected["reason_code"])
        self.assertIn("80", rejected["reason"])

    def test_a_package_below_both_thresholds_allows_the_tag_in_both_versions(self):
        self.assertEqual("pass", self._tag_unit("3.0", 79)["verdict"])
        self.assertEqual("pass", self._tag_unit("3.1", 79)["verdict"])

    def test_the_boundary_is_inclusive_for_the_threshold(self):
        self.assertEqual("reject", self._tag_unit("3.1", 80)["verdict"])
        self.assertEqual("pass", self._tag_unit("3.0", 100 - 0.01)["verdict"])

    def test_an_unsupported_version_is_an_execution_error_not_a_guess(self):
        context = make_context(version="3.2")
        result = team_a.judge(context, make_b_result(context, conforming_facts()), make_artifact("3.2"))
        self.assertEqual("error", result["execution_status"])
        self.assertNotIn("verdict", result)
        self.assertEqual("rule_version_unsupported", result["error_code"])


class ItemOneTests(unittest.TestCase):
    def test_a_missing_model_field_is_rejected(self):
        facts = [f for f in conforming_facts() if f["name"] != "model"]
        facts.append(fact("model", status="absent", ref=""))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("model_missing", result["reason_code"])

    def test_a_model_that_does_not_match_the_declaration_is_rejected(self):
        facts = conforming_facts(declared="EDU-900")
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("model_mismatch", result["reason_code"])

    def test_model_case_and_spacing_are_normalised_before_comparing(self):
        facts = conforming_facts(declared="edu - 753")
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("pass", result["verdict"])

    def test_an_unreadable_model_is_ambiguous_not_reject(self):
        facts = [f for f in conforming_facts() if f["name"] != "model"]
        facts.append(fact("model", status="unreadable", ref="ev-pkg"))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("applicable", result["applicability"])
        self.assertEqual("model_unreadable", result["reason_code"])

    def test_a_five_digit_material_number_is_rejected(self):
        result = judge(make_context(), conforming_facts(number="QLAB-75382"), conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("material_number_invalid", result["reason_code"])
        self.assertIn("5 位数字", result["reason"])

    def test_a_seven_digit_or_lowercase_prefix_is_rejected(self):
        for number in ("QLAB-7538264", "qlab-753826", "QLAB753826", "QLAB-75382A"):
            with self.subTest(number=number):
                result = judge(make_context(), conforming_facts(number=number), conforming_relations())
                self.assertEqual("reject", result["verdict"])
                self.assertEqual("material_number_invalid", result["reason_code"])

    def test_full_width_digits_are_normalised_before_the_shape_check(self):
        result = judge(make_context(), conforming_facts(number="ＱＬＡＢ－７５３８２６"), conforming_relations())
        self.assertEqual("pass", result["verdict"])

    def test_a_missing_material_number_field_is_rejected(self):
        facts = [f for f in conforming_facts() if not (f["name"] == "material_number" and f["ref"] == "ev-pkg")]
        facts.append(fact("material_number", status="absent", ref=""))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("material_number_missing", result["reason_code"])

    def test_package_not_submitted_is_a_confirmed_violation(self):
        context = make_context(roles=("certificate_pages",))
        facts = [f for f in conforming_facts() if f["ref"] != "ev-pkg"]
        facts.append(fact("model", status="not_submitted", ref=""))
        facts.append(fact("material_number", status="not_submitted", ref=""))
        result = judge(context, facts, None, missing=["package_photos"])
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("package_not_submitted", result["reason_code"])


class ItemTwoTests(unittest.TestCase):
    def test_fields_on_different_labels_are_rejected(self):
        result = judge(make_context(), conforming_facts(), conforming_relations(same_label=False))
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("fields_on_separate_labels", result["reason_code"])

    def test_an_unknown_same_label_relation_is_ambiguous(self):
        result = judge(make_context(), conforming_facts(), {})
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("applicability", "applicability")
        self.assertEqual("applicable", result["applicability"])
        self.assertEqual("same_label_unknown", result["reason_code"])

    def test_an_unknown_carrier_is_ambiguous(self):
        relations = conforming_relations()
        del relations["carrier"]
        result = judge(make_context(), conforming_facts(), relations)
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("carrier_unknown", result["reason_code"])

    def test_a_tag_with_an_unknown_size_is_ambiguous_but_still_applicable(self):
        context = make_context(size_mm=None)
        result = judge(context, conforming_facts(), conforming_relations(carrier="attached_tag"))
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("applicable", result["applicability"])
        self.assertEqual("package_size_unknown", result["reason_code"])

    def test_a_tag_without_a_visible_connection_is_rejected(self):
        result = judge(make_context(size_mm=79), conforming_facts(),
                       conforming_relations(carrier="attached_tag", link=False))
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("tag_connection_not_visible", result["reason_code"])

    def test_a_tag_with_a_visible_connection_passes_under_both_versions(self):
        for version in ("3.0", "3.1"):
            with self.subTest(version=version):
                context = make_context(version=version, size_mm=79)
                result = judge(context, conforming_facts(), conforming_relations(carrier="attached_tag"))
                self.assertEqual("pass", result["verdict"])


class ItemThreeTests(unittest.TestCase):
    def test_a_certificate_number_different_from_the_package_is_rejected(self):
        result = judge(make_context(), conforming_facts(certificate_number="QLAB-111111"),
                       conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("certificate_number_mismatch", result["reason_code"])

    def test_a_different_number_is_not_reported_as_a_material_conflict(self):
        result = judge(make_context(), conforming_facts(certificate_number="QLAB-111111"),
                       conforming_relations())
        self.assertNotEqual("material_number_conflict", result["reason_code"])

    def test_a_covered_model_without_the_declared_model_is_rejected(self):
        facts = conforming_facts()
        facts = [f for f in facts if f["name"] != "covered_models"]
        facts.append(fact("covered_models", value="EDU-900", ref="ev-cert"))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("covered_model_not_covered", result["reason_code"])

    def test_a_wildcard_covered_model_is_rejected(self):
        facts = [f for f in conforming_facts() if f["name"] != "covered_models"]
        facts.append(fact("covered_models", value="EDU-*", ref="ev-cert"))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("covered_model_wildcard", result["reason_code"])

    def test_a_series_abbreviation_is_rejected(self):
        facts = [f for f in conforming_facts() if f["name"] != "covered_models"]
        facts.append(fact("covered_models", value="EDU 系列", ref="ev-cert"))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("covered_model_wildcard", result["reason_code"])

    def test_the_certificate_material_number_is_used_when_certificate_no_is_absent(self):
        # B 目前把证明页的“材料编号”抽成 material_number，A 按材料角色取用。
        result = judge(make_context(), conforming_facts(), conforming_relations())
        self.assertEqual("pass", result["verdict"])

    def test_no_certificate_material_is_a_confirmed_violation(self):
        context = make_context(roles=("package_photos",))
        facts = [f for f in conforming_facts() if f["ref"] != "ev-cert"]
        result = judge(context, facts, conforming_relations(), missing=["certificate_pages"])
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("certificate_not_submitted", result["reason_code"])


class ItemFourTests(unittest.TestCase):
    def _with_dates(self, start, end, review_date="2026-01-31"):
        facts = [f for f in conforming_facts() if f["name"] not in ("valid_from", "valid_to")]
        facts.append(fact("valid_from", value=start, ref="ev-cert"))
        facts.append(fact("valid_to", value=end, ref="ev-cert"))
        return judge(make_context(review_date=review_date), facts, conforming_relations())

    def test_an_impossible_calendar_day_is_rejected(self):
        result = self._with_dates("2029-01-01", "2029-02-30")
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("validity_invalid_date", result["reason_code"])

    def test_the_review_date_may_equal_the_end_date(self):
        result = self._with_dates("2026-01-01", "2026-01-31", review_date="2026-01-31")
        self.assertEqual("pass", result["verdict"])

    def test_the_review_date_may_equal_the_start_date(self):
        result = self._with_dates("2026-01-31", "2026-12-31", review_date="2026-01-31")
        self.assertEqual("pass", result["verdict"])

    def test_a_review_date_outside_the_period_is_rejected(self):
        result = self._with_dates("2026-02-01", "2026-12-31", review_date="2026-01-31")
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("validity_not_in_period", result["reason_code"])

    def test_start_after_end_is_rejected(self):
        result = self._with_dates("2029-07-12", "2029-01-01")
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("validity_order_invalid", result["reason_code"])

    def test_an_unreadable_date_is_ambiguous(self):
        facts = [f for f in conforming_facts() if f["name"] != "valid_to"]
        facts.append(fact("valid_to", status="unreadable", ref="ev-cert"))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("validity_unreadable", result["reason_code"])

    def test_a_missing_validity_field_is_rejected(self):
        facts = [f for f in conforming_facts() if f["name"] != "valid_from"]
        facts.append(fact("valid_from", status="absent", ref=""))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("validity_field_missing", result["reason_code"])


class ConflictTests(unittest.TestCase):
    def test_two_labelled_numbers_on_one_package_are_ambiguous_when_both_are_valid(self):
        context = make_context(roles=("package_photos", "tag_photos", "certificate_pages"))
        facts = conforming_facts() + [fact("material_number", value="QLAB-999999", ref="ev-tag")]
        result = judge(context, facts, conforming_relations())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("material_number_conflict", result["reason_code"])

    def test_a_voided_old_label_does_not_create_a_conflict(self):
        context = make_context(roles=("package_photos", "tag_photos", "certificate_pages"))
        facts = conforming_facts() + [
            fact("material_number", value="QLAB-111111", ref="ev-tag"),
            fact("void_mark", value="true", ref="ev-tag"),
        ]
        result = judge(context, facts, conforming_relations())
        self.assertEqual("pass", result["verdict"])

    def test_only_a_voided_label_cannot_satisfy_the_requirement(self):
        context = make_context(roles=("tag_photos", "certificate_pages"))
        facts = [
            f for f in conforming_facts() if f["ref"] != "ev-pkg"
        ] + [
            fact("model", value="EDU-753", ref="ev-tag"),
            fact("material_number", value="QLAB-753826", ref="ev-tag"),
            fact("void_mark", value="true", ref="ev-tag"),
        ]
        result = judge(context, facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("valid_label_missing", result["reason_code"])

    def test_a_conflict_wins_over_an_otherwise_confirmed_violation(self):
        context = make_context(roles=("package_photos", "tag_photos", "certificate_pages"))
        facts = conforming_facts(number="QLAB-12345") + [
            fact("material_number", value="QLAB-999999", ref="ev-tag"),
        ]
        result = judge(context, facts, conforming_relations())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("material_number_conflict", result["reason_code"])


class PriorityTests(unittest.TestCase):
    def test_a_confirmed_reject_beats_an_unreadable_field(self):
        facts = [f for f in conforming_facts() if f["name"] != "covered_models"]
        facts.append(fact("covered_models", value="EDU-900", ref="ev-cert"))
        facts.append(fact("void_mark", status="unreadable", ref="ev-cert"))
        result = judge(make_context(), facts, conforming_relations())
        self.assertEqual("reject", result["verdict"])
        self.assertEqual("covered_model_not_covered", result["reason_code"])

    def test_the_order_of_facts_and_materials_never_changes_the_verdict(self):
        context = make_context(roles=("package_photos", "certificate_pages"))
        facts = conforming_facts()
        baseline = judge(context, facts, conforming_relations())
        reversed_facts = list(reversed(facts))
        reversed_context = dict(context, materials=list(reversed(context["materials"])))
        for field in ("verdict", "applicability", "reason_code", "reason", "evidence_refs"):
            with self.subTest(field=field):
                self.assertEqual(
                    baseline[field],
                    judge(reversed_context, reversed_facts, conforming_relations())[field],
                )


def object_fact(key, value, object_id, status="observed", ref="ev-pkg"):
    """A v1.1 fact: it names the object (label / certificate) it was read from."""
    return {
        "fact_id": "f-%s-%s" % (key, object_id),
        "key": key,
        "status": status,
        "value": value,
        "object_id": object_id,
        "evidence_refs": [ref] if ref else [],
    }


def package_objects(label_ids=("pkg_label",)):
    objects = [{"object_id": "pkg", "kind": "package", "evidence_refs": ["ev-pkg"]}]
    for label_id in label_ids:
        objects.append({"object_id": label_id, "kind": "label", "evidence_refs": ["ev-pkg"]})
    objects.append({"object_id": "tag", "kind": "tag", "evidence_refs": ["ev-tag"]})
    objects.append({"object_id": "cert", "kind": "certificate", "evidence_refs": ["ev-cert"]})
    return objects


def certificate_facts(number="QLAB-753826"):
    return [
        object_fact("certificate_no", number, "cert", ref="ev-cert"),
        object_fact("covered_models", "EDU-753", "cert", ref="ev-cert"),
        object_fact("valid_from", "2029-01-01", "cert", ref="ev-cert"),
        object_fact("valid_to", "2029-07-12", "cert", ref="ev-cert"),
    ]


def label_facts(label_ids=("pkg_label",), numbers=None, voided=()):
    numbers = numbers or {"pkg_label": "QLAB-753826"}
    facts = []
    for label_id in label_ids:
        if label_id in numbers:
            facts.append(object_fact("model", "EDU-753", label_id))
            facts.append(object_fact("material_number", numbers[label_id], label_id))
        if label_id in voided:
            facts.append(object_fact("void_mark", "true", label_id))
    return facts


def v11_relations(label_ids=("pkg_label",), carrier="tag", link_status="observed"):
    relations = []
    for label_id in label_ids:
        relations.append({
            "kind": "label_on_carrier",
            "from_object_id": label_id,
            "to_object_id": carrier,
            "status": "observed",
            "evidence_refs": ["ev-pkg"],
        })
    if carrier == "tag":
        relations.append({
            "kind": "tag_attached_to_package",
            "from_object_id": "tag",
            "to_object_id": "pkg",
            "status": link_status,
            "evidence_refs": ["ev-tag"],
        })
    return relations


class ObjectLayerTests(unittest.TestCase):
    """v1.1: facts name their label object, so "same label" is checkable."""

    def _judge(self, version="3.1", size=79, label_ids=("pkg_label",), carrier="tag",
               link_status="observed", numbers=None, voided=(), artifact=None, facts=None):
        context = make_context(version=version, size_mm=size)
        if facts is None:
            facts = label_facts(label_ids, numbers, voided) + certificate_facts()
        return judge(
            context, facts, v11_relations(label_ids, carrier, link_status),
            objects=package_objects(label_ids), artifact=artifact,
        )

    def test_model_and_number_on_one_label_with_a_connected_tag_pass(self):
        result = self._judge()
        self.assertEqual("pass", result["verdict"], result["reason"])
        self.assertEqual("requirements_met", result["reason_code"])

    def test_two_labels_each_carrying_half_of_item_one_are_rejected(self):
        facts = [
            object_fact("model", "EDU-753", "left_label"),
            object_fact("material_number", "QLAB-753826", "right_label"),
        ] + certificate_facts()
        result = self._judge(
            version="3.0", size=150, label_ids=("left_label", "right_label"),
            carrier="pkg", facts=facts,
        )
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("fields_on_separate_labels", result["reason_code"])

    def test_an_unconfirmed_tag_connection_is_ambiguous(self):
        result = self._judge(link_status="unknown")
        self.assertEqual("ambiguous", result["verdict"], result["reason"])
        self.assertEqual("tag_connection_unknown", result["reason_code"])

    def test_b_side_carrier_fact_wins_over_the_label_endpoint(self):
        # 同一张图上 B 可能既发 label_on_carrier(label -> package)，又发 carrier 关系
        # 事实 = attached_tag（图上能看到附签连接线）。抽取阶段的关系事实是 B 的直接
        # 观测结论，优先级高于从端点类型反推的载体；否则 3.1 的“不得用附签”会漏判。
        facts = label_facts() + certificate_facts() + [
            object_fact("carrier", "attached_tag", "pkg", ref="ev-pkg"),
        ]
        result = self._judge(version="3.1", size=90, carrier="pkg", facts=facts)
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("tag_not_allowed", result["reason_code"])

    def test_package_label_without_a_carrier_fact_ignores_the_threshold(self):
        facts = label_facts() + certificate_facts() + [
            object_fact("carrier", "outer_package", "pkg", ref="ev-pkg"),
        ]
        result = self._judge(version="3.1", size=90, carrier="pkg", facts=facts)
        self.assertEqual("pass", result["verdict"], result["reason"])
        self.assertEqual("requirements_met", result["reason_code"])

    def test_a_voided_label_cannot_satisfy_item_one(self):
        result = self._judge(voided=("pkg_label",))
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("valid_label_missing", result["reason_code"])

    def test_a_valid_label_beside_a_voided_old_label_on_one_page_still_passes(self):
        # 同一张实拍图上并排贴着新的有效标签和作废旧标签：作废只对该标签对象生效，
        # 按页面（material）作废会把有效标签一起排除，误判 reject。
        facts = label_facts(
            ("new_label", "old_label"),
            {"new_label": "QLAB-753826", "old_label": "QLAB-111111"},
            voided=("old_label",),
        ) + certificate_facts()
        result = self._judge(
            version="3.0", size=150, label_ids=("new_label", "old_label"),
            carrier="pkg", facts=facts,
        )
        self.assertEqual("pass", result["verdict"], result["reason"])
        self.assertEqual("requirements_met", result["reason_code"])

    def test_an_unreadable_model_does_not_hide_a_confirmed_number_violation(self):
        # 型号被遮挡只是「未知」，材料编号已确认形态非法是「不满足」；总则要求
        # 确证的不满足项优先，不能被另一个字段的未知降级成 ambiguous。
        facts = [
            object_fact("model", None, "pkg_label", status="unreadable"),
            object_fact("material_number", "QLAB-75382", "pkg_label"),
        ] + certificate_facts()
        result = self._judge(version="3.0", size=150, carrier="pkg", facts=facts)
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("material_number_invalid", result["reason_code"])

    def test_a_permitted_tag_with_an_unconfirmed_connection_is_ambiguous(self):
        # 90 mm 在 3.0 下允许用附签，但连接关系无法确认 -> 证据不足，不是 reject。
        result = self._judge(version="3.0", size=90, link_status="unknown")
        self.assertEqual("ambiguous", result["verdict"], result["reason"])
        self.assertEqual("tag_connection_unknown", result["reason_code"])

    def test_a_ninety_millimetre_tag_passes_under_3_0(self):
        result = self._judge(version="3.0", size=90)
        self.assertEqual("pass", result["verdict"], result["reason"])

    def test_a_ninety_millimetre_tag_is_rejected_under_3_1(self):
        result = self._judge(version="3.1", size=90)
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("tag_not_allowed", result["reason_code"])

    def test_a_seventy_nine_millimetre_tag_passes_under_both_versions(self):
        for version in ("3.0", "3.1"):
            with self.subTest(version=version):
                result = self._judge(version=version, size=79)
                self.assertEqual("pass", result["verdict"], result["reason"])

    def test_a_label_scoped_carrier_fact_wins_over_the_carrier_relation(self):
        # 取信规则：同一对象上，B 的抽取事实 > v1.1 relations 的端点推断。
        facts = label_facts() + certificate_facts() + [
            object_fact("carrier", "attached_tag", "pkg_label", ref="ev-pkg"),
        ]
        result = self._judge(version="3.1", size=90, carrier="pkg", facts=facts)
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("tag_not_allowed", result["reason_code"])

    def test_a_label_scoped_package_fact_overrides_a_tag_relation(self):
        facts = label_facts() + certificate_facts() + [
            object_fact("carrier", "outer_package", "pkg_label", ref="ev-pkg"),
        ]
        result = self._judge(version="3.1", size=90, carrier="tag", facts=facts)
        self.assertEqual("pass", result["verdict"], result["reason"])
        self.assertEqual("requirements_met", result["reason_code"])

    def test_the_threshold_comes_from_the_policy_config(self):
        artifact = make_artifact(
            "3.1", config={"rules": {"B001": {"thresholds_mm": {"3.1": 200}}}},
        )
        result = self._judge(version="3.1", size=150, artifact=artifact)
        self.assertEqual("pass", result["verdict"], result["reason"])

    def test_an_unconfigured_threshold_falls_back_to_the_published_default(self):
        artifact = make_artifact("3.1", config={"rules": {"B001": {}}})
        result = self._judge(version="3.1", size=90, artifact=artifact)
        self.assertEqual("reject", result["verdict"], result["reason"])
        self.assertEqual("tag_not_allowed", result["reason_code"])

    def test_the_object_layer_and_the_flat_facts_agree_on_a_conforming_unit(self):
        flat = judge(make_context(version="3.1", size_mm=79), conforming_facts(), conforming_relations(carrier="attached_tag"))
        layered = self._judge()
        self.assertEqual(flat["verdict"], layered["verdict"])
        self.assertEqual(flat["reason_code"], layered["reason_code"])


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "Set O2_OFFICIAL_DIR for the published validator")
class PublishedValidatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.protocol import Protocol
        cls.protocol = Protocol(Path(os.environ["O2_OFFICIAL_DIR"]).expanduser().resolve())

    def _prediction(self, context, judged, facts):
        return {
            "audit_unit_id": context["audit_unit_id"],
            "rule_id": context["rule_id"],
            "rule_version": context["rule_version"],
            "execution_status": "completed",
            "label": judged["verdict"],
            "applicability": judged["applicability"],
            "reason_code": judged["reason_code"],
            "reason": judged["reason"],
            "evidence": [{
                "material_id": context["materials"][0]["material_id"],
                "page_index": 1,
                "fact": "型号：EDU-753",
                "bbox": [0.1, 0.1, 0.9, 0.2],
            }],
            "artifact_version": "sha256-" + "0" * 64,
            "trace_id": "trace-b001",
            "latency_ms": 0,
            "cost_units": None,
        }

    def test_pass_and_reject_survive_the_official_contract(self):
        cases = (
            ("pass", conforming_facts(), conforming_relations()),
            ("reject", conforming_facts(number="QLAB-75382"), conforming_relations()),
        )
        for expected, facts, relations in cases:
            with self.subTest(expected=expected):
                context = make_context()
                judged = judge(context, facts, relations)
                prediction = self._prediction(context, judged, facts)
                self.assertEqual(expected, judged["verdict"])
                self.assertEqual(
                    [], self.protocol.prediction_errors(prediction, context, "sha256-" + "0" * 64)
                )

    def test_not_applicable_survives_the_official_contract(self):
        context = make_context(category="台灯")
        judged = judge(context, conforming_facts(), conforming_relations())
        prediction = self._prediction(context, judged, [])
        self.assertEqual([], self.protocol.prediction_errors(prediction, context, "sha256-" + "0" * 64))


if __name__ == "__main__":
    unittest.main()
