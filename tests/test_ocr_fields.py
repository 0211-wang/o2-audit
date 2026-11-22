# -*- coding: utf-8 -*-
"""Offline tests for the extended field extraction (A's interface decision §8).

Everything runs on synthetic OCR lines — no RapidOCR, no network, no files.
"""

import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from src.pipeline import _adapter_result
from src.evidence.ocr_extractor import extract as extract_r014
from src.evidence.ocr_full import extract as extract_full


PROJECT = Path(__file__).resolve().parents[1]
PNG_BYTES = (PROJECT / "tests" / "fixtures" / "contracts" / "r014" / "assets" / "placeholder.png").read_bytes()


def line(text, box=((0, 0), (1, 0), (1, 1), (0, 1)), score=0.95):
    return [list(box), text, score]


def photo(material_id="photo_main", page=1, role="package_photos"):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/photo.png",
        "media_type": "image/png",
        "page_index": page,
    }


def context_of(*materials):
    return {
        "audit_unit_id": "unit_ext",
        "rule_id": "R014",
        "rule_version": "3.0",
        "materials": list(materials),
    }


def facts_by_key(extracted):
    grouped = {}
    for fact in extracted["facts"]:
        grouped.setdefault(fact["key"], []).append(fact)
    return grouped


def evidence_ids(extracted):
    return {item["evidence_id"] for item in extracted["evidence"]}


class InterfaceContractTests(unittest.TestCase):
    """§8.1/§8.5 structural rules: no relations dict, string values, valid refs."""

    LINES = [
        line("型号：TL-530"),
        line("材料编号：MAT-2024001"),
        line("批次号：20240229-007"),
        line("生产日期：2024年2月29日"),
    ]

    def setUp(self):
        self.context = context_of(photo())
        self.extracted = extract_full(self.context, Mock(return_value=PNG_BYTES), ocr=Mock(return_value=(deepcopy(self.LINES), None)))

    def test_result_passes_c_adapter_validation(self):
        _adapter_result("extract", self.extracted, self.context["audit_unit_id"])

    def test_minimal_output_has_no_objects_or_relations(self):
        minimal = extract_r014(deepcopy(self.context), Mock(return_value=PNG_BYTES), ocr=Mock(return_value=(deepcopy(self.LINES), None)))
        self.assertNotIn("relations", minimal)
        self.assertNotIn("objects", minimal)

    def test_full_output_carries_c_b001_collections(self):
        # C's pipeline validates objects[]/relations[] for B001 units
        # (src.pipeline._check_b001_extract); the full entrypoint must emit them.
        self.assertIsInstance(self.extracted.get("objects"), list)
        self.assertIsInstance(self.extracted.get("relations"), list)

    def test_relation_facts_are_boolean_string_facts(self):
        grouped = facts_by_key(self.extracted)
        for key in ("same_label", "tag_link_visible", "void_mark"):
            for fact in grouped.get(key, []):
                self.assertIn(fact["value"], ("true", "false", None), key)
                self.assertNotEqual(fact["value"], "unknown")
                if fact["value"] is None:
                    self.assertIn(fact["status"], ("unknown", "unreadable"))
        # carrier 是枚举而非布尔命题（A 的 §8.1）
        for fact in grouped.get("carrier", []):
            self.assertIn(fact["value"], ("outer_package", "attached_tag", None), "carrier")

    def test_field_values_are_raw_strings(self):
        grouped = facts_by_key(self.extracted)
        self.assertEqual(grouped["model"][0]["value"], "TL-530")
        self.assertEqual(grouped["material_number"][0]["value"], "MAT-2024001")
        self.assertEqual(grouped["production_date"][0]["value"], "2024-02-29")

    def test_every_evidence_ref_resolves_and_ids_unique(self):
        ids = evidence_ids(self.extracted)
        self.assertEqual(len(ids), len(self.extracted["evidence"]))
        for fact in self.extracted["facts"]:
            for ref in fact["evidence_refs"]:
                self.assertIn(ref, ids)

    def test_evidence_belongs_to_the_photo(self):
        for item in self.extracted["evidence"]:
            self.assertEqual(item["material_id"], "photo_main")
            self.assertEqual(item["page"], 1)
            self.assertTrue(item["evidence_text"].strip())


