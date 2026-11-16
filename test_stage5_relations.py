# -*- coding: utf-8 -*-
"""阶段5：关系事实 same_label / carrier / tag_link_visible 测试"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from src.evidence.ocr_stage7 import OCRExtractor


def test_same_label_on_pack_label():
    """测试1：包装标签图 → same_label 应为 true"""
    print("=" * 60)
    print("测试 1：same_label 在包装标签图上应为 true")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/sample_label.png"

    if not os.path.exists(image_path):
        print(f"⚠️  跳过：{image_path} 不存在")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_rel_001")
    same_label_relation = result["relations"].get("same_label")

    assert same_label_relation is not None, "❌ 缺少 same_label relation"
    print(f"same_label: value={same_label_relation['value']}, status={same_label_relation['status']}")
    print(f"evidence_refs: {same_label_relation.get('evidence_refs', [])}")

    # 包装图上型号和材料编号在同一标签内 → true
    value = same_label_relation["value"]
    assert value is True or value == "true", f"❌ 期望 same_label=true，实际 {same_label_relation['value']}"
    assert same_label_relation["status"] == "observed"
    assert same_label_relation.get("evidence_refs"), "❌ same_label 缺少 evidence_refs"

    print("✅ 测试1通过")
    return True


def test_carrier_on_pack_label():
    """测试2：包装标签图 → carrier 应为 outer_package"""
    print("\n" + "=" * 60)
    print("测试 2：carrier 在包装标签图上应为 outer_package")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/sample_label.png"

    if not os.path.exists(image_path):
        print(f"⚠️  跳过：{image_path} 不存在")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_rel_002")
    carrier_relation = result["relations"].get("carrier")

    assert carrier_relation is not None, "❌ 缺少 carrier relation"
    print(f"carrier: value={carrier_relation['value']}, status={carrier_relation['status']}")

    # 包装图上有"包装资料"标题 → outer_package
    assert carrier_relation["value"] == "outer_package", f"❌ 期望 carrier=outer_package，实际 {carrier_relation['value']}"
    assert carrier_relation["status"] == "observed"

    print("✅ 测试2通过")
    return True


def test_tag_link_visible_on_pack_label():
    """测试3：包装标签图 → tag_link_visible 应为 false（无附签特征）"""
    print("\n" + "=" * 60)
    print("测试 3：tag_link_visible 在包装标签图上应为 false")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/sample_label.png"

    if not os.path.exists(image_path):
        print(f"⚠️  跳过：{image_path} 不存在")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_rel_003")
    link_relation = result["relations"].get("tag_link_visible")

    assert link_relation is not None, "❌ 缺少 tag_link_visible relation"
    print(f"tag_link_visible: value={link_relation['value']}, status={link_relation['status']}")

    # 包装图无附签特征 → false
    value = link_relation["value"]
    assert value is False or value == "false", f"❌ 期望 tag_link_visible=false，实际 {link_relation['value']}"

    print("✅ 测试3通过")
    return True


def test_void_image_relations():
    """测试4：VOID 图上关系事实应合理"""
    print("\n" + "=" * 60)
    print("测试 4：VOID 图上的关系事实")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/void_label.jpg"

    if not os.path.exists(image_path):
        print(f"⚠️  跳过：{image_path} 不存在")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_rel_004")

    same_label_relation = result["relations"].get("same_label")
    assert same_label_relation is not None
    print(f"same_label: value={same_label_relation['value']}, status={same_label_relation['status']}")
    # VOID 图只有型号无材料编号 → unreadable
    assert same_label_relation["status"] in ("unreadable", "observed"), "❌ same_label 状态异常"

    carrier_relation = result["relations"].get("carrier")
    assert carrier_relation is not None
    print(f"carrier: value={carrier_relation['value']}, status={carrier_relation['status']}")

    print("✅ 测试4通过")
    return True


def test_date_image_relations():
    """测试5：日期/证书图上的关系事实"""
    print("\n" + "=" * 60)
    print("测试 5：日期/证书图上的关系事实")
    print("=" * 60)

    extractor = OCRExtractor()
    image_path = "tests/fixtures/date_label.png"

    if not os.path.exists(image_path):
        print(f"⚠️  跳过：{image_path} 不存在")
        return None

    result = extractor.extract(image_path=image_path, evidence_id="ev_rel_005")

    same_label_relation = result["relations"].get("same_label")
    assert same_label_relation is not None
    print(f"same_label: value={same_label_relation['value']}, status={same_label_relation['status']}")

    carrier_relation = result["relations"].get("carrier")
    assert carrier_relation is not None
    print(f"carrier: value={carrier_relation['value']}, status={carrier_relation['status']}")

    print("✅ 测试5通过")
    return True


if __name__ == "__main__":
    print("开始阶段5 关系事实抽取测试...\n")

    tests = [
        ("same_label 包装图", test_same_label_on_pack_label),
        ("carrier 包装图", test_carrier_on_pack_label),
        ("tag_link_visible 包装图", test_tag_link_visible_on_pack_label),
        ("VOID 图关系", test_void_image_relations),
        ("日期图关系", test_date_image_relations),
    ]

    passed = 0
    failed = 0
    skipped = 0

    for name, test_func in tests:
        print(f"\n{'─' * 60}")
        print(f"▶ {name}")
        print("─" * 60)
        try:
            result = test_func()
            if result is None:
                skipped += 1
                print(f"  ⚠️  跳过")
            elif result:
                passed += 1
                print(f"  ✅ 通过")
            else:
                failed += 1
                print(f"  ❌ 失败")
        except AssertionError as e:
            print(f"\n❌ 失败: {e}")
            failed += 1
        except Exception as e:
            print(f"\n💥 异常: {e}")
            import traceback
            traceback.print_exc()
            failed += 1

    print("\n" + "=" * 60)
    print(f"测试结果: {passed} 通过, {failed} 失败, {skipped} 跳过")
    print("=" * 60)

    if failed > 0:
        sys.exit(1)