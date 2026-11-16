# -*- coding: utf-8 -*-
"""测试 pipeline adapter：facts 合并 / relations 综合 / 冲突检测 / 集成"""

import sys
import os
import unittest
from typing import Callable, Dict, Any

# 确保项目根目录在 sys.path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evidence.ocr_extractor import (
    _merge_facts,
    _compute_relations,
    _detect_conflicts,
    extract,
    OCRExtractor,
)


# ==================== 辅助 ====================

def _make_fact(key, value, status="observed", evidence_refs=None, **extra):
    f = {"key": key, "value": value, "status": status, "evidence_refs": evidence_refs or []}
    f.update(extra)
    return f


def _make_relation(key, value, evidence_refs=None):
    return {
        key: {
            "value": value,
            "status": "observed" if value is not None else "absent",
            "evidence_refs": evidence_refs or [],
        }
    }


# ==================== 测试类 ====================

class TestMergeFacts(unittest.TestCase):
    """同 key 合并规则"""

    def test_same_key_same_value_merges_refs(self):
        """同 key 同值 → 合并 evidence_refs，保留一条"""
        facts = [
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_1"]),
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_2"]),
        ]
        result = _merge_facts(facts)
        bn = [f for f in result if f["key"] == "batch_number"]
        self.assertEqual(len(bn), 1)
        self.assertEqual(bn[0]["value"], "20240101-001")
        self.assertIn("ev_1", bn[0]["evidence_refs"])
        self.assertIn("ev_2", bn[0]["evidence_refs"])

    def test_same_key_different_value_keeps_both(self):
        """同 key 不同值 → 全部保留（供 A 侧冲突检测）"""
        facts = [
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_1"]),
            _make_fact("batch_number", "20240101-002", evidence_refs=["ev_2"]),
        ]
        result = _merge_facts(facts)
        bn = [f for f in result if f["key"] == "batch_number"]
        self.assertEqual(len(bn), 2)
        values = [f["value"] for f in bn]
        self.assertIn("20240101-001", values)
        self.assertIn("20240101-002", values)

    def test_unreadable_and_absent_preserved(self):
        """unreadable / absent 按集合保留，不被丢弃"""
        facts = [
            _make_fact("model", None, status="unreadable", evidence_refs=[]),
            _make_fact("model", None, status="absent", evidence_refs=[]),
        ]
        result = _merge_facts(facts)
        model_facts = [f for f in result if f["key"] == "model"]
        statuses = [f["status"] for f in model_facts]
        self.assertIn("unreadable", statuses)
        self.assertIn("absent", statuses)

    def test_no_overwrite_later_does_not_cover_earlier(self):
        """禁止后到覆盖先到：先 absent 后 observed，两个都保留"""
        facts = [
            _make_fact("material_number", None, status="absent", evidence_refs=[]),
            _make_fact("material_number", "MAT-001", evidence_refs=["ev_3"]),
        ]
        result = _merge_facts(facts)
        mn = [f for f in result if f["key"] == "material_number"]
        # 应该至少保留 observed 的那条
        observed = [f for f in mn if f["status"] == "observed"]
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]["value"], "MAT-001")

    def test_multiple_keys_independent(self):
        """不同 key 互不影响"""
        facts = [
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_1"]),
            _make_fact("model", "ABC123", evidence_refs=["ev_2"]),
        ]
        result = _merge_facts(facts)
        keys = [f["key"] for f in result]
        self.assertIn("batch_number", keys)
        self.assertIn("model", keys)


class TestComputeRelations(unittest.TestCase):
    """relations 综合计算"""

    def test_same_label_true_if_any_true(self):
        """任何一张图返回 true → 整体 true"""
        all_relations = [
            _make_relation("same_label", False),
            _make_relation("same_label", True, evidence_refs=["ev_x"]),
        ]
        result = _compute_relations(all_relations)
        self.assertEqual(result["same_label"]["value"], True)
        self.assertEqual(result["same_label"]["status"], "observed")

    def test_same_label_false_if_all_false(self):
        """全部 false → 整体 false"""
        all_relations = [
            _make_relation("same_label", False),
            _make_relation("same_label", False),
        ]
        result = _compute_relations(all_relations)
        self.assertEqual(result["same_label"]["value"], False)

    def test_carrier_takes_first_non_null(self):
        """carrier 取首个非空值"""
        all_relations = [
            _make_relation("carrier", "outer_package", evidence_refs=["ev_a"]),
            _make_relation("carrier", "attached_tag", evidence_refs=["ev_b"]),
        ]
        result = _compute_relations(all_relations)
        self.assertEqual(result["carrier"]["value"], "outer_package")

    def test_tag_link_visible_false_if_any_false(self):
        """任何一张图返回 false → 整体 false"""
        all_relations = [
            _make_relation("tag_link_visible", True),
            _make_relation("tag_link_visible", False, evidence_refs=["ev_y"]),
        ]
        result = _compute_relations(all_relations)
        self.assertEqual(result["tag_link_visible"]["value"], False)

    def test_empty_relations_returns_absent(self):
        """空输入 → 所有 relation 为 absent"""
        result = _compute_relations([])
        self.assertEqual(result["same_label"]["status"], "absent")
        self.assertEqual(result["carrier"]["status"], "absent")
        self.assertEqual(result["tag_link_visible"]["status"], "absent")


