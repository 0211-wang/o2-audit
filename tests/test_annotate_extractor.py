# -*- coding: utf-8 -*-
"""Offline tests for the annotation adapter (config key ``annotator``).

The adapter must return exactly {"value", "status", "bbox"} — the same
contract ``src.annotation._extract_target`` enforces at runtime.
"""

import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from src.evidence.annotate_extractor import annotate

PROJECT = Path(__file__).resolve().parents[1]
PNG_BYTES = (PROJECT / "tests" / "fixtures" / "contracts" / "r014" / "assets" / "placeholder.png").read_bytes()


def line(text, box=((0.05, 0.1), (0.9, 0.1), (0.9, 0.2), (0.05, 0.2)), score=0.95):
    return [list(box), text, score]


def context():
    return {
        "audit_unit_id": "unit_annot",
        "rule_id": "R014",
        "rule_version": "3.0",
        "materials": [
            {
                "material_id": "photo_main",
                "role": "package_photos",
                "relative_path": "assets/photo.png",
                "media_type": "image/png",
                "page_index": 1,
            }
        ],
    }


def target(instruction="提取指定材料中的型号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。"):
    return {
        "annotation_id": "ann-1",
        "audit_unit_id": "unit_annot",
        "material_id": "photo_main",
        "page_index": 1,
        "target": instruction,
        "value_type": "string_or_null",
        "normalization": "unicode_nfkc_strip",
        "bbox_format": "normalized_xyxy",
    }


LINES = [
    line("型号：TL-530"),
    line("材料编号：QLAB-202401"),
    line("批次号：20240229-007"),
]


class AnnotateExtractorTests(unittest.TestCase):
    def run_annotate(self, instruction, lines=LINES, image=PNG_BYTES):
        ocr = Mock(return_value=(deepcopy(lines), None))
        return annotate(
            deepcopy(context()), target(instruction),
            Mock(return_value=image), ocr=ocr,
        )

    def test_output_has_exactly_the_three_required_fields(self):
        row = self.run_annotate("提取指定材料中的型号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。")
        self.assertEqual(set(row), {"value", "status", "bbox"})

    def test_model_instruction_returns_full_line_with_field_name(self):
        row = self.run_annotate("提取指定材料中的型号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。")
        self.assertEqual(row["status"], "value")
        # value 经 NFKC 归一化：全角冒号变半角（评分双方都做同样归一化）
        self.assertIn("型号:TL-530", row["value"])
        self.assertEqual(row["bbox"], [0.05, 0.1, 0.9, 0.2])

    def test_material_number_instruction(self):
        row = self.run_annotate("提取指定材料中的材料编号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。")
        self.assertEqual(row["status"], "value")
        self.assertIn("材料编号:QLAB-202401", row["value"])

    def test_illegal_material_number_returns_invalid_value_with_full_line(self):
        lines = [line("材料编号：QLAB-12345")]
        row = self.run_annotate("提取指定材料中的材料编号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。", lines=lines)
        self.assertEqual(row["status"], "invalid_value")
        self.assertIn("材料编号:QLAB-12345", row["value"])
        self.assertEqual(row["bbox"], [0.05, 0.1, 0.9, 0.2])

    def test_legal_material_number_is_not_invalid(self):
        lines = [line("材料编号：QLAB-123456")]
        row = self.run_annotate("提取指定材料中的材料编号完整文本行。", lines=lines)
        self.assertEqual(row["status"], "value")

    def test_other_field_not_marked_invalid_when_another_line_is_illegal(self):
        lines = [line("型号：TL-530"), line("材料编号：QLAB-12O45")]
        row = self.run_annotate("提取指定材料中的型号完整文本行，包含字段名。", lines=lines)
        self.assertEqual(row["status"], "value")

    def test_covered_model_instruction_wins_over_bare_model(self):
        lines = [line("覆盖型号：EDU-753"), line("型号：TL-530")]
        row = self.run_annotate("提取指定材料中的覆盖型号完整文本行。", lines=lines)
        self.assertEqual(row["value"], "覆盖型号:EDU-753")

    def test_unreadable_when_field_absent(self):
        row = self.run_annotate(
            "提取指定材料中的型号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。",
            lines=[line("批次号：20240229-007")],
        )
        self.assertEqual(row["status"], "unreadable")
        self.assertIsNone(row["value"])
        self.assertEqual(row["bbox"], [0.0, 0.0, 1.0, 1.0])

    def test_unreadable_for_undecodable_material(self):
        # 读图/解码故障是执行故障：直接抛错，不得伪造 unreadable 代替
        with self.assertRaises(RuntimeError):
            self.run_annotate("提取指定材料中的型号完整文本行。", image=b"not-an-image")

    def test_unreadable_material_failure_raises(self):
        # read_material 抛异常 = 执行故障 → 直接抛出（trace 记录），不返回答案
        with self.assertRaises(RuntimeError):
            annotate(
                deepcopy(context()), target("提取指定材料中的型号完整文本行。"),
                Mock(side_effect=OSError("disk error")), ocr=Mock(return_value=([], None)),
            )

    def test_missing_material_id_raises(self):
        bad_target = target("提取指定材料中的型号完整文本行。")
        bad_target.pop("material_id")
        with self.assertRaises(RuntimeError):
            annotate(deepcopy(context()), bad_target, Mock(return_value=PNG_BYTES),
                     ocr=Mock(return_value=([], None)))

    def test_occluded_head_localizes_field_head_region(self):
        # 遮挡图：OCR 只有 "型号：" 头行，无遮挡块可合并 → 几何估计遮挡区域
        lines = [line("型号：", box=((0.1167, 0.1898), (0.1812, 0.1898), (0.1812, 0.2222), (0.1167, 0.2222)))]
        row = self.run_annotate("提取指定材料中的型号完整文本行，包含字段名。不可读时value=null，框选该行或其遮挡区域。", lines=lines)
        self.assertEqual(row["status"], "unreadable")
        self.assertIsNone(row["value"])
        # bbox 不再是整页：右扩 2×行高、上下各扩 0.25×行高
        h = 0.2222 - 0.1898
        expected = [0.1167, 0.1898 - 0.25 * h, 0.1812 + 2.0 * h, 0.2222 + 0.25 * h]
        for got, want in zip(row["bbox"], expected):
            self.assertAlmostEqual(got, want, places=4)

    def test_occluded_head_merges_adjacent_blank_blocks(self):
        # OCR 若检出紧挨头行右侧的空白块（遮挡框/边框），直接合并其几何
        head = line("型号：", box=((0.1167, 0.1898), (0.1812, 0.1898), (0.1812, 0.2222), (0.1167, 0.2222)))
        block = line("", box=((0.1812, 0.1824), (0.2424, 0.1824), (0.2424, 0.2287), (0.1812, 0.2287)))
        row = self.run_annotate("提取指定材料中的型号完整文本行，包含字段名。", lines=[head, block])
        self.assertEqual(row["status"], "unreadable")
        self.assertIsNone(row["value"])
        merged = row["bbox"]
        self.assertAlmostEqual(merged[0], 0.1167, places=4)
        self.assertAlmostEqual(merged[2], 0.2424, places=4)
        self.assertAlmostEqual(merged[1], 0.1824, places=4)
        self.assertAlmostEqual(merged[3], 0.2287, places=4)

    def test_unreadable_when_instruction_names_no_field(self):
        row = self.run_annotate("描述这张图片的整体内容。")
        self.assertEqual(row["status"], "unreadable")


if __name__ == "__main__":
    unittest.main()