class FieldExtractionTests(unittest.TestCase):
    def extract(self, lines):
        return extract_full(context_of(photo()), Mock(return_value=PNG_BYTES), ocr=Mock(return_value=(lines, None)))

    def test_compatible_and_old_model_do_not_leak_into_model(self):
        grouped = facts_by_key(self.extract([
            line("兼容型号：TL-100"),
            line("旧型号：TL-99"),
            line("型号：TL-530"),
        ]))
        self.assertEqual([f["value"] for f in grouped["model"]], ["TL-530"])
        self.assertEqual(grouped["model_compatible"][0]["value"], "TL-100")
        self.assertEqual(grouped["old_model"][0]["value"], "TL-99")

    def test_date_prefix_longest_first(self):
        grouped = facts_by_key(self.extract([
            line("有效截止日：2025-12-31"),
            line("截止日：2026-01-31"),
            line("启用日：2024-03-01"),
            line("有效起始日：2024年1月1日"),
        ]))
        self.assertEqual(grouped["valid_to"][0]["value"], "2025-12-31")
        self.assertEqual(grouped["deadline_date"][0]["value"], "2026-01-31")
        self.assertEqual(grouped["enable_date"][0]["value"], "2024-03-01")
        self.assertEqual(grouped["valid_from"][0]["value"], "2024-01-01")
        self.assertNotIn("date", grouped)

    def test_date_separator_normalization_only(self):
        grouped = facts_by_key(self.extract([
            line("生产日期：2024/2/29"),
            line("启用日：20240301"),
        ]))
        self.assertEqual(grouped["production_date"][0]["value"], "2024-02-29")
        self.assertEqual(grouped["enable_date"][0]["value"], "2024-03-01")

    def test_invalid_date_passes_through_raw(self):
        grouped = facts_by_key(self.extract([line("生产日期：2031年2月29日")]))
        self.assertEqual(grouped["production_date"][0]["value"], "2031-02-29")
        self.assertEqual(grouped["production_date"][0]["status"], "observed")

    def test_keyword_without_value_is_unreadable_with_evidence(self):
        grouped = facts_by_key(self.extract([line("生产日期：＿＿＿＿")]))
        (fact,) = grouped["production_date"]
        self.assertEqual(fact["status"], "unreadable")
        self.assertIsNone(fact["value"])
        self.assertTrue(fact["evidence_refs"])

    def test_one_line_can_carry_two_dated_fields(self):
        grouped = facts_by_key(self.extract([line("有效起始日：2024-01-01 有效截止日：2025-01-01")]))
        self.assertEqual(grouped["valid_from"][0]["value"], "2024-01-01")
        self.assertEqual(grouped["valid_to"][0]["value"], "2025-01-01")

    def test_void_mark_reported_not_filtered(self):
        grouped = facts_by_key(self.extract([line("批次号：20240229-007"), line("作废")]))
        self.assertEqual(grouped["void_mark"][0]["value"], "true")
        grouped = facts_by_key(self.extract([line("批次号：20240229-007")]))
        self.assertEqual(grouped["void_mark"][0]["value"], "false")

    def test_void_mark_unreadable_without_any_text(self):
        grouped = facts_by_key(self.extract([]))
        self.assertEqual(grouped["void_mark"][0]["status"], "unreadable")
        self.assertIsNone(grouped["void_mark"][0]["value"])

    def test_same_label_true_for_one_shared_line(self):
        grouped = facts_by_key(self.extract([line("型号：TL-530 材料编号：MAT-2024001")]))
        self.assertEqual(grouped["same_label"][0]["value"], "true")

    def test_same_label_false_for_distant_boxes(self):
        grouped = facts_by_key(self.extract([
            line("型号：TL-530", box=((0, 0), (0.4, 0), (0.4, 0.4), (0, 0.4))),
            line("材料编号：MAT-2024001", box=((0.6, 0.6), (1, 0.6), (1, 1), (0.6, 1))),
        ]))
        self.assertEqual(grouped["same_label"][0]["value"], "false")

    def test_same_label_unreadable_without_material_field(self):
        grouped = facts_by_key(self.extract([line("型号：TL-530")]))
        self.assertEqual(grouped["same_label"][0]["status"], "unreadable")
        self.assertIsNone(grouped["same_label"][0]["value"])

    def test_two_labels_in_one_photo_get_separate_objects_and_evidence(self):
        """同图两张独立标签：各自的对象、各自的证据、事实按标签归属。"""
        extracted = self.extract([
            line("型号：TL-530", box=((0.02, 0.02), (0.4, 0.02), (0.4, 0.12), (0.02, 0.12))),
            line("材料编号：MAT-2024001", box=((0.02, 0.14), (0.4, 0.14), (0.4, 0.24), (0.02, 0.24))),
            line("型号：TL-999", box=((0.6, 0.6), (0.98, 0.6), (0.98, 0.7), (0.6, 0.7))),
            line("材料编号：MAT-8888", box=((0.6, 0.72), (0.98, 0.72), (0.98, 0.82), (0.6, 0.82))),
        ])
        labels = [obj for obj in extracted["objects"] if obj["kind"] == "label"]
        self.assertEqual(len(labels), 2)
        # 每张标签拥有独立的证据行（不是共享整图证据）
        refs = [obj["evidence_refs"][0] for obj in labels]
        self.assertEqual(len(set(refs)), 2)
        for evidence_id in refs:
            (item,) = [e for e in extracted["evidence"] if e["evidence_id"] == evidence_id]
            self.assertTrue(item["bbox"], "标签证据必须带自己的 bbox")
        # 字段事实归属各自所在的标签对象
        grouped = facts_by_key(extracted)
        model_owners = {f["value"]: f["object_id"] for f in grouped["model"]}
        number_owners = {f["value"]: f["object_id"] for f in grouped["material_number"]}
        self.assertNotEqual(model_owners["TL-530"], model_owners["TL-999"])
        self.assertEqual(model_owners["TL-530"], number_owners["MAT-2024001"])
        self.assertEqual(model_owners["TL-999"], number_owners["MAT-8888"])
        # same_label 按簇判定：每张标签内部字段同簇 → 每簇一条 true
        self.assertEqual(sorted(f["value"] for f in grouped["same_label"]), ["true", "true"])
        for fact in grouped["same_label"]:
            self.assertIn(fact["object_id"], {obj["object_id"] for obj in labels})

    def test_carrier_is_geometry_driven_by_photo_role(self):
        # role 是几何信号：拍的是附签 → attached_tag；拍的是外包装面 → outer_package
        def extract_role(role, lines):
            return extract_full(
                context_of(photo(role=role)),
                Mock(return_value=PNG_BYTES),
                ocr=Mock(return_value=(lines, None)),
            )

        grouped = facts_by_key(extract_role("tag_photos", [line("吊牌与连接线")]))
        self.assertEqual(grouped["carrier"][0]["value"], "attached_tag")
        grouped = facts_by_key(extract_role("package_photos", [line("外包装纸箱")]))
        self.assertEqual(grouped["carrier"][0]["value"], "outer_package")
        # C 口径（test_output_mapping）：包装照片里出现强附签关键词 → 照片
        # 拍到了挂在包装上的附签 → attached_tag（错例 1 的正确修法：
        # "外包装"字样不得把载体带偏，强附签证据优先）
        grouped = facts_by_key(extract_role("package_photos", [line("吊牌与连接线")]))
        self.assertEqual(grouped["carrier"][0]["value"], "attached_tag")
        # 弱关键词不改判包装照片的载体（"外包装标签"= 标签印在外包装上）
        grouped = facts_by_key(extract_role("package_photos", [line("外包装标签")]))
        self.assertEqual(grouped["carrier"][0]["value"], "outer_package")
        # 未知角色回退到关键词行
        grouped = facts_by_key(extract_role("other_photos", [line("吊牌与连接线")]))
        self.assertEqual(grouped["carrier"][0]["value"], "attached_tag")
        grouped = facts_by_key(extract_role("other_photos", [line("批次号：20240229-007")]))
        self.assertEqual(grouped["carrier"][0]["status"], "unknown")
        self.assertIsNone(grouped["carrier"][0]["value"])

    def test_tag_link_only_reported_for_attached_tags(self):
        def extract_role(lines):
            return extract_full(
                context_of(photo(role="tag_photos")),
                Mock(return_value=PNG_BYTES),
                ocr=Mock(return_value=(lines, None)),
            )

        grouped = facts_by_key(extract_role([line("吊牌用绳系在包装上")]))
        self.assertEqual(grouped["tag_link_visible"][0]["value"], "true")
        # C 口径: 仅未识别到连接关键词 ≠ 连接不存在 → unknown（不是 false）
        grouped = facts_by_key(extract_role([line("吊牌")]))
        self.assertEqual(grouped["tag_link_visible"][0]["status"], "unknown")
        self.assertIsNone(grouped["tag_link_visible"][0]["value"])
        # 角色优先于关键词：附签照片上的"外包装纸箱"字样不改判载体
        grouped = facts_by_key(extract_role([line("外包装纸箱")]))
        self.assertEqual(grouped["carrier"][0]["value"], "attached_tag")
        self.assertEqual(grouped["tag_link_visible"][0]["status"], "unknown")

    def test_tag_link_unknown_when_photo_has_no_readable_text(self):
        extract_empty = extract_full(
            context_of(photo(role="tag_photos")),
            Mock(return_value=PNG_BYTES),
            ocr=Mock(return_value=([], None)),
        )
        (fact,) = facts_by_key(extract_empty)["tag_link_visible"]
        self.assertEqual(fact["status"], "unknown")
        self.assertIsNone(fact["value"])

    def test_absent_declared_for_missing_required_fields(self):
        # 照片可读但没有型号/材料编号 → 显式 absent（≠ unreadable）
        grouped = facts_by_key(self.extract([line("批次号：20240229-007")]))
        self.assertEqual(grouped["model"][0]["status"], "absent")
        self.assertIsNone(grouped["model"][0]["value"])
        self.assertEqual(grouped["material_number"][0]["status"], "absent")
        # 同图第二张标签只写型号不写材料编号 → 材料编号在两张标签上都缺失
        grouped = facts_by_key(self.extract([line("型号：TL-530")]))
        self.assertEqual(grouped["material_number"][0]["status"], "absent")
        self.assertEqual(grouped["model"][0]["status"], "observed")

    def test_certificate_absent_for_missing_vocabulary(self):
        def extract_cert(lines):
            return extract_full(
                context_of(photo(role="certificate_pages")),
                Mock(return_value=PNG_BYTES),
                ocr=Mock(return_value=(lines, None)),
            )

        grouped = facts_by_key(extract_cert([line("材料编号：QLAB-1")]))
        self.assertEqual(grouped["certificate_no"][0]["status"], "observed")
        self.assertEqual(grouped["covered_models"][0]["status"], "absent")
        self.assertEqual(grouped["valid_from"][0]["status"], "absent")
        self.assertEqual(grouped["valid_to"][0]["status"], "absent")

    def test_date_evidence_carries_line_bbox(self):
        bbox = ((0.1, 0.2), (0.6, 0.2), (0.6, 0.3), (0.1, 0.3))
        extracted = self.extract([line("有效起始日：2025-01-01", box=bbox)])
        (fact,) = facts_by_key(extracted)["valid_from"]
        self.assertEqual(fact["status"], "observed")
        (item,) = [e for e in extracted["evidence"] if e["evidence_id"] == fact["evidence_refs"][0]]
        self.assertEqual(item["bbox"], [0.1, 0.2, 0.6, 0.3])
        self.assertIn("有效起始日", item["evidence_text"])

    def test_field_value_never_backtracks_into_colon(self):
        # "型号：" 后面没有值：旧正则会回溯吞掉冒号当 value（"："）——
        # 现在必须发 unreadable（值被遮挡），绝不产出脏值
        for text, key in (
            ("型号：", "model"), ("材料编号：", "material_number"),
            ("兼容型号：", "model_compatible"), ("旧型号：", "old_model"),
            ("覆盖型号：", "covered_models"),
        ):
            grouped = facts_by_key(self.extract([line(text)]))
            (fact,) = grouped[key]
            self.assertNotEqual(fact["value"], "：", key)
            self.assertFalse(str(fact["value"]).startswith("："), key)
            self.assertEqual(fact["status"], "unreadable", key)
            self.assertIsNone(fact["value"], key)

    def test_occluded_value_is_unreadable_with_line_bbox(self):
        # C 口径"遮挡 ≠ 缺失"：字段名在、值被遮挡 → unreadable + 该行 bbox，
        # 不再同时发 absent
        bbox = ((0.1, 0.3), (0.7, 0.3), (0.7, 0.4), (0.1, 0.4))
        extracted = self.extract([line("型号：", box=bbox)])
        grouped = facts_by_key(extracted)
        statuses = [f["status"] for f in grouped["model"]]
        self.assertIn("unreadable", statuses)
        self.assertNotIn("absent", statuses, "遮挡的字段不得再声明为缺失")
        (unreadable,) = [f for f in grouped["model"] if f["status"] == "unreadable"]
        (item,) = [e for e in extracted["evidence"] if e["evidence_id"] == unreadable["evidence_refs"][0]]
        self.assertEqual(item["bbox"], [0.1, 0.3, 0.7, 0.4], "unreadable 证据必须带遮挡行 bbox")

    def test_absent_still_fires_when_field_name_nowhere(self):
        # 整张可读、根本没有型号字样 → 才是 absent（≠ 遮挡）
        grouped = facts_by_key(self.extract([line("材料编号：MAT-1")]))
        self.assertEqual(grouped["model"][0]["status"], "absent")

    def test_material_number_unreadable_when_occluded(self):
        grouped = facts_by_key(self.extract([line("材料编号：")]))
        self.assertEqual(grouped["material_number"][0]["status"], "unreadable")

    def test_tag_attached_to_package_relation_follows_connection(self):
        # 官方合成口径：连接可见 → observed；连接无法确认 → unknown。
        # 关系从 tag 对象指向单元里已存在的 package 对象。
        def extract_unit(tag_lines):
            context = context_of(photo("pkg_photo", role="package_photos"),
                                 photo("tag_photo", role="tag_photos"))
            ocr = Mock(side_effect=[
                ([line("外包装纸箱")], None),
                (tag_lines, None),
            ])
            return extract_full(context, Mock(return_value=PNG_BYTES), ocr=ocr)

        observed = extract_unit([line("吊牌用绳系在包装上")])
        relations = [r for r in observed["relations"] if r["kind"] == "tag_attached_to_package"]
        self.assertEqual(len(relations), 1)
        kinds = {obj["object_id"]: obj["kind"] for obj in observed["objects"]}
        self.assertEqual(kinds[relations[0]["from_object_id"]], "tag")
        self.assertEqual(kinds[relations[0]["to_object_id"]], "package")
        self.assertEqual(relations[0]["status"], "observed")

        unknown = extract_unit([line("吊牌")])
        relations = [r for r in unknown["relations"] if r["kind"] == "tag_attached_to_package"]
        self.assertEqual(len(relations), 1)
        self.assertEqual(relations[0]["status"], "unknown")

    def test_no_tag_attached_relation_without_package_object(self):
        # 单元里没有包装照片（发不出 package 对象）→ 宁缺不发悬空关系
        context = context_of(photo("tag_photo", role="tag_photos"))
        extracted = extract_full(
            context, Mock(return_value=PNG_BYTES),
            ocr=Mock(return_value=([line("吊牌用绳系在包装上")], None)),
        )
        kinds = {obj["object_id"]: obj["kind"] for obj in extracted["objects"]}
        self.assertNotIn("package", set(kinds.values()))
        self.assertFalse([r for r in extracted["relations"] if r["kind"] == "tag_attached_to_package"])

    def test_multiple_photos_keep_all_facts(self):
        context = context_of(photo("photo_a"), photo("photo_b", page=1))
        ocr = Mock(side_effect=[
            ([line("型号：TL-530"), line("材料编号：MAT-1")], None),
            ([line("型号：TL-999"), line("材料编号：MAT-2")], None),
        ])
        extracted = extract_full(context, Mock(return_value=PNG_BYTES), ocr=ocr)
        grouped = facts_by_key(extracted)
        self.assertEqual(sorted(f["value"] for f in grouped["model"]), ["TL-530", "TL-999"])
        self.assertEqual(sorted(f["value"] for f in grouped["material_number"]), ["MAT-1", "MAT-2"])
        ids = [item["material_id"] for item in extracted["evidence"]]
        self.assertIn("photo_a", ids)
        self.assertIn("photo_b", ids)