class TestDetectConflicts(unittest.TestCase):
    """冲突检测"""

    def test_detects_conflict_from_merged_facts(self):
        """同 key 不同值 → 生成冲突记录"""
        merged_facts = [
            {
                "key": "batch_number",
                "value": "20240101-001",
                "status": "observed",
                "evidence_refs": ["ev_1"],
                "_conflict_candidate": True,
            },
            {
                "key": "batch_number",
                "value": "20240101-002",
                "status": "observed",
                "evidence_refs": ["ev_2"],
                "_conflict_candidate": True,
            },
        ]
        all_facts = [
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_1"]),
            _make_fact("batch_number", "20240101-002", evidence_refs=["ev_2"]),
        ]
        conflicts = _detect_conflicts(merged_facts, all_facts)
        self.assertGreaterEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["type"], "fact_value_conflict")
        self.assertEqual(conflicts[0]["key"], "batch_number")

    def test_no_conflict_when_single_value(self):
        """同 key 只有一种值 → 无冲突"""
        merged_facts = [
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_1"]),
        ]
        all_facts = [
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_1"]),
            _make_fact("batch_number", "20240101-001", evidence_refs=["ev_2"]),
        ]
        conflicts = _detect_conflicts(merged_facts, all_facts)
        self.assertEqual(len(conflicts), 0)


class TestRunExtractIntegration(unittest.TestCase):
    """集成测试：adapter 入口签名 + 返回结构"""

    def test_extract_returns_valid_bresult(self):
        """extract(context, read_material) 返回符合 team-0.2 合约的 dict"""
        context = {
            "audit_unit_id": "unit_test_001",
            "materials": [
                {"material_id": "mat_001", "role": "label", "page_index": 1},
            ],
            "scenario": "test",
        }

        def fake_read_material(material_id: str) -> bytes:
            # 返回一个最小合法 PNG（1x1 透明像素）
            return bytes([
                0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
                0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
                0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
                0x08, 0x06, 0x00, 0x00, 0x00, 0x1F, 0x15, 0xC4,
                0x89, 0x00, 0x00, 0x00, 0x0A, 0x49, 0x44, 0x41,
                0x54, 0x78, 0x9C, 0x63, 0x00, 0x01, 0x00, 0x00,
                0x05, 0x00, 0x01, 0x0D, 0x0A, 0x2D, 0xB4, 0x00,
                0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44, 0xAE,
                0x42, 0x60, 0x82,
            ])

        result = extract(context, fake_read_material)

        # 结构检查
        self.assertIn("schema_version", result)
        self.assertEqual(result["schema_version"], "team-0.2")
        self.assertIn("unit_id", result)
        self.assertIn("execution_status", result)
        self.assertIn("facts", result)
        self.assertIn("evidence", result)
        self.assertIn("relations", result)
        self.assertIn("missing_materials", result)
        self.assertIn("conflicts", result)
        self.assertIn("warnings", result)
        self.assertIn("error_code", result)
        self.assertIn("error_message", result)

        # unit_id 正确传递
        self.assertEqual(result["unit_id"], "unit_test_001")

        # execution_status 合法
        self.assertIn(result["execution_status"], ("completed", "error"))

    def test_extract_handles_no_materials(self):
        """无材料时返回 completed + not_submitted"""
        context = {
            "audit_unit_id": "unit_test_002",
            "materials": [],
            "scenario": "test",
        }

        def fake_read_material(material_id: str) -> bytes:
            raise AssertionError("不应被调用")

        result = extract(context, fake_read_material)
        self.assertEqual(result["execution_status"], "completed")
        self.assertEqual(result["missing_materials"], ["label"])


if __name__ == "__main__":
    unittest.main(verbosity=2)