
# -*- coding: utf-8 -*-
"""阶段4 facts 抽取测试"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.evidence.ocr_extractor import OCRExtractor


def test_real_image():
    """测试1：真实图片多字段抽取 + evidence 输出"""
    print("=" * 60)
    print("测试 1：真实图片多字段抽取 + evidence 输出")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/sample_label.png"

    if not os.path.exists(image_path):
        print(f"⚠️  测试图片不存在: {image_path}，跳过测试1")
        return None

    result = extractor.extract(
        image_path=image_path,
        evidence_id="ev_001",
        material_id="mat_001",
        page=1,
        unit_id="unit_test_001",
    )

    print(f"\nexecution_status: {result['execution_status']}")
    print(f"\n{'字段':<20} {'状态':<15} {'值':<30}")
    print("-" * 60)

    for fact in result["facts"]:
        key = fact["key"]
        status = fact["status"]
        value = fact.get("value")
        refs = fact.get("evidence_refs", [])
        val_str = str(value) if value is not None else "(null)"
        print(f"{key:<20} {status:<15} {val_str:<30}")

        if status == "observed":
            assert refs, f"❌ {key} 是 observed 但缺少 evidence_refs"

    print(f"\nevidence 数量: {len(result['evidence'])}")
    for ev in result["evidence"]:
        bbox_str = str(ev.get("bbox")) if ev.get("bbox") else "(无)"
        conf_str = str(ev.get("confidence")) if ev.get("confidence") is not None else "(无)"
        print(f"  {ev['evidence_id']}: text='{ev['evidence_text'][:40]}...' bbox={bbox_str} conf={conf_str}")

    assert result["execution_status"] == "completed"
    print("\n✅ 测试1通过")
    return True


def test_void_mark_true():
    """测试2：图片含 VOID 标记"""
    print("\n" + "=" * 60)
    print("测试 2：VOID 标记检测")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/void_label.jpg"

    if not os.path.exists(image_path):
        print(f"⚠️  测试图片不存在: {image_path}，跳过测试2")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_002")

    vm_fact = next((f for f in result["facts"] if f["key"] == "void_mark"), None)
    assert vm_fact is not None, "❌ 缺少 void_mark fact"
    print(f"void_mark: value={vm_fact['value']}, status={vm_fact['status']}")
    assert vm_fact["value"] == "true", f"❌ 期望 void_mark=true，实际 {vm_fact['value']}"

    print("✅ 测试2通过")
    return True


def test_ocr_error():
    """测试3：OCR 异常返回 error"""
    print("\n" + "=" * 60)
    print("测试 3：OCR 异常处理")
    print("=" * 60)

    extractor = OCRExtractor()
    result = extractor.extract(image_path="nonexistent_file_12345.jpg", evidence_id="ev_003")

    print(f"execution_status: {result['execution_status']}")
    assert result["execution_status"] == "error", "❌ 期望 execution_status=error"
    assert result.get("error_message"), "❌ 期望有 error_message"
    print(f"error_message: {result['error_message']}")

    print("✅ 测试3通过")
    return True


def test_date_keys():
    """测试4：日期类 5 key 抽取"""
    print("\n" + "=" * 60)
    print("测试 4：日期类 5 key 抽取")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/date_label.png"

    if not os.path.exists(image_path):
        print(f"⚠️  测试图片不存在: {image_path}，跳过测试4")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_004")

    date_keys = ["valid_from", "valid_to", "deadline_date", "enable_date", "production_date"]
    print(f"\n{'字段':<20} {'状态':<15} {'值':<30}")
    print("-" * 60)

    for key in date_keys:
        fact = next((f for f in result["facts"] if f["key"] == key), None)
        assert fact is not None, f"❌ 缺少 {key} fact"
        val_str = str(fact.get("value")) if fact.get("value") is not None else "(null)"
        print(f"{key:<20} {fact['status']:<15} {val_str:<30}")

        if fact["status"] == "observed":
            assert fact.get("evidence_refs"), f"❌ {key} 是 observed 但缺少 evidence_refs"

    print("✅ 测试4通过")
    return True


def test_compat_extract():
    """测试5：兼容旧接口"""
    print("\n" + "=" * 60)
    print("测试 5：兼容旧接口 extract(image_path)")
    print("=" * 60)

    from src.evidence.ocr_extractor import extract

    image_path = "tests/fixtures/sample_label.png"
    if not os.path.exists(image_path):
        print(f"⚠️  测试图片不存在: {image_path}，跳过测试5")
        return None

    result = extract(image_path)
    assert "schema_version" in result
    assert result["schema_version"] == "team-0.2"
    assert "facts" in result
    print(f"兼容接口返回 facts 数量: {len(result['facts'])}")
    print("✅ 测试5通过")
    return True


if __name__ == "__main__":
    print("开始阶段4 facts 抽取测试...\n")

    tests = [
        ("真实图片多字段抽取", test_real_image),
        ("VOID 标记检测", test_void_mark_true),
        ("OCR 异常处理", test_ocr_error),
        ("日期类 5 key 抽取", test_date_keys),
        ("兼容旧接口", test_compat_extract),
    ]

    passed = 0
    failed = 0
    skipped = 0

    for name, test_func in tests:
        try:
            result = test_func()
            if result is None:
                skipped += 1
            elif result:
                passed += 1
            else:
                failed += 1
        except AssertionError as e:
            print(f"\n❌ 失败: {e}")
            failed += 1
        except Exception as e:
            print(f"\n💥 异常: {e}")
            failed += 1

    print("\n" + "=" * 60)
    print(f"测试结果: {passed} 通过, {failed} 失败, {skipped} 跳过")
    print("=" * 60)

    if failed > 0:
        sys.exit(1)
=======
"""Stage 4 prototype smoke checks against deterministic OCR text."""

import unittest
from unittest.mock import patch

from src.evidence.ocr_stage4 import OCRExtractor


class Stage4FactsTests(unittest.TestCase):
    def extract(self, texts):
        extractor = OCRExtractor()
        with patch.object(extractor, "_run_ocr", return_value=texts) as run_ocr:
            result = extractor.extract(
                "synthetic-label.jpg",
                evidence_id="ev_label",
                material_id="mat_label",
                page=3,
                unit_id="unit_label",
            )
        run_ocr.assert_called_once_with("synthetic-label.jpg")
        self.assertEqual(result["schema_version"], "team-0.2")
        self.assertEqual(result["unit_id"], "unit_label")
        self.assertEqual(result["execution_status"], "completed")
        return result

    def test_multifield_observations_have_evidence(self):
        texts = [
            "生产日期：2024-02-29",
            "批次号：20240229-007",
            "型号：AB12345",
            "材料编号：MAT-00042",
        ]
        result = self.extract(texts)
        self.assertEqual(
            {fact["key"]: (fact["status"], fact["value"]) for fact in result["facts"]},
            {
                "batch_number": ("observed", "20240229-007"),
                "model": ("observed", "AB12345"),
                "material_number": ("observed", "MAT-00042"),
                "date": ("observed", "2024-02-29"),
                "void_mark": ("observed", "false"),
            },
        )
        (evidence,) = result["evidence"]
        self.assertEqual(evidence["material_id"], "mat_label")
        self.assertEqual(evidence["page"], 3)
        self.assertEqual(evidence["evidence_text"], " ".join(texts))

    def test_empty_ocr_marks_batch_number_unreadable(self):
        result = self.extract([])
        (batch,) = result["facts"]
        self.assertEqual(batch["key"], "batch_number")
        self.assertEqual(batch["status"], "unreadable")
        self.assertIsNone(batch["value"])

    def test_void_marker_is_observed(self):
        result = self.extract(["VOID", "批次号：20320229-753", "Model: ABC12345"])
        (void_mark,) = [fact for fact in result["facts"] if fact["key"] == "void_mark"]
        self.assertEqual(void_mark["status"], "observed")
        self.assertEqual(void_mark["value"], "true")

    def test_each_fact_references_the_current_evidence(self):
        result = self.extract(["批次号：20320229-75"])
        (evidence,) = result["evidence"]
        self.assertEqual(evidence["evidence_id"], "ev_label")
        self.assertTrue(result["facts"])
        for fact in result["facts"]:
            with self.subTest(key=fact["key"]):
                self.assertEqual(fact["evidence_refs"], [evidence["evidence_id"]])


if __name__ == "__main__":
    unittest.main()
