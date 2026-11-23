"""Unit checks for the F10 boundary judges (R055–R060).

These six rules decide *whether* the rule binds at all (R055 charging products,
R056 multi-pack, R059 practice boxes) or *how far* it can bind when the rule
itself leaves a term undefined (R057 two allowed schemes, R058 prefix chosen by
production date, R060 "smaller practice box"). Each case therefore states the
declared metadata explicitly and keeps the evidence minimal, so a regression
shows up as a wrong verdict rather than a silent "ambiguous".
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

PKG = "mat-package"
PKG_BACK = "mat-package-back"
PKG_2 = "mat-package-2"
PRODUCT = "mat-product"
TAG = "mat-tag"

BOX = [0.20, 0.20, 0.60, 0.26]


def material(material_id, role="package_photos", page=1):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": page,
    }


def make_context(rule_id, *, version="3.0", metadata=None, material_list=None,
                 unit="unit-f10"):
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f10",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": "2029-03-01",
        "metadata": dict(metadata or {}),
        "materials": material_list if material_list is not None else [material(PKG)],
    }


def make_artifact(rule_id, version="3.0"):
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "规则原文"},
        "config": {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"},
    }


def fact(name, value=None, status="observed", ref="ev-1", index=0, object_id=None):
    body = {
        "fact_id": "f-%s-%d" % (name, index),
        "key": name,
        "status": status,
        "value": value,
        "evidence_refs": [ref] if ref else [],
    }
    if object_id is not None:
        body["object_id"] = object_id
    return body


def line_evidence(text, *, material_id=PKG, evidence_id="ev-1", page=1, bbox=BOX):
    role = {
        PKG: "package_photos",
        PKG_BACK: "package_photos",
        PKG_2: "package_photos",
        PRODUCT: "product_photos",
        TAG: "tag_photos",
    }.get(material_id, "package_photos")
    return {
        "evidence_id": evidence_id,
        "source": role,
        "material_id": material_id,
        "page": page,
        "bbox": list(bbox) if bbox is not None else None,
        "location": "字段行",
        "evidence_text": text,
        "confidence": 0.9,
    }


def judge(context, facts=(), evidence=(), missing=(), objects=(), relations=(),
          artifact=None):
    b_result = {
        "schema_version": "team-0.2",
        "unit_id": context["audit_unit_id"],
        "execution_status": "completed",
        "facts": list(facts),
        "objects": list(objects),
        "relations": list(relations),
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


class R055Tests(unittest.TestCase):
    def test_rechargeable_desktop_lamp_with_the_notice_passes(self):
        context = make_context("R055", metadata={"category": "桌面灯", "power_mode": "可充电"})
        result = judge(context, evidence=[line_evidence("充电前阅读说明：首次使用前请充电 8 小时")])
        self.assertEqual(("pass", "charging_notice_present"), verdict(result))

    def test_rechargeable_desktop_lamp_without_the_notice_is_rejected(self):
        context = make_context("R055", metadata={"category": "桌面灯", "power_mode": "可充电"})
        result = judge(context, evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("reject", "charging_notice_missing"), verdict(result))

    def test_another_category_is_not_applicable(self):
        context = make_context("R055", metadata={"category": "练习收纳盒", "power_mode": "可充电"})
        result = judge(context, evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_another_power_mode_is_not_applicable(self):
        context = make_context("R055", metadata={"category": "桌面灯", "power_mode": "干电池"})
        result = judge(context, evidence=[line_evidence("充电前阅读说明：请先充电")])
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))

    def test_missing_power_mode_is_ambiguous(self):
        context = make_context("R055", metadata={"category": "桌面灯"})
        result = judge(context, evidence=[line_evidence("充电前阅读说明：请先充电")])
        self.assertEqual(("ambiguous", "applicability_unknown"), verdict(result))

    def test_masked_notice_is_ambiguous(self):
        context = make_context("R055", metadata={"category": "桌面灯", "power_mode": "可充电"})
        result = judge(context, evidence=[line_evidence("充电前阅读说明：{MASK}")])
        self.assertEqual(("ambiguous", "charging_notice_unreadable"), verdict(result))


class R056Tests(unittest.TestCase):
    def test_multi_pack_with_a_contents_list_passes(self):
        context = make_context("R056", metadata={"declared_quantity": 3})
        result = judge(context, evidence=[line_evidence("内含物清单：灯体 ×1、说明书 ×1")])
        self.assertEqual(("pass", "contents_list_present"), verdict(result))

    def test_multi_pack_without_a_contents_list_is_rejected(self):
        context = make_context("R056", metadata={"declared_quantity": 2})
        result = judge(context, evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("reject", "contents_list_missing"), verdict(result))

    def test_single_pack_is_not_applicable(self):
        context = make_context("R056", metadata={"declared_quantity": 1})
        result = judge(context, evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_missing_quantity_is_ambiguous(self):
        context = make_context("R056")
        result = judge(context, evidence=[line_evidence("内含物清单：灯体 ×1")])
        self.assertEqual(("ambiguous", "declared_quantity_unknown"), verdict(result))

    def test_non_integer_quantity_is_ambiguous(self):
        context = make_context("R056", metadata={"declared_quantity": 1.5})
        result = judge(context, evidence=[line_evidence("内含物清单：灯体 ×1")])
        self.assertEqual(("ambiguous", "declared_quantity_invalid"), verdict(result))


class R057Tests(unittest.TestCase):
    """材料编号：包装方案与附签方案各自完整，不允许拼接。"""

    def _two_sided(self, metadata=None):
        return make_context(
            "R057", metadata=metadata,
            material_list=[material(PKG), material(TAG, "tag_photos")],
        )

    def test_number_on_the_package_passes(self):
        result = judge(self._two_sided(),
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("pass", "number_on_package"), verdict(result))

    def test_number_on_a_connected_tag_passes(self):
        result = judge(
            self._two_sided(),
            evidence=[line_evidence("材料编号：QLAB-753826", material_id=TAG,
                                    evidence_id="ev-tag")],
            facts=[fact("tag_link_visible", True, ref="ev-tag")],
        )
        self.assertEqual(("pass", "number_on_attached_tag"), verdict(result))

    def test_number_on_a_detached_tag_is_rejected(self):
        result = judge(
            self._two_sided(),
            evidence=[line_evidence("材料编号：QLAB-753826", material_id=TAG,
                                    evidence_id="ev-tag")],
            relations=[{
                "kind": "tag_attached_to_package",
                "from_object_id": "tag",
                "to_object_id": "pkg",
                "status": "absent",
                "evidence_refs": ["ev-tag"],
            }],
        )
        self.assertEqual(("reject", "tag_detached"), verdict(result))

    def test_unknown_tag_connection_is_ambiguous(self):
        result = judge(
            self._two_sided(),
            evidence=[line_evidence("材料编号：QLAB-753826", material_id=TAG,
                                    evidence_id="ev-tag")],
        )
        self.assertEqual(("ambiguous", "tag_connection_unknown"), verdict(result))

    def test_no_number_anywhere_is_rejected(self):
        result = judge(self._two_sided(), evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("reject", "material_number_missing"), verdict(result))

    def test_masked_number_is_ambiguous(self):
        result = judge(self._two_sided(),
                       evidence=[line_evidence("材料编号：{MASK}")])
        self.assertEqual(("ambiguous", "material_number_unreadable"), verdict(result))

    def test_two_different_numbers_on_the_package_are_a_conflict(self):
        context = make_context(
            "R057", material_list=[material(PKG), material(PKG_2)],
        )
        result = judge(
            context,
            evidence=[
                line_evidence("材料编号：QLAB-753826", evidence_id="ev-1"),
                line_evidence("材料编号：QLAB-753827", material_id=PKG_2,
                              evidence_id="ev-2"),
            ],
        )
        self.assertEqual(("ambiguous", "material_number_conflict"), verdict(result))


class R058Tests(unittest.TestCase):
    def _run(self, production_date, model):
        metadata = {"production_date": production_date} if production_date else {}
        context = make_context("R058", metadata=metadata)
        return judge(context, evidence=[line_evidence("型号：%s" % model)])

    def test_before_the_epoch_requires_the_old_prefix(self):
        self.assertEqual(("pass", "model_prefix_valid"),
                         verdict(self._run("2025-12-31", "OLD-EDU-753")))

    def test_on_the_epoch_requires_the_new_prefix(self):
        self.assertEqual(("pass", "model_prefix_valid"),
                         verdict(self._run("2026-01-01", "NEW-EDU-753")))

    def test_new_prefix_before_the_epoch_is_rejected(self):
        self.assertEqual(("reject", "model_prefix_mismatch"),
                         verdict(self._run("2025-06-01", "NEW-EDU-753")))

    def test_old_prefix_on_the_epoch_is_rejected(self):
        self.assertEqual(("reject", "model_prefix_mismatch"),
                         verdict(self._run("2026-01-01", "OLD-EDU-753")))

    def test_prefix_comparison_is_case_sensitive(self):
        self.assertEqual(("reject", "model_prefix_mismatch"),
                         verdict(self._run("2026-01-01", "new-EDU-753")))

    def test_missing_production_date_is_ambiguous(self):
        self.assertEqual(("ambiguous", "production_date_unknown"),
                         verdict(self._run(None, "NEW-EDU-753")))

    def test_impossible_production_date_is_ambiguous(self):
        self.assertEqual(("ambiguous", "production_date_invalid"),
                         verdict(self._run("2028-02-30", "NEW-EDU-753")))


class R059Tests(unittest.TestCase):
    def _context(self, color="白色", practice=True):
        metadata = {"is_practice_box": practice}
        if color is not None:
            metadata["declared_color_name"] = color
        return make_context(
            "R059", metadata=metadata,
            material_list=[material(PRODUCT, "product_photos")],
        )

    def _run(self, color="白色", practice=True, evidence=()):
        return judge(self._context(color, practice),
                     evidence=list(evidence) or [
                         line_evidence("空心圆：有", material_id=PRODUCT),
                     ])

    def test_non_blue_practice_box_with_the_mark_passes(self):
        self.assertEqual(("pass", "hollow_circle_present"), verdict(self._run()))

    def test_non_blue_practice_box_without_the_mark_is_rejected(self):
        result = self._run(evidence=[
            line_evidence("空心圆：无", material_id=PRODUCT),
        ])
        self.assertEqual(("reject", "hollow_circle_missing"), verdict(result))

    def test_absent_mark_is_rejected(self):
        result = self._run(evidence=[line_evidence("型号：EDU-753", material_id=PRODUCT)])
        self.assertEqual(("reject", "hollow_circle_missing"), verdict(result))

    def test_blue_practice_box_is_self_contradictory(self):
        result = self._run(color="蓝色")
        self.assertEqual(("ambiguous", "conflicting_requirements"), verdict(result))

    def test_non_practice_box_is_not_applicable(self):
        result = self._run(practice=False)
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_missing_scenario_is_ambiguous(self):
        context = make_context(
            "R059", metadata={"declared_color_name": "白色"},
            material_list=[material(PRODUCT, "product_photos")],
        )
        result = judge(context, evidence=[line_evidence("空心圆：有", material_id=PRODUCT)])
        self.assertEqual(("ambiguous", "practice_scenario_unknown"), verdict(result))

    def test_missing_color_is_ambiguous(self):
        result = self._run(color=None)
        self.assertEqual(("ambiguous", "color_unknown"), verdict(result))


class R060Tests(unittest.TestCase):
    def _run(self, model="EDU-753", carrier=None, extra_facts=(), objects=(),
             relations=(), material_list=None):
        facts = [fact("model", model, ref="ev-1")] if model else []
        if carrier is not None:
            facts.append(fact("carrier", carrier, ref="ev-1"))
        facts.extend(extra_facts)
        context = make_context("R060", material_list=material_list)
        evidence = [line_evidence("型号：%s" % model)] if model else [
            line_evidence("批次：P53"),
        ]
        return judge(context, facts=facts, evidence=evidence, objects=objects,
                     relations=relations)

    def test_model_on_the_outer_package_passes(self):
        self.assertEqual(("pass", "model_on_package"),
                         verdict(self._run(carrier="outer_package")))

    def test_model_only_on_a_tag_is_ambiguous(self):
        self.assertEqual(("ambiguous", "smaller_threshold_undefined"),
                         verdict(self._run(carrier="attached_tag")))

    def test_readable_model_without_a_carrier_is_ambiguous(self):
        self.assertEqual(("ambiguous", "carrier_unknown"), verdict(self._run()))

    def test_masked_model_is_ambiguous(self):
        context = make_context("R060")
        result = judge(context, evidence=[line_evidence("型号：{MASK}")])
        self.assertEqual(("ambiguous", "model_unreadable"), verdict(result))

    def test_no_model_anywhere_is_rejected(self):
        result = judge(make_context("R060"),
                       evidence=[line_evidence("批次：P53")])
        self.assertEqual(("reject", "model_missing"), verdict(result))

    def test_no_package_material_is_ambiguous(self):
        result = self._run(material_list=[])
        self.assertEqual(("ambiguous", "package_not_submitted"), verdict(result))

    def test_carrier_can_come_from_the_object_layer(self):
        objects = [
            {"object_id": "lbl", "kind": "label", "evidence_refs": ["ev-1"]},
            {"object_id": "box", "kind": "package", "evidence_refs": ["ev-1"]},
        ]
        relations = [{
            "kind": "label_on_carrier",
            "from_object_id": "lbl",
            "to_object_id": "box",
            "status": "observed",
            "evidence_refs": ["ev-1"],
        }]
        result = self._run(extra_facts=[fact("model", "EDU-753", ref="ev-1",
                                            object_id="lbl")],
                           objects=objects, relations=relations)
        self.assertEqual(("pass", "model_on_package"), verdict(result))


class VersionIsolationTests(unittest.TestCase):
    def test_unsupported_version_raises_a_legal_error(self):
        result = judge(make_context("R055", version="9.9"))
        self.assertEqual("error", result.get("execution_status"))
        self.assertEqual("rule_version_unsupported", result.get("error_code"))
        self.assertNotIn("verdict", result)


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "O2_OFFICIAL_DIR is not set")
class R060PublicCaseTests(unittest.TestCase):
    """Gold regression for the four public R060 units.

    The public evidence keeps only the OCR text lines: whether the model line was
    printed on the box or attached on a tag is a picture-level fact that B reports
    separately (``carrier`` / ``label_on_carrier``). A therefore answers
    "ambiguous" for DEV-56 and DEV-57 — the two cases whose verdict depends on
    that missing signal — and matches the gold wherever the verdict does not
    depend on it (DEV-58 no model, DEV-59 unreadable model).
    """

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
            if item.get("rule_id") == "R060" and item["audit_unit_id"] in self.gold
        ]

    def _run(self, item, gold):
        material_list = [
            material(entry["material_id"], entry.get("role", "package_photos"),
                     entry.get("page_index", 1))
            for entry in item["materials"]
        ]
        evidence = []
        for block in gold["evidence"]:
            for index, fact_block in enumerate(block.get("visible_facts") or []):
                text = fact_block.get("text") or ""
                if not fact_block.get("readable", True) and "{MASK}" not in text:
                    text = "{MASK}"
                evidence.append(line_evidence(
                    text, material_id=block["material_id"],
                    evidence_id="ev-%s-%d" % (block["material_id"], index),
                    page=block.get("page_index", 1),
                    bbox=fact_block.get("bbox"),
                ))
        context = make_context(
            item["rule_id"], metadata=item.get("metadata") or {},
            material_list=material_list, unit=item["audit_unit_id"],
        )
        return judge(context, evidence=evidence)

    def test_public_cases_report_the_expected_verdicts(self):
        cases = sorted(self._cases(),
                       key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"])
        self.assertEqual(4, len(cases))
        actual = [verdict(self._run(item, self.gold[item["audit_unit_id"]])) for item in cases]
        self.assertEqual(
            [
                ("ambiguous", "carrier_unknown"),
                ("ambiguous", "carrier_unknown"),
                ("reject", "model_missing"),
                ("ambiguous", "model_unreadable"),
            ],
            actual,
        )

    def test_two_cases_match_the_gold_label(self):
        """DEV-58/59 的结论不依赖载体信号，必须与 gold 一致。"""
        labels = []
        for item in sorted(self._cases(),
                           key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"]):
            gold = self.gold[item["audit_unit_id"]]
            if gold["case_group"] in ("DEV-58", "DEV-59"):
                labels.append(self._run(item, gold).get("verdict"))
        self.assertEqual(["reject", "ambiguous"], labels)


if __name__ == "__main__":
    unittest.main()
