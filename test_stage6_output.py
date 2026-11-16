"""
Stage 6: 证据链整合与最终输出
验收标准：
1. extract() 返回完整 BResult 结构（facts/evidence/relations/missing_materials/conflicts/warnings）
2. 所有 fact 挂载 evidence_refs，指向有效 evidence_id
3. relation 字段正确输出（same_label/carrier/tag_link_visible）
4. JSON 序列化不报错，字段非空
5. 空白图返回 batch_number=unreadable，其余 absent，relations 为空
"""
import sys
import json
import unittest

sys.path.insert(0, "src")

from evidence.ocr_extractor import OCRExtractor
from evidence.types import BResult, Fact, Evidence


class TestStage6Output(unittest.TestCase):

    def setUp(self):
        self.extractor = OCRExtractor()

    def test_01_full_output_structure(self):
        """真实图片：返回完整 BResult 顶层字段"""
        result = self.extractor.extract(
            image_path="tests/fixtures/sample_label.png",
            material_id="MAT-001",
            page=1,
            unit_id="unit_001",
        )
        # 顶层字段存在
        self.assertIn("facts", result)
        self.assertIn("evidence", result)
        self.assertIn("relations", result)
        self.assertIn("missing_materials", result)
        self.assertIn("conflicts", result)
        self.assertIn("warnings", result)

    def test_02_facts_have_evidence_refs(self):
        """所有 fact 挂载 evidence_refs，指向有效 evidence_id"""
        result = self.extractor.extract(
            image_path="tests/fixtures/sample_label.png",
            material_id="MAT-001",
            page=1,
            unit_id="unit_001",
        )
        evidence_ids = {e["evidence_id"] for e in result["evidence"]}
        for fact in result["facts"]:
            if fact.get("value") and fact.get("value") != "absent":
                self.assertIn(fact["evidence_refs"][0], evidence_ids)

    def test_03_relations_output(self):
        """relation 字段正确输出"""
        result = self.extractor.extract(
            image_path="tests/fixtures/sample_label.png",
            material_id="MAT-001",
            page=1,
            unit_id="unit_001",
        )
        relations = result["relations"]
        # 至少包含三个关系字段
        self.assertIn("same_label", relations)
        self.assertIn("carrier", relations)
        self.assertIn("tag_link_visible", relations)

    def test_04_json_serializable(self):
        """JSON 序列化不报错"""
        result = self.extractor.extract(
            image_path="tests/fixtures/sample_label.png",
            material_id="MAT-001",
            page=1,
            unit_id="unit_001",
        )
        # 能正常序列化
        json_str = json.dumps(result, ensure_ascii=False, indent=2)
        self.assertIsInstance(json_str, str)
        self.assertGreater(len(json_str), 10)

    def test_05_blank_image_output(self):
        """空白图：facts 合理，relations 为空"""
        result = self.extractor.extract(
            image_path="tests/fixtures/blank_1x1.jpg",
            material_id="MAT-002",
            page=1,
            unit_id="unit_002",
        )
        # batch_number: value=None, status=unreadable
        batch_fact = next((f for f in result["facts"] if f["key"] == "batch_number"), None)
        self.assertIsNotNone(batch_fact)
        self.assertIsNone(batch_fact["value"])
        self.assertEqual(batch_fact["status"], "unreadable")
        # relations 全为空（value 为 None）
        for rel in result["relations"].values():
            self.assertIsNone(rel["value"])


if __name__ == "__main__":
    unittest.main()