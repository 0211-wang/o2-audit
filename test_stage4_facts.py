# -*- coding: utf-8 -*-
"""阶段4：多字段 facts 抽取 + evidence 输出测试"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from src.evidence.ocr_extractor import OCRExtractor


def test_real_image():
    print("=" * 60)
    print("测试 1：真实图片多字段抽取 + evidence 输出")
    print("=" * 60)

    extractor = OCRExtractor(provider="rapidocr", model_size="small")
    image_path = "tests/fixtures/label_sample.jpg"

    if not os.path.exists(image_path):
        print(f"SKIP: {image_path} 不存在")
        return

    result = extractor.extract(
        image_path,
        evidence_id="ev_test_001",
        material_id="mat_label_001",
        page=1,
    )

    print(f"\nexecution_status: {result.get('execution_status')}")

    # facts
    print(f"\n{'字段':<20} {'状态':<15} {'值'}")
    print("-" * 60)
    for fact in result.get("facts", []):
        value = fact.get("value") or "(null)"
        status = fact.get("status")
        key = fact.get("key")
        refs = fact.get("evidence_refs", [])
        print(f"{key:<20} {status:<15} {value}")
        assert refs, f"❌ {key} 缺少 evidence_refs"
    print(f"\n✅ 所有 {len(result.get('facts', []))} 个 fact 均挂载了 evidence_refs")

    # evidence
    evidence_list = result.get("evidence", [])
    print(f"\nevidence 条目数: {len(evidence_list)}")
    for ev in evidence_list:
        print(f"  evidence_id: {ev['evidence_id']}")
        print(f"  material_id:  {ev['material_id']}")
        print(f"  page:         {ev['page']}")
        print(f"  evidence_text:{ev['evidence_text'][:50]}...")
        assert ev["evidence_id"], "evidence_id 不能为空"
        assert ev["material_id"], "material_id 不能为空"
        assert ev["evidence_text"].strip(), "evidence_text 不能为空（A 要求）"
    print("✅ evidence 格式符合 team-0.2 合约")


def test_blank_image():
    print("\n" + "=" * 60)
    print("测试 2：空白图")
    print("=" * 60)

    extractor = OCRExtractor(provider="rapidocr", model_size="small")

    from PIL import Image
    blank_path = "tests/fixtures/blank_1x1.jpg"
    if not os.path.exists("tests/fixtures"):
        os.makedirs("tests/fixtures")
    Image.new("RGB", (1, 1), "white").save(blank_path)

    result = extractor.extract(
        blank_path,
        evidence_id="ev_blank_001",
        material_id="mat_blank_001",
        page=1,
    )

    print(f"\nexecution_status: {result.get('execution_status')}")

    for fact in result.get("facts", []):
        key = fact.get("key")
        status = fact.get("status")
        print(f"  {key}: {status}")
        if key == "batch_number":
            assert status == "unreadable", f"应为 unreadable，实际 {status}"
        elif key == "void_mark":
            assert fact.get("value") == "false", f"void_mark 应为 false，实际 {fact.get('value')}"
        else:
            assert status == "absent", f"{key} 应为 absent，实际 {status}"

    print("✅ 空白图测试通过")


def test_void_mark_true():
    """验证作废标记在含 VOID 文字的图片上返回 true"""
    print("\n" + "=" * 60)
    print("测试 3：作废标记识别")
    print("=" * 60)

    from PIL import Image, ImageDraw
    void_path = "tests/fixtures/void_label.jpg"
    img = Image.new("RGB", (500, 400), "white")
    d = ImageDraw.Draw(img)
    d.text((50, 50), "VOID", fill="black")
    d.text((50, 120), "20320229-753", fill="black")
    d.text((50, 190), "Model: ABC12345", fill="black")
    img.save(void_path)

    extractor = OCRExtractor(provider="rapidocr", model_size="small")
    result = extractor.extract(void_path, evidence_id="ev_void_001", material_id="mat_void_001", page=1)

    vm_facts = [f for f in result["facts"] if f["key"] == "void_mark"]
    assert len(vm_facts) == 1, "应有且只有一个 void_mark fact"
    assert vm_facts[0]["value"] == "true", f"含 VOID 应返回 true，实际 {vm_facts[0]['value']}"
    print(f"  void_mark: {vm_facts[0]['value']} ✅")


def test_evidence_refs_compatibility():
    """验证 evidence_refs 格式能被 A 的 _evidence_refs() 消费"""
    print("\n" + "=" * 60)
    print("测试 4：evidence_refs 格式兼容性")
    print("=" * 60)

    extractor = OCRExtractor(provider="rapidocr", model_size="small")
    image_path = "tests/fixtures/label_sample.jpg"

    if not os.path.exists(image_path):
        print("SKIP")
        return

    result = extractor.extract(
        image_path,
        evidence_id="ev_compat_001",
        material_id="mat_compat_001",
        page=1,
    )

    # 验证 evidence 存在且 ID 匹配
    evidence_ids = {ev["evidence_id"] for ev in result.get("evidence", [])}
    assert evidence_ids, "应有至少一条 evidence"

    for fact in result.get("facts", []):
        refs = fact.get("evidence_refs", [])
        assert isinstance(refs, list), "evidence_refs 应为 list"
        for ref in refs:
            assert isinstance(ref, str), f"ref {ref} 应为字符串"
            assert ref in evidence_ids, f"ref {ref} 应指向存在的 evidence_id"

    print(f"  evidence_ids: {evidence_ids}")
    print("✅ evidence_refs 格式兼容 A 的 _evidence_refs() 解析")


if __name__ == "__main__":
    test_real_image()
    test_blank_image()
    test_void_mark_true()
    test_evidence_refs_compatibility()
    print("\n" + "🎉" * 20)
    print("阶段 4 facts + evidence 全部测试通过")
    print("🎉" * 20)