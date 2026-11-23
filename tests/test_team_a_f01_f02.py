"""Unit checks for the F01 / F02 judges (R001–R012).

F01 covers evidence completeness (main view, required faces, certificate pages,
tag connection, occlusion supplements, render files); F02 covers product
identity and model matching.  The public development set only ships gold labels
for R005 and R010 in these two families, so both of those have a public-case
regression class and the rest are written straight from the rule text.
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


def material(material_id, role="package_photos", page=1):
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
    review_date="2029-03-01",
    metadata=None,
    materials=None,
    unit="unit-f01",
):
    if materials is None:
        materials = [material("mat-package")]
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f01",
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


def line_evidence(text, *, material_id="mat-package", evidence_id="ev-1", page=1,
                  role="package_photos"):
    return {
        "evidence_id": evidence_id,
        "source": role,
        "material_id": material_id,
        "page": page,
        "bbox": [0.1, 0.1, 0.9, 0.2],
        "location": "指定视图",
        "evidence_text": text,
        "confidence": 0.9,
    }


def judge(context, facts=(), evidence=(), missing=(), relations=None, objects=None, artifact=None):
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
    if relations:
        b_result["relations"] = list(relations)
    if objects:
        b_result["objects"] = list(objects)
    if artifact is None:
        artifact = make_artifact(context["rule_id"], context["rule_version"])
    return team_a.judge(context, b_result, artifact)


def verdict(result):
    return result.get("verdict"), result.get("reason_code")


class R001MainViewTests(unittest.TestCase):
    """R001: 有外包装须提交可见主面四边界的主视图。"""

    def test_no_package_material_is_rejected(self):
        context = make_context("R001", materials=[])
        self.assertEqual(("reject", "main_view_missing"), verdict(judge(context)))

    def test_visible_boundaries_pass(self):
        facts = [fact("boundary_visible", "true")]
        self.assertEqual(("pass", "main_view_complete"), verdict(judge(make_context("R001"), facts)))

    def test_cropped_boundary_is_rejected(self):
        facts = [fact("boundary_visible", "false")]
        self.assertEqual(("reject", "boundary_cropped"), verdict(judge(make_context("R001"), facts)))

    def test_standard_front_view_without_boundary_signal_is_ambiguous(self):
        context = make_context(
            "R001", metadata={"material_context": {"mat-package": {"is_standard_front_view": True}}},
        )
        self.assertEqual(("ambiguous", "boundary_unknown"), verdict(judge(context)))

    def test_package_without_any_signal_is_ambiguous(self):
        self.assertEqual(("ambiguous", "main_view_unknown"), verdict(judge(make_context("R001"))))


class R002RequiredFacesTests(unittest.TestCase):
    """R002: required_faces 里每个检查面都须有实拍图。"""

    def context(self, faces, materials=None, material_context=None):
        metadata = {"required_faces": faces}
        if material_context:
            metadata["material_context"] = material_context
        return make_context("R002", materials=materials or [
            material("m-front"), material("m-back"),
        ], metadata=metadata)

    def test_all_faces_present_pass(self):
        context = self.context(["front", "back"], material_context={
            "m-front": {"face_id": "front"}, "m-back": {"face_id": "back"},
        })
        self.assertEqual(("pass", "faces_complete"), verdict(judge(context)))

    def test_missing_face_rejected(self):
        context = self.context(["front", "back"], material_context={
            "m-front": {"face_id": "front"}, "m-back": {"face_id": "front"},
        })
        self.assertEqual(("reject", "required_face_missing"), verdict(judge(context)))

    def test_unknown_face_is_ambiguous(self):
        context = self.context(["front", "back"], material_context={
            "m-front": {"face_id": "front"},
        })
        self.assertEqual(("ambiguous", "face_unknown"), verdict(judge(context)))

    def test_missing_declaration_is_ambiguous(self):
        context = make_context("R002")
        context["metadata"] = {}
        self.assertEqual(("ambiguous", "required_faces_unknown"), verdict(judge(context)))


class R003CertificatePagesTests(unittest.TestCase):
    """R003: 第 1 至 N 页齐全且页码可核对。"""

    def context(self, total, pages):
        materials = [material("c-%d" % page, "certificate_pages", page) for page in pages]
        return make_context("R003", materials=materials,
                            metadata={"certificate_total_pages": total})

    def test_all_pages_present_pass(self):
        self.assertEqual(("pass", "pages_complete"), verdict(judge(self.context(3, [1, 2, 3]))))

    def test_missing_page_rejected(self):
        self.assertEqual(
            ("reject", "certificate_page_missing"), verdict(judge(self.context(3, [1, 3]))),
        )

    def test_page_beyond_total_rejected(self):
        self.assertEqual(
            ("reject", "page_out_of_range"), verdict(judge(self.context(2, [1, 2, 3]))),
        )

    def test_missing_total_is_ambiguous(self):
        context = make_context("R003", materials=[material("c-1", "certificate_pages")])
        self.assertEqual(("ambiguous", "total_pages_unknown"), verdict(judge(context)))

    def test_no_certificate_rejected(self):
        context = make_context("R003", metadata={"certificate_total_pages": 2})
        self.assertEqual(("reject", "certificate_not_submitted"), verdict(judge(context)))


class R004TagConnectionTests(unittest.TestCase):
    """R004: 附签须与连接件、包装同图可见。"""

    def relations(self, status):
        return [{
            "kind": "tag_attached_to_package",
            "from_object_id": "tag-1",
            "to_object_id": "pkg-1",
            "status": status,
            "evidence_refs": ["ev-1"],
        }]

    def objects(self):
        return [
            {"object_id": "tag-1", "kind": "tag", "evidence_refs": ["ev-1"]},
            {"object_id": "pkg-1", "kind": "package", "evidence_refs": ["ev-1"]},
        ]

    def test_no_tag_is_not_applicable(self):
        self.assertEqual(
            ("pass", "rule_not_applicable"), verdict(judge(make_context("R004"))),
        )

    def test_observed_connection_pass(self):
        result = judge(make_context("R004"), relations=self.relations("observed"),
                       objects=self.objects())
        self.assertEqual(("pass", "tag_connection_observed"), verdict(result))

    def test_absent_connection_rejected(self):
        result = judge(make_context("R004"), relations=self.relations("absent"),
                       objects=self.objects())
        self.assertEqual(("reject", "tag_detached"), verdict(result))

    def test_unknown_connection_is_ambiguous(self):
        result = judge(make_context("R004"), relations=self.relations("unknown"),
                       objects=self.objects())
        self.assertEqual(("ambiguous", "tag_connection_unknown"), verdict(result))


class R005OcclusionTests(unittest.TestCase):
    """R005: 目标字段被遮挡须补同一字段的无遮挡视图。"""

    def context(self, materials):
        return make_context(
            "R005", materials=materials,
            metadata={"target_field": "型号", "material_context": {
                item["material_id"]: {"face_id": "front"} for item in materials
            }},
        )

    def test_supplement_with_same_number_passes(self):
        context = self.context([material("m-main"), material("m-supp")])
        evidence = [
            line_evidence("型号：{MASK}", material_id="m-main", evidence_id="ev-main"),
            line_evidence("材料编号：QLAB-753826", material_id="m-main", evidence_id="ev-main-n"),
            line_evidence("型号：EDU-753", material_id="m-supp", evidence_id="ev-supp"),
            line_evidence("材料编号：QLAB-753826", material_id="m-supp", evidence_id="ev-supp-n"),
        ]
        self.assertEqual(("pass", "supplement_verified"), verdict(judge(context, evidence=evidence)))

    def test_supplement_with_other_number_rejected(self):
        context = self.context([material("m-main"), material("m-supp")])
        evidence = [
            line_evidence("型号：{MASK}", material_id="m-main", evidence_id="ev-main"),
            line_evidence("材料编号：QLAB-753826", material_id="m-main", evidence_id="ev-main-n"),
            line_evidence("型号：EDU-753", material_id="m-supp", evidence_id="ev-supp"),
            line_evidence("材料编号：QLAB-753827", material_id="m-supp", evidence_id="ev-supp-n"),
        ]
        self.assertEqual(("reject", "supplement_mismatch"), verdict(judge(context, evidence=evidence)))

    def test_supplement_with_unreadable_number_is_ambiguous(self):
        context = self.context([material("m-main"), material("m-supp")])
        evidence = [
            line_evidence("型号：{MASK}", material_id="m-main", evidence_id="ev-main"),
            line_evidence("材料编号：QLAB-753826", material_id="m-main", evidence_id="ev-main-n"),
            line_evidence("型号：EDU-753", material_id="m-supp", evidence_id="ev-supp"),
            line_evidence("材料编号：{MASK}", material_id="m-supp", evidence_id="ev-supp-n"),
        ]
        self.assertEqual(
            ("ambiguous", "supplement_identity_unknown"), verdict(judge(context, evidence=evidence)),
        )

    def test_no_occlusion_passes_without_supplement(self):
        context = self.context([material("m-main")])
        evidence = [line_evidence("型号：EDU-753；材料编号：QLAB-753826", material_id="m-main")]
        self.assertEqual(("pass", "no_occlusion"), verdict(judge(context, evidence=evidence)))

    def test_no_supplement_rejected(self):
        context = self.context([material("m-main")])
        evidence = [line_evidence("型号：{MASK}", material_id="m-main")]
        self.assertEqual(("reject", "supplement_missing"), verdict(judge(context, evidence=evidence)))


class R006EvidenceSourceTests(unittest.TestCase):
    """R006: 批次号/序列号只能由实拍图作证。"""

    def context(self, source="photo"):
        return make_context("R006", metadata={"material_context": {
            "mat-package": {"source_type": source, "face_id": "front"},
        }})

    def test_photo_source_passes(self):
        facts = [fact("batch_number", "20320229-753")]
        evidence = [line_evidence("批次号：20320229-753")]
        self.assertEqual(("pass", "photo_evidence"), verdict(judge(self.context(), facts, evidence)))

    def test_render_source_rejected(self):
        facts = [fact("batch_number", "20320229-753")]
        evidence = [line_evidence("批次号：20320229-753")]
        self.assertEqual(
            ("reject", "render_evidence_not_allowed"),
            verdict(judge(self.context("render"), facts, evidence)),
        )

    def test_unknown_source_is_ambiguous(self):
        facts = [fact("batch_number", "20320229-753")]
        context = make_context("R006", metadata={"material_context": {"mat-package": {}}})
        self.assertEqual(("ambiguous", "source_type_unknown"), verdict(judge(context, facts)))

    def test_no_batch_or_serial_is_not_applicable(self):
        self.assertEqual(("pass", "rule_not_applicable"), verdict(judge(self.context())))


class R007PackageModelTests(unittest.TestCase):
    """R007: 包装型号须与 declared_model 一致。"""

    def context(self, declared="EDU-753"):
        return make_context("R007", metadata={} if declared is None else {"declared_model": declared})

    def test_equal_after_normalisation_passes(self):
        facts = [fact("model", "edu 753")]
        self.assertEqual(("pass", "model_matches"), verdict(judge(self.context(), facts)))

    def test_different_model_rejected(self):
        facts = [fact("model", "EDU-999")]
        self.assertEqual(("reject", "model_mismatch"), verdict(judge(self.context(), facts)))

    def test_missing_model_rejected(self):
        self.assertEqual(("reject", "model_missing"), verdict(judge(self.context(), [])))

    def test_unreadable_model_is_ambiguous(self):
        facts = [fact("model", None, status="unreadable")]
        self.assertEqual(("ambiguous", "model_unreadable"), verdict(judge(self.context(), facts)))

    def test_missing_declaration_is_ambiguous(self):
        facts = [fact("model", "EDU-753")]
        self.assertEqual(
            ("ambiguous", "declared_model_unknown"), verdict(judge(self.context(None), facts)),
        )


class R008ComponentSetTests(unittest.TestCase):
    """R008: 组件型号集合须等于 declared_component_models。"""

    def context(self, declared):
        return make_context("R008", metadata={"declared_component_models": declared})

    def test_equal_sets_pass(self):
        facts = [fact("component_models", "P279、P487")]
        self.assertEqual(("pass", "components_match"), verdict(judge(self.context(["P279", "P487"]), facts)))

    def test_missing_component_rejected(self):
        facts = [fact("component_models", "P279")]
        self.assertEqual(
            ("reject", "component_model_mismatch"), verdict(judge(self.context(["P279", "P487"]), facts)),
        )

    def test_extra_component_rejected(self):
        facts = [fact("component_models", "P279、P487、P999")]
        self.assertEqual(
            ("reject", "component_model_mismatch"), verdict(judge(self.context(["P279", "P487"]), facts)),
        )

    def test_missing_declaration_is_ambiguous(self):
        self.assertEqual(
            ("ambiguous", "declared_components_unknown"), verdict(judge(self.context(None))),
        )

    def test_invisible_list_is_ambiguous(self):
        self.assertEqual(
            ("ambiguous", "component_list_unknown"), verdict(judge(self.context(["P279"]))),
        )


class R009SerialTests(unittest.TestCase):
    """R009: 多件独立销售商品须有可读且唯一的序列号。"""

    def context(self, quantity):
        return make_context("R009", metadata={} if quantity is None else {"declared_quantity": quantity})

    def test_unique_serials_pass(self):
        facts = [fact("serial_number", "SN-001", index=0), fact("serial_number", "SN-002", index=1)]
        self.assertEqual(("pass", "serial_numbers_unique"), verdict(judge(self.context(2), facts)))

    def test_duplicate_serial_rejected(self):
        facts = [fact("serial_number", "SN-001", index=0), fact("serial_number", "SN-001", index=1)]
        self.assertEqual(("reject", "serial_number_duplicate"), verdict(judge(self.context(2), facts)))

    def test_missing_serial_rejected(self):
        facts = [fact("serial_number", "SN-001")]
        self.assertEqual(("reject", "serial_number_missing"), verdict(judge(self.context(2), facts)))

    def test_unreadable_serial_is_ambiguous(self):
        facts = [fact("serial_number", "SN-001", index=0),
                 fact("serial_number", None, status="unreadable", index=1)]
        self.assertEqual(
            ("ambiguous", "serial_number_unreadable"), verdict(judge(self.context(2), facts)),
        )

    def test_single_item_is_not_applicable(self):
        self.assertEqual(("pass", "rule_not_applicable"), verdict(judge(self.context(1))))


class R010MainVsCompatibleTests(unittest.TestCase):
    """R010: declared_model 必须匹配主型号，不能只在兼容型号里。"""

    def context(self, declared="EDU-753"):
        return make_context("R010", metadata={"declared_model": declared})

    def test_main_model_matches_pass(self):
        evidence = [line_evidence("主型号：EDU-753；兼容型号：EDU-268")]
        self.assertEqual(("pass", "main_model_matches"), verdict(judge(self.context(), evidence=evidence)))

    def test_declared_only_in_compatible_rejected(self):
        evidence = [line_evidence("主型号：EDU-268；兼容型号：EDU-753")]
        self.assertEqual(
            ("reject", "declared_model_in_compatible"), verdict(judge(self.context(), evidence=evidence)),
        )

    def test_unreadable_main_model_is_ambiguous(self):
        evidence = [line_evidence("主型号：{MASK}；兼容型号：EDU-753")]
        self.assertEqual(("ambiguous", "main_model_unreadable"), verdict(judge(self.context(), evidence=evidence)))

    def test_normalised_main_model_passes(self):
        evidence = [line_evidence("主型号：edu 753；兼容型号：EDU-268")]
        self.assertEqual(("pass", "main_model_matches"), verdict(judge(self.context(), evidence=evidence)))

    def test_no_main_or_compatible_is_not_applicable(self):
        self.assertEqual(("pass", "rule_not_applicable"), verdict(judge(self.context())))


class R011OldModelTests(unittest.TestCase):
    """R011: 使用 old_model 时证明文件须写明到 declared_model 的替代关系。"""

    def context(self, materials=None):
        return make_context(
            "R011",
            materials=materials or [material("mat-package"), material("mat-cert", "certificate_pages")],
            metadata={"declared_model": "EDU-753"},
        )

    def test_explicit_substitution_passes(self):
        facts = [fact("old_model", "EDU-400")]
        evidence = [line_evidence(
            "旧型号 EDU-400 替代为 新型号 EDU-753", material_id="mat-cert",
            evidence_id="ev-cert", role="certificate_pages",
        )]
        self.assertEqual(
            ("pass", "substitution_relation_found"), verdict(judge(self.context(), facts, evidence)),
        )

    def test_co_listed_without_relation_rejected(self):
        facts = [fact("old_model", "EDU-400")]
        evidence = [line_evidence(
            "旧型号：EDU-400；新型号：EDU-753", material_id="mat-cert",
            evidence_id="ev-cert", role="certificate_pages",
        )]
        self.assertEqual(
            ("reject", "no_substitution_relation"), verdict(judge(self.context(), facts, evidence)),
        )

    def test_no_certificate_rejected(self):
        facts = [fact("old_model", "EDU-400")]
        context = make_context("R011", metadata={"declared_model": "EDU-753"})
        self.assertEqual(
            ("reject", "certificate_not_submitted"), verdict(judge(context, facts)),
        )

    def test_without_old_model_not_applicable(self):
        self.assertEqual(
            ("pass", "rule_not_applicable"), verdict(judge(self.context(), [fact("model", "EDU-753")])),
        )


class R012SimilarCharacterTests(unittest.TestCase):
    """R012: 型号含 0/1 时按字符身份匹配，O/I 不接受。"""

    def context(self, declared="EDU-703"):
        return make_context("R012", metadata={"declared_model": declared})

    def test_identical_characters_pass(self):
        self.assertEqual(
            ("pass", "characters_match"), verdict(judge(self.context(), [fact("model", "EDU-703")])),
        )

    def test_letter_o_instead_of_zero_rejected(self):
        self.assertEqual(
            ("reject", "similar_character_mismatch"),
            verdict(judge(self.context(), [fact("model", "EDU-O73")])),
        )

    def test_no_digit_zero_or_one_not_applicable(self):
        self.assertEqual(
            ("pass", "rule_not_applicable"),
            verdict(judge(self.context("EDU-753"), [fact("model", "EDU-753")])),
        )

    def test_unreadable_model_is_ambiguous(self):
        self.assertEqual(
            ("ambiguous", "model_unreadable"),
            verdict(judge(self.context(), [fact("model", None, status="unreadable")])),
        )


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "Set O2_OFFICIAL_DIR for the public development set")
class PublicCaseTests(unittest.TestCase):
    """公开开发集 R005 / R010 各 4 例，逐例对照真值。"""

    @classmethod
    def setUpClass(cls):
        base = Path(os.environ["O2_OFFICIAL_DIR"]) / "03_公开开发集"
        cls.inputs = {}
        with (base / "inputs" / "audit_inputs.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    item = json.loads(line)
                    cls.inputs[item["audit_unit_id"]] = item
        cls.cases = {"R005": [], "R010": []}
        with (base / "references" / "audit_gold.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                item = json.loads(line)
                if item.get("rule_id") in cls.cases:
                    cls.cases[item["rule_id"]].append(item)
        for items in cls.cases.values():
            items.sort(key=lambda item: item["case_group"])

    def run_rule(self, rule_id, expected):
        items = self.cases[rule_id]
        self.assertEqual(len(expected), len(items), [item["case_group"] for item in items])
        labels = []
        for gold in items:
            context = self.inputs[gold["audit_unit_id"]]
            evidence = []
            for index, item in enumerate(gold["evidence"], start=1):
                texts = [
                    visible["text"] if visible.get("readable") else "{MASK}"
                    for visible in item.get("visible_facts") or []
                ]
                evidence.append({
                    "evidence_id": "ev-%s-%d" % (gold["audit_unit_id"][:8], index),
                    "source": "package_photos",
                    "material_id": item["material_id"],
                    "page": item.get("page_index") or 1,
                    "bbox": [0.1, 0.1, 0.9, 0.2],
                    "location": "指定视图",
                    "evidence_text": "；".join(texts),
                    "confidence": 0.9,
                })
            result = judge(context, evidence=evidence)
            labels.append(result.get("verdict"))
            self.assertEqual(
                gold["label"], result.get("verdict"),
                "%s %s: %s" % (gold["case_group"], gold["case_name"], result.get("reason_code")),
            )
        self.assertEqual(expected, labels)

    def test_r005_public_cases(self):
        # DEV-20 pass / DEV-21 reject / DEV-22 ambiguous / DEV-23 pass
        self.run_rule("R005", ["pass", "reject", "ambiguous", "pass"])

    def test_r010_public_cases(self):
        # DEV-24 pass / DEV-25 reject / DEV-26 ambiguous / DEV-27 pass
        self.run_rule("R010", ["pass", "reject", "ambiguous", "pass"])


class VersionIsolationTests(unittest.TestCase):
    def test_unsupported_version_is_an_error(self):
        context = make_context("R007", version="3.1", metadata={"declared_model": "EDU-753"})
        result = judge(context, [fact("model", "EDU-753")])
        self.assertEqual("error", result["execution_status"])
        self.assertEqual("rule_version_unsupported", result["error_code"])


if __name__ == "__main__":
    unittest.main()