class DefaultBehaviourTests(unittest.TestCase):
    """extended=False must stay byte-identical to the R014-only contract."""

    def test_default_extract_emits_single_batch_fact(self):
        context = context_of(photo())
        ocr = Mock(return_value=([line("批次号：20240229-007")], None))
        extracted = extract_r014(context, Mock(return_value=PNG_BYTES), ocr=ocr)
        _adapter_result("extract", extracted, context["audit_unit_id"])
        self.assertEqual(len(extracted["facts"]), 1)
        self.assertEqual(len(extracted["evidence"]), 1)
        self.assertEqual(extracted["facts"][0]["key"], "batch_number")
        self.assertEqual(extracted["facts"][0]["value"], "20240229-007")

    def test_batch_line_is_untouched_by_extension(self):
        context = context_of(photo())
        lines = [line("型号：TL-530"), line("批次号：20240229-007")]
        batch_only = extract_r014(context, Mock(return_value=PNG_BYTES), ocr=Mock(return_value=(deepcopy(lines), None)))
        extended = extract_full(context, Mock(return_value=PNG_BYTES), ocr=Mock(return_value=(deepcopy(lines), None)))
        self.assertEqual(batch_only["facts"], extended["facts"][: len(batch_only["facts"])])
        self.assertEqual(batch_only["evidence"], extended["evidence"][: len(batch_only["evidence"])])


