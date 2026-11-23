"""Unit checks for the F06 warning-text judges (R031–R036).

These rules read the warning/instruction text printed on the package or the
instruction sheet. B has no typed facts for these phrases yet, so the judges
recover them from ``evidence_text`` with two views: compacted (whitespace
removed, so Chinese phrases may wrap lines) and spaced (whitespace collapsed,
so "Keep dry" keeps its inner space and its exact case).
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
INST = "mat-instruction"


def material(material_id, role="package_photos", page=1):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": page,
    }


def package_materials(with_instruction=False):
    items = [material(PKG, "package_photos", 1)]
    if with_instruction:
        items.append(material(INST, "instruction_photos", 1))
    return items


def make_context(rule_id, *, version="3.0", metadata=None, material_list=None,
                 unit="unit-f06", review_date="2029-03-01"):
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f06",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": review_date,
        "metadata": dict(metadata or {}),
        "materials": material_list if material_list is not None else package_materials(),
    }


def make_artifact(rule_id, version="3.0"):
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "规则原文"},
        "config": {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"},
    }


def line_evidence(text, *, material_id=PKG, evidence_id="ev-1", page=1):
    role = "instruction_photos" if material_id == INST else "package_photos"
    return {
        "evidence_id": evidence_id,
        "source": role,
        "material_id": material_id,
        "page": page,
        "bbox": [0.1, 0.1, 0.9, 0.2],
        "location": "警示行",
        "evidence_text": text,
        "confidence": 0.9,
    }


def lines(*texts, material_id=PKG):
    """One evidence record per line: the pipeline keys evidence by id."""
    return [
        line_evidence(text, material_id=material_id,
                      evidence_id="ev-%s-%d" % (material_id, index))
        for index, text in enumerate(texts)
    ]


def judge(context, facts=(), evidence=(), missing=(), artifact=None):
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
    if artifact is None:
        artifact = make_artifact(context["rule_id"], context["rule_version"])
    return team_a.judge(context, b_result, artifact)


def verdict(result):
    return result.get("verdict"), result.get("reason_code")


class R031PracticeNoticeTests(unittest.TestCase):
    """R031：包装须完整出现“仅供练习使用”六个汉字。"""

    def test_complete_notice_passes(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("仅供练习使用"))
        self.assertEqual(("pass", "practice_notice_complete"), verdict(result))

    def test_notice_split_across_lines_passes(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("仅供练习", "使用"))
        self.assertEqual(("pass", "practice_notice_complete"), verdict(result))

    def test_only_practice_use_is_rejected(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("练习用"))
        self.assertEqual(("reject", "practice_notice_incomplete"), verdict(result))

    def test_missing_character_is_rejected(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("仅供练习使"))
        self.assertEqual(("reject", "practice_notice_incomplete"), verdict(result))

    def test_homophone_replacement_is_rejected(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("仅供连习使用"))
        self.assertEqual(("reject", "practice_notice_incomplete"), verdict(result))

    def test_no_notice_is_rejected(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("型号：EDU-753"))
        self.assertEqual(("reject", "practice_notice_missing"), verdict(result))

    def test_unreadable_notice_is_ambiguous(self):
        context = make_context("R031")
        result = judge(context, evidence=lines("{MASK}"))
        self.assertEqual(("ambiguous", "practice_notice_unreadable"), verdict(result))


class R032ContradictoryUsageTests(unittest.TestCase):
    """R032：同一包装不得同时出现室内/室外两句矛盾文案。"""

    def test_both_phrases_are_rejected(self):
        context = make_context("R032")
        result = judge(context, evidence=lines("仅供室内使用", "适合室外长期放置"))
        self.assertEqual(("reject", "usage_statement_conflict"), verdict(result))

    def test_indoor_only_passes(self):
        context = make_context("R032")
        result = judge(context, evidence=lines("仅供室内使用"))
        self.assertEqual(("pass", "usage_statements_consistent"), verdict(result))

    def test_outdoor_only_passes(self):
        context = make_context("R032")
        result = judge(context, evidence=lines("适合室外长期放置"))
        self.assertEqual(("pass", "usage_statements_consistent"), verdict(result))

    def test_neither_passes(self):
        context = make_context("R032")
        result = judge(context, evidence=lines("型号：EDU-753"))
        self.assertEqual(("pass", "usage_statements_consistent"), verdict(result))

    def test_unreadable_is_ambiguous(self):
        context = make_context("R032")
        result = judge(context, evidence=lines("{MASK}"))
        self.assertEqual(("ambiguous", "usage_statement_unreadable"), verdict(result))


class R033StepOrderTests(unittest.TestCase):
    """R033：组装步骤按顺序 1 连接底座、2 固定主体、3 检查连接。"""

    def test_steps_in_order_pass(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines(
            "1 连接底座", "2 固定主体", "3 检查连接", material_id=INST))
        self.assertEqual(("pass", "steps_in_order"), verdict(result))

    def test_missing_step_is_rejected(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines(
            "1 连接底座", "3 检查连接", material_id=INST))
        self.assertEqual(("reject", "step_missing"), verdict(result))

    def test_duplicated_number_is_rejected(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines(
            "1 连接底座", "1 固定主体", "3 检查连接", material_id=INST))
        self.assertEqual(("reject", "step_number_duplicated"), verdict(result))

    def test_reversed_order_is_rejected(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines(
            "1 连接底座", "3 检查连接", "2 固定主体", material_id=INST))
        self.assertEqual(("reject", "step_order_reversed"), verdict(result))

    def test_wrong_number_is_rejected(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines(
            "1 连接底座", "2 固定主体", "4 检查连接", material_id=INST))
        self.assertEqual(("reject", "step_number_invalid"), verdict(result))

    def test_no_steps_at_all_is_rejected(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines("使用说明", material_id=INST))
        self.assertEqual(("reject", "step_missing"), verdict(result))

    def test_unreadable_steps_are_ambiguous(self):
        context = make_context("R033", material_list=package_materials(with_instruction=True))
        result = judge(context, evidence=lines("1 连接底座", "{MASK}", material_id=INST))
        self.assertEqual(("ambiguous", "steps_unreadable"), verdict(result))


class R034DetachableNoticeTests(unittest.TestCase):
    """R034：可收纳拆卸的商品须同时给出两条拆卸说明，不得互换。"""

    def _ctx(self, detachable):
        metadata = {} if detachable is None else {"declared_detachable": detachable}
        return make_context("R034", metadata=metadata)

    def test_not_detachable_is_not_applicable(self):
        result = judge(self._ctx(False), evidence=lines("型号：EDU-753"))
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))

    def test_both_notices_pass(self):
        result = judge(self._ctx(True), evidence=lines(
            "使用时不可拆卸", "收纳时可拆卸"))
        self.assertEqual(("pass", "detachable_notice_complete"), verdict(result))

    def test_swapped_notices_are_rejected(self):
        result = judge(self._ctx(True), evidence=lines(
            "使用时可拆卸", "收纳时不可拆卸"))
        self.assertEqual(("reject", "detachable_notice_swapped"), verdict(result))

    def test_only_one_notice_is_rejected(self):
        result = judge(self._ctx(True), evidence=lines("使用时不可拆卸"))
        self.assertEqual(("reject", "detachable_notice_missing"), verdict(result))

    def test_no_notice_is_rejected(self):
        result = judge(self._ctx(True), evidence=lines("型号：EDU-753"))
        self.assertEqual(("reject", "detachable_notice_missing"), verdict(result))

    def test_missing_declaration_is_ambiguous(self):
        result = judge(self._ctx(None), evidence=lines("使用时不可拆卸"))
        self.assertEqual(("ambiguous", "detachable_declaration_unknown"), verdict(result))

    def test_unreadable_notice_is_ambiguous(self):
        result = judge(self._ctx(True), evidence=lines("{MASK}"))
        self.assertEqual(("ambiguous", "detachable_notice_unreadable"), verdict(result))


class R035LanguageStatementTests(unittest.TestCase):
    """R035：关键句与 language_mode 一致；英文按原文精确比较。"""

    def _ctx(self, mode):
        metadata = {} if mode is None else {"language_mode": mode}
        return make_context("R035", metadata=metadata)

    def test_chinese_mode_with_chinese_passes(self):
        result = judge(self._ctx("中文"), evidence=lines("保持干燥"))
        self.assertEqual(("pass", "statement_present"), verdict(result))

    def test_chinese_mode_missing_is_rejected(self):
        result = judge(self._ctx("中文"), evidence=lines("型号：EDU-753"))
        self.assertEqual(("reject", "statement_missing"), verdict(result))

    def test_english_mode_exact_case_passes(self):
        result = judge(self._ctx("英文"), evidence=lines("Keep dry"))
        self.assertEqual(("pass", "statement_present"), verdict(result))

    def test_english_mode_lowercase_is_rejected(self):
        result = judge(self._ctx("英文"), evidence=lines("keep dry"))
        self.assertEqual(("reject", "statement_missing"), verdict(result))

    def test_english_mode_chinese_does_not_substitute(self):
        result = judge(self._ctx("英文"), evidence=lines("保持干燥"))
        self.assertEqual(("reject", "statement_missing"), verdict(result))

    def test_bilingual_mode_with_both_passes(self):
        result = judge(self._ctx("双语"), evidence=lines("保持干燥", "Keep dry"))
        self.assertEqual(("pass", "statement_present"), verdict(result))

    def test_bilingual_mode_missing_one_is_rejected(self):
        result = judge(self._ctx("双语"), evidence=lines("保持干燥"))
        self.assertEqual(("reject", "statement_missing"), verdict(result))

    def test_missing_mode_is_ambiguous(self):
        result = judge(self._ctx(None), evidence=lines("保持干燥"))
        self.assertEqual(("ambiguous", "language_mode_unknown"), verdict(result))

    def test_unreadable_statement_is_ambiguous(self):
        result = judge(self._ctx("中文"), evidence=lines("{MASK}"))
        self.assertEqual(("ambiguous", "statement_unreadable"), verdict(result))


class R036NegationTests(unittest.TestCase):
    """R036：需要“请勿倒置”的包装不得只写“请倒置”或“倒置”。"""

    def test_full_negation_passes(self):
        context = make_context("R036")
        result = judge(context, evidence=lines("请勿倒置"))
        self.assertEqual(("pass", "negation_preserved"), verdict(result))

    def test_please_invert_without_negation_is_rejected(self):
        context = make_context("R036")
        result = judge(context, evidence=lines("请倒置"))
        self.assertEqual(("reject", "negation_missing"), verdict(result))

    def test_bare_invert_is_rejected(self):
        context = make_context("R036")
        result = judge(context, evidence=lines("倒置"))
        self.assertEqual(("reject", "negation_missing"), verdict(result))

    def test_no_invert_mention_is_not_applicable(self):
        context = make_context("R036")
        result = judge(context, evidence=lines("型号：EDU-753"))
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))

    def test_unreadable_negation_is_ambiguous(self):
        context = make_context("R036")
        result = judge(context, evidence=lines("{MASK}"))
        self.assertEqual(("ambiguous", "negation_unreadable"), verdict(result))


class VersionIsolationTests(unittest.TestCase):
    def test_f06_rules_reject_unknown_versions(self):
        context = make_context("R031", version="3.1")
        result = judge(context, evidence=lines("仅供练习使用"))
        self.assertEqual("error", result.get("execution_status"))
        self.assertEqual("rule_version_unsupported", result.get("error_code"))
        self.assertNotIn("verdict", result)


class R035PublicCaseTests(unittest.TestCase):
    """Gold regression for the public R035 units (DEV-40 ~ DEV-43)."""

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

    def _run(self, item, gold):
        materials_list = [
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
                ))
        context = make_context(
            item["rule_id"], metadata=item.get("metadata") or {},
            material_list=materials_list, unit=item["audit_unit_id"],
        )
        return judge(context, evidence=evidence)

    @unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "needs the official package")
    def test_public_cases_match_gold(self):
        cases = [
            item for item in self.inputs
            if item.get("rule_id") == "R035" and item["audit_unit_id"] in self.gold
        ]
        self.assertEqual(4, len(cases))
        labels = []
        for item in sorted(cases, key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"]):
            gold = self.gold[item["audit_unit_id"]]
            result = self._run(item, gold)
            self.assertEqual(gold["label"], result.get("verdict"), msg=gold.get("case_name"))
            labels.append(result.get("verdict"))
        self.assertEqual(["pass", "pass", "reject", "reject"], labels)


if __name__ == "__main__":
    unittest.main()
