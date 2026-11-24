"""Unit checks for the F04 placement judges (R019–R024).

These rules ask *where* a field sits: which declared face it appears on, which
kind of material carries it, whether two fields share one label, and whether a
declared opening cut line crosses a field box. Every case therefore builds the
material context (``face_id`` / ``is_standard_front_view``), the evidence boxes
and — for R021 — the object layer explicitly, so a regression surfaces as a
wrong verdict instead of a silent "ambiguous".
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
PKG_NO_FACE = "mat-package-no-face"
PRODUCT = "mat-product"
TAG = "mat-tag"

FRONT_BOX = [0.20, 0.20, 0.60, 0.26]
NUMBER_BOX = [0.20, 0.30, 0.60, 0.36]


def material(material_id, role="package_photos", page=1):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": page,
    }


def make_context(rule_id, *, version="3.0", metadata=None, material_list=None,
                 unit="unit-f04"):
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f04",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": "2029-03-01",
        "metadata": dict(metadata or {}),
        "materials": material_list if material_list is not None else [material(PKG)],
    }


def context_metadata(front=PKG, back=None, product=None, **extra):
    """Declared per-material context plus extra metadata keys."""
    mapping = {}
    if front is not None:
        mapping[front] = {
            "face_id": "front",
            "source_type": "photo",
            "is_standard_front_view": True,
        }
    if back is not None:
        mapping[back] = {"face_id": "back", "source_type": "photo"}
    if product is not None:
        mapping[product] = {"face_id": "front", "source_type": "photo"}
    metadata = {"material_context": mapping}
    metadata.update(extra)
    return metadata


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


def line_evidence(text, *, material_id=PKG, evidence_id="ev-1", page=1,
                  bbox=FRONT_BOX):
    role = {
        PKG: "package_photos",
        PKG_BACK: "package_photos",
        PKG_NO_FACE: "package_photos",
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


def label_object(object_id, ref="ev-1"):
    return {"object_id": object_id, "kind": "label", "evidence_refs": [ref]}


class R019Tests(unittest.TestCase):
    def test_model_on_the_package_front_passes(self):
        context = make_context("R019", metadata=context_metadata())
        result = judge(context, facts=[fact("model", "EDU-753")],
                       evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("pass", "model_on_front"), verdict(result))

    def test_model_only_on_the_back_is_rejected(self):
        context = make_context(
            "R019", metadata=context_metadata(front=PKG, back=PKG_BACK),
            material_list=[material(PKG), material(PKG_BACK)],
        )
        result = judge(context, facts=[fact("model", "EDU-753", ref="ev-back")],
                       evidence=[line_evidence("型号：EDU-753",
                                               material_id=PKG_BACK,
                                               evidence_id="ev-back")])
        self.assertEqual(("reject", "model_not_on_front"), verdict(result))

    def test_missing_front_view_is_ambiguous(self):
        context = make_context(
            "R019", metadata=context_metadata(front=None, back=PKG_BACK),
            material_list=[material(PKG_BACK)],
        )
        result = judge(context, facts=[fact("model", "EDU-753")],
                       evidence=[line_evidence("型号：EDU-753", material_id=PKG_BACK)])
        self.assertEqual(("ambiguous", "front_view_missing"), verdict(result))

    def test_unreadable_model_is_ambiguous(self):
        context = make_context("R019", metadata=context_metadata())
        result = judge(context, facts=[fact("model", None, status="unreadable")])
        self.assertEqual(("ambiguous", "model_unreadable"), verdict(result))

    def test_package_material_without_a_face_is_ambiguous(self):
        context = make_context(
            "R019", metadata=context_metadata(),
            material_list=[material(PKG), material(PKG_NO_FACE)],
        )
        result = judge(context, facts=[fact("model", "EDU-753", ref="ev-no-face")],
                       evidence=[line_evidence("型号：EDU-753",
                                               material_id=PKG_NO_FACE,
                                               evidence_id="ev-no-face")])
        self.assertEqual(("ambiguous", "face_unknown"), verdict(result))


class R020Tests(unittest.TestCase):
    def test_serial_on_the_product_passes(self):
        context = make_context(
            "R020", metadata=context_metadata(product=PRODUCT),
            material_list=[material(PKG), material(PRODUCT, "product_photos")],
        )
        result = judge(context, facts=[fact("serial_number", "SN-0001", ref="ev-prod")],
                       evidence=[line_evidence("序列号：SN-0001",
                                               material_id=PRODUCT,
                                               evidence_id="ev-prod")])
        self.assertEqual(("pass", "serial_on_product"), verdict(result))

    def test_serial_only_on_the_packaging_is_rejected(self):
        context = make_context("R020", metadata=context_metadata())
        result = judge(context, facts=[fact("serial_number", "SN-0001")],
                       evidence=[line_evidence("序列号：SN-0001")])
        self.assertEqual(("reject", "serial_on_packaging"), verdict(result))

    def test_unreadable_serial_is_ambiguous(self):
        context = make_context("R020", metadata=context_metadata())
        result = judge(context, facts=[fact("serial_number", None, status="unreadable")])
        self.assertEqual(("ambiguous", "serial_number_unreadable"), verdict(result))

    def test_missing_serial_is_ambiguous(self):
        context = make_context("R020", metadata=context_metadata())
        result = judge(context)
        self.assertEqual(("ambiguous", "serial_number_unknown"), verdict(result))

    def test_unclassified_material_is_ambiguous(self):
        detail = "mat-detail"
        context = make_context(
            "R020", metadata=context_metadata(),
            material_list=[material(PKG), material(detail, "detail_photos")],
        )
        result = judge(context, facts=[fact("serial_number", "SN-0001", ref="ev-detail")],
                       evidence=[line_evidence("序列号：SN-0001",
                                               material_id=detail,
                                               evidence_id="ev-detail")])
        self.assertEqual(("ambiguous", "serial_material_unknown"), verdict(result))


class R021Tests(unittest.TestCase):
    def _context(self):
        return make_context("R021", metadata=context_metadata())

    def test_same_label_fact_passes(self):
        result = judge(self._context(),
                       facts=[fact("model", "EDU-753"),
                              fact("material_number", "QLAB-753826", index=1),
                              fact("same_label", True, index=2)],
                       evidence=[line_evidence("型号：EDU-753；材料编号：QLAB-753826")])
        self.assertEqual(("pass", "same_label_confirmed"), verdict(result))

    def test_separate_labels_are_rejected(self):
        result = judge(self._context(),
                       facts=[fact("model", "EDU-753"),
                              fact("material_number", "QLAB-753826", index=1),
                              fact("same_label", False, index=2)],
                       evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("reject", "fields_on_separate_labels"), verdict(result))

    def test_one_label_object_holding_both_fields_passes(self):
        result = judge(self._context(),
                       facts=[fact("model", "EDU-753", object_id="pkg_label"),
                              fact("material_number", "QLAB-753826", index=1,
                                   object_id="pkg_label")],
                       evidence=[line_evidence("型号：EDU-753；材料编号：QLAB-753826")],
                       objects=[label_object("pkg_label")])
        self.assertEqual(("pass", "same_label_confirmed"), verdict(result))

    def test_two_label_objects_are_rejected(self):
        result = judge(self._context(),
                       facts=[fact("model", "EDU-753", object_id="label-left"),
                              fact("material_number", "QLAB-753826", index=1,
                                   object_id="label-right")],
                       evidence=[line_evidence("型号：EDU-753；材料编号：QLAB-753826")],
                       objects=[label_object("label-left"), label_object("label-right")])
        self.assertEqual(("reject", "fields_on_separate_labels"), verdict(result))

    def test_no_label_signal_is_ambiguous(self):
        result = judge(self._context(),
                       facts=[fact("model", "EDU-753"),
                              fact("material_number", "QLAB-753826", index=1)],
                       evidence=[line_evidence("型号：EDU-753；材料编号：QLAB-753826")])
        self.assertEqual(("ambiguous", "same_label_unknown"), verdict(result))

    def test_label_without_the_model_is_ambiguous_when_structure_unknown(self):
        result = judge(self._context(),
                       facts=[fact("material_number", "QLAB-753826")],
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("ambiguous", "same_label_unknown"), verdict(result))

    def test_fully_readable_label_without_the_model_is_rejected(self):
        result = judge(self._context(),
                       facts=[fact("material_number", "QLAB-753826", object_id="label-1"),
                              fact("same_label", True, index=1)],
                       evidence=[line_evidence("材料编号：QLAB-753826")],
                       objects=[label_object("label-1")])
        self.assertEqual(("reject", "model_missing"), verdict(result))

    def test_label_without_the_material_number_is_rejected(self):
        result = judge(self._context(), facts=[fact("model", "EDU-753")],
                       evidence=[line_evidence("型号：EDU-753")])
        self.assertEqual(("reject", "material_number_missing"), verdict(result))


class R022Tests(unittest.TestCase):
    def _context(self, size, **extra):
        return make_context("R022", metadata=context_metadata(package_longest_edge_mm=size, **extra))

    def _number(self, **kwargs):
        return fact("material_number", "QLAB-753826", **kwargs)

    def test_small_package_allows_the_attached_tag(self):
        result = judge(self._context(79),
                       facts=[self._number(), fact("carrier", "attached_tag", index=1)],
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("pass", "tag_allowed"), verdict(result))

    def test_large_package_on_the_outer_package_passes(self):
        result = judge(self._context(90),
                       facts=[self._number(), fact("carrier", "outer_package", index=1)],
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("pass", "outer_package_ok"), verdict(result))

    def test_large_package_on_an_attached_tag_is_rejected(self):
        result = judge(self._context(90),
                       facts=[self._number(), fact("carrier", "attached_tag", index=1)],
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("reject", "tag_not_allowed"), verdict(result))

    def test_missing_package_size_is_ambiguous(self):
        context = make_context("R022", metadata=context_metadata())
        result = judge(context, facts=[self._number()],
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("ambiguous", "package_size_unknown"), verdict(result))

    def test_unknown_carrier_is_ambiguous(self):
        result = judge(self._context(90), facts=[self._number()],
                       evidence=[line_evidence("材料编号：QLAB-753826")])
        self.assertEqual(("ambiguous", "carrier_unknown"), verdict(result))

    def test_missing_material_number_is_ambiguous(self):
        result = judge(self._context(90), facts=[fact("carrier", "outer_package")])
        self.assertEqual(("ambiguous", "material_number_unknown"), verdict(result))


class R023Tests(unittest.TestCase):
    def _facts(self):
        return [fact("model", "EDU-753", ref="ev-model", object_id="pkg_label"),
                fact("material_number", "QLAB-753826", index=1,
                     ref="ev-number", object_id="pkg_label")]

    def _evidence(self, bbox_for_model=FRONT_BOX, bbox_for_number=NUMBER_BOX):
        return [line_evidence("型号：EDU-753", evidence_id="ev-model",
                              bbox=bbox_for_model),
                line_evidence("材料编号：QLAB-753826", evidence_id="ev-number",
                              bbox=bbox_for_number)]

    def test_no_cut_line_passes(self):
        context = make_context("R023", metadata=context_metadata())
        result = judge(context, facts=self._facts(), evidence=self._evidence())
        self.assertEqual(("pass", "no_cut_line"), verdict(result))

    def test_cut_line_through_a_field_box_is_rejected(self):
        context = make_context("R023", metadata=context_metadata(
            opening_cut_lines=[{"material_id": PKG, "endpoints": [[0.1, 0.23], [0.9, 0.23]]}],
        ))
        result = judge(context, facts=self._facts(), evidence=self._evidence())
        self.assertEqual(("reject", "label_crosses_cut_line"), verdict(result))

    def test_cut_line_through_blank_edge_passes(self):
        context = make_context("R023", metadata=context_metadata(
            opening_cut_lines=[{"material_id": PKG, "endpoints": [[0.1, 0.05], [0.9, 0.05]]}],
        ))
        result = judge(context, facts=self._facts(), evidence=self._evidence())
        self.assertEqual(("pass", "label_clear_of_cut_line"), verdict(result))

    def test_label_with_a_single_field_is_not_applicable(self):
        context = make_context("R023", metadata=context_metadata(
            opening_cut_lines=[{"material_id": PKG, "endpoints": [[0.1, 0.23], [0.9, 0.23]]}],
        ))
        result = judge(context, facts=[fact("model", "EDU-753", ref="ev-model")],
                       evidence=[line_evidence("型号：EDU-753", evidence_id="ev-model")])
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_fields_without_boxes_are_ambiguous(self):
        context = make_context("R023", metadata=context_metadata(
            opening_cut_lines=[{"material_id": PKG, "endpoints": [[0.1, 0.23], [0.9, 0.23]]}],
        ))
        result = judge(context, facts=self._facts(),
                       evidence=self._evidence(bbox_for_model=None,
                                               bbox_for_number=None))
        self.assertEqual(("ambiguous", "field_bbox_unknown"), verdict(result))


class R024Tests(unittest.TestCase):
    def _context(self, standard=True, practice=True):
        metadata = context_metadata(scenario={"is_practice_box": practice})
        if standard:
            metadata["material_context"][PKG]["is_standard_front_view"] = True
        else:
            metadata["material_context"][PKG]["is_standard_front_view"] = False
        return make_context("R024", metadata=metadata)

    def _mark(self, y0, y1):
        return [line_evidence("练习标志", bbox=[0.4, y0, 0.6, y1])]

    def test_mark_in_the_upper_half_passes(self):
        result = judge(self._context(), evidence=self._mark(0.30, 0.40))
        self.assertEqual(("pass", "mark_in_upper_half"), verdict(result))

    def test_mark_centered_on_the_midline_passes(self):
        result = judge(self._context(), evidence=self._mark(0.45, 0.55))
        self.assertEqual(("pass", "mark_in_upper_half"), verdict(result))

    def test_mark_in_the_lower_half_is_rejected(self):
        result = judge(self._context(), evidence=self._mark(0.65, 0.75))
        self.assertEqual(("reject", "mark_in_lower_half"), verdict(result))

    def test_non_standard_view_is_ambiguous(self):
        result = judge(self._context(standard=False), evidence=self._mark(0.30, 0.40))
        self.assertEqual(("ambiguous", "non_standard_view"), verdict(result))

    def test_non_practice_box_is_not_applicable(self):
        result = judge(self._context(practice=False), evidence=self._mark(0.30, 0.40))
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_missing_scenario_is_ambiguous(self):
        context = make_context("R024", metadata=context_metadata())
        result = judge(context, evidence=self._mark(0.30, 0.40))
        self.assertEqual(("ambiguous", "practice_scenario_unknown"), verdict(result))


class VersionIsolationTests(unittest.TestCase):
    def test_unsupported_version_raises_a_legal_error(self):
        result = judge(make_context("R019", version="9.9"))
        self.assertEqual("error", result.get("execution_status"))
        self.assertEqual("rule_version_unsupported", result.get("error_code"))
        self.assertNotIn("verdict", result)


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "O2_OFFICIAL_DIR is not set")
class R021PublicCaseTests(unittest.TestCase):
    """Gold regression for the four public R021 units.

    The public evidence keeps no label boundary, so two fields that sit on
    separate labels and two fields that share one label arrive with the same
    bbox geometry. A therefore answers "ambiguous" for DEV-32/33 (gold says
    pass / reject) and can only match the gold on the cases whose verdict does
    not depend on the label boundary (DEV-34 missing field, DEV-35 unknown).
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
            if item.get("rule_id") == "R021" and item["audit_unit_id"] in self.gold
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
        cases = sorted(self._cases(), key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"])
        self.assertEqual(4, len(cases))
        actual = [verdict(self._run(item, self.gold[item["audit_unit_id"]])) for item in cases]
        self.assertEqual(
            [
                ("ambiguous", "same_label_unknown"),
                ("ambiguous", "same_label_unknown"),
                ("reject", "material_number_missing"),
                ("ambiguous", "same_label_unknown"),
            ],
            actual,
        )

    def test_two_cases_match_the_gold_label(self):
        """DEV-34/35 的结论不依赖标签边界，必须与 gold 一致。"""
        labels = []
        for item in sorted(self._cases(), key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"]):
            gold = self.gold[item["audit_unit_id"]]
            if gold["case_group"] in ("DEV-34", "DEV-35"):
                labels.append(self._run(item, gold).get("verdict"))
        self.assertEqual(["reject", "ambiguous"], labels)


if __name__ == "__main__":
    unittest.main()