class OrderIndependenceTests(unittest.TestCase):
    """Photo order must not change the fact/evidence content (A sorts refs)."""

    def _snapshot(self, extracted):
        canon = {
            e["evidence_id"]: (e["material_id"], e["page"], e["evidence_text"], str(e.get("bbox")))
            for e in extracted["evidence"]
        }
        facts = sorted(
            (f["key"], str(f["value"]), f["status"], tuple(sorted(canon[r] for r in f["evidence_refs"])))
            for f in extracted["facts"]
        )
        return facts, sorted(set(canon.values()))

    def test_permuted_photos_produce_equivalent_content(self):
        lines_a = [line("型号：TL-530"), line("材料编号：MAT-1"), line("批次号：20240229-007")]
        lines_b = [line("型号：TL-999"), line("材料编号：MAT-2"), line("批次号：20240301-008")]
        first = extract_full(
            context_of(photo("photo_a"), photo("photo_b")),
            Mock(return_value=PNG_BYTES),
            ocr=Mock(side_effect=[(deepcopy(lines_a), None), (deepcopy(lines_b), None)]),
        )
        second = extract_full(
            context_of(photo("photo_b"), photo("photo_a")),
            Mock(return_value=PNG_BYTES),
            ocr=Mock(side_effect=[(deepcopy(lines_b), None), (deepcopy(lines_a), None)]),
        )
        self.assertEqual(self._snapshot(first), self._snapshot(second))


if __name__ == "__main__":
    unittest.main()
