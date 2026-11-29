"""A 侧 ``iteration_decider``：判定策略、引用合法性、候选配置更新与端到端迭代。"""

from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from src.artifacts import build, load_artifacts
from src.iteration import _validate_decisions
from src.protocol import Protocol, resolve_official_dir
import team_a
import team_a_iteration


PROJECT = Path(__file__).resolve().parents[1]
RULE_30 = (
    "在练习市场 Q，申报类别为“桌面灯”且供电方式为“可充电”的单件商品，应按以下要求提交包装实拍图。\n\n"
    "1. 包装上应清晰展示一个“型号”字段和一个“材料编号”字段。型号经总则规定的型号归一化后，应与商品申报型号一致。\n"
    "2. 上述两个字段应出现在同一张标签上。包装最长边不小于 100 毫米时，标签应印制或粘贴在外包装上；"
    "包装最长边小于 100 毫米时，可使用固定在包装上的附签。\n"
    "3. 覆盖型号可以列出多个完整型号，必须包含申报型号；不接受通配符、系列简称或外观相似替代。\n"
    "5. 同一包装的多份未作废标签存在不同的“材料编号”值，视为材料冲突，判为 ambiguous。\n"
)
RULE_31 = RULE_30.replace("100 毫米", "80 毫米")


def artifacts(threshold=100.0, version="3.0", rule_text=RULE_30):
    """Frozen artifact table as ``src/iteration.py`` passes it to the decider."""
    config = {
        "mode": "team",
        "extractor": "src.evidence.ocr_full:extract",
        "judge": "team_a:judge",
        "rules": {"B001": {"thresholds_mm": {version: threshold}}},
    }
    return {("B001", version): {
        "rule": {"rule_id": "B001", "version": version, "rule_text": rule_text},
        "config": config,
    }}


def task(unit="u-1", version="3.0"):
    return {"audit_unit_id": unit, "rule_id": "B001", "rule_version": version, "materials": []}


def feedback(*proposals, version="3.0"):
    return {"schema_version": "1.3.1", "feedback_id": "f-1", "base_artifact_sha256": "0" * 64,
            "items": [{"packet_id": "p%d" % (index + 1), "audit_unit_id": "u%d" % (index + 1),
                       "teacher_proposal": text, "teacher_source": "teacher"}
                      for index, text in enumerate(proposals)]}


class DecisionTests(unittest.TestCase):
    def decide(self, proposals, *, threshold=100.0, rule_text=RULE_30, version="3.0"):
        rows = feedback(*proposals, version=version)
        contexts = {row["audit_unit_id"]: task(row["audit_unit_id"], version) for row in rows["items"]}
        frozen = artifacts(threshold, version, rule_text)
        result = team_a_iteration.decide(deepcopy(rows), deepcopy(list(contexts.values())), deepcopy(frozen))
        _validate_decisions(result, rows, contexts, frozen)  # 契约校验，引用必须是原文子串
        return result

    def test_every_packet_gets_exactly_one_decision(self):
        result = self.decide([
            "第 1 项要求型号归一化后与申报型号一致，当前实现没有归一化。",
            "把分界改成 120 毫米，这样 90 mm 也能用附签。",
            "整体再严格一点。",
        ])
        self.assertEqual([row["packet_id"] for row in result["decisions"]], ["p1", "p2", "p3"])
        self.assertEqual([row["decision"] for row in result["decisions"]], ["accept", "reject", "defer"])
        self.assertEqual(result["updates"], [])

    def test_threshold_drift_is_repaired_from_the_frozen_rule_text(self):
        result = self.decide(["90 mm 的判定不对。"], threshold=120.0)
        decision = result["decisions"][0]
        self.assertEqual(decision["decision"], "accept")
        self.assertIn("100", decision["reason"])
        self.assertIn("120", decision["reason"])
        self.assertEqual(len(result["updates"]), 1)
        update = result["updates"][0]
        self.assertEqual((update["rule_id"], update["rule_version"]), ("B001", "3.0"))
        self.assertEqual(update["packet_ids"], ["p1"])
        self.assertEqual(update["config"]["rules"]["B001"]["thresholds_mm"]["3.0"], 100)
        self.assertEqual(update["config"]["mode"], "team")

    def test_threshold_change_that_contradicts_the_rule_is_rejected(self):
        result = self.decide(["建议把分界改成 120 毫米。"])
        decision = result["decisions"][0]
        self.assertEqual(decision["decision"], "reject")
        self.assertIn("120", decision["reason"])
        self.assertIn("100 毫米", decision["rule_citations"][0]["quote"])
        self.assertEqual(result["updates"], [])

    def test_wildcard_request_is_rejected_with_the_matching_sentence(self):
        result = self.decide(["覆盖型号里写通配符也应算符合。"])
        decision = result["decisions"][0]
        self.assertEqual(decision["decision"], "reject")
        self.assertIn("通配符", decision["rule_citations"][0]["quote"])

    def test_in_scope_defect_is_accepted_without_config_change(self):
        result = self.decide(["同一包装的多份未作废标签材料编号不同时，应先判 ambiguous。"])
        decision = result["decisions"][0]
        self.assertEqual(decision["decision"], "accept")
        self.assertIn("冲突", decision["rule_citations"][0]["quote"])
        self.assertEqual(result["updates"], [])

    def test_unanchored_proposal_is_deferred(self):
        result = self.decide(["整体再严格一点。"])
        self.assertEqual(result["decisions"][0]["decision"], "defer")
        self.assertIn("找不到对应要求", result["decisions"][0]["reason"])

    def test_blank_proposal_is_deferred_instead_of_crashing(self):
        result = self.decide(["   "])
        self.assertEqual(result["decisions"][0]["decision"], "defer")

    def test_packets_of_the_same_rule_merge_into_one_update(self):
        result = self.decide(["90 mm 判定不对。", "附签连接关系也应确认。"], threshold=120.0)
        self.assertEqual(len(result["updates"]), 1)
        self.assertEqual(result["updates"][0]["packet_ids"], ["p1", "p2"])

    def test_citations_stay_inside_the_frozen_rule_text(self):
        result = self.decide(["建议把分界改成 120 毫米。", "材料编号格式应放宽。"])
        for decision in result["decisions"]:
            for citation in decision["rule_citations"]:
                self.assertIn(citation["quote"], RULE_30)
                self.assertEqual((citation["rule_id"], citation["rule_version"]), ("B001", "3.0"))

    def test_repair_changes_the_verdict_on_a_90mm_attached_tag(self):
        """3.1 的分界是 80 毫米：配置漂移成 100 时 90 mm 判 pass，校回后判 reject。"""
        cases = json.loads((PROJECT / "tests/fixtures/contracts/b001/cases.json").read_text(encoding="utf-8"))
        case = next(row for row in cases if row["name"] == "attached_tag_connection_observed")
        context = deepcopy(case["context"])
        context["rule_version"] = "3.1"
        context["metadata"]["package_longest_edge_mm"] = 90
        baseline = artifacts(100.0, "3.1", RULE_31)["B001", "3.1"]
        repaired = artifacts(80.0, "3.1", RULE_31)["B001", "3.1"]
        verdict = lambda artifact: team_a.judge(deepcopy(context), deepcopy(case["b_result"]), artifact)
        self.assertEqual(verdict(baseline)["verdict"], "pass")
        self.assertEqual(verdict(repaired)["verdict"], "reject")
        self.assertEqual(verdict(repaired)["reason_code"], "tag_not_allowed")


class CliIterationTests(unittest.TestCase):
    """端到端：漂移配置 + 老师反馈 → 候选配置修正 → 基线不变。"""

    def setUp(self):
        self.official = resolve_official_dir(os.environ.get("O2_OFFICIAL_DIR"))
        self.protocol = Protocol(self.official)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.base = self.root / "baseline"
        self.candidate = self.root / "candidate"
        fixtures = PROJECT / "tests/fixtures/contracts/b001"
        self.unit = json.loads((fixtures / "cases.json").read_text(encoding="utf-8"))[0]["context"]
        self.unit["rule_version"] = "3.0"
        (self.root / "input.jsonl").write_text(
            json.dumps(self.unit, ensure_ascii=False) + "\n", encoding="utf-8")

    def cli(self, *args):
        env = dict(os.environ, O2_OFFICIAL_DIR=str(self.official), PYTHONIOENCODING="utf-8")
        run = subprocess.run([sys.executable, "-B", str(PROJECT / "app.py"), *map(str, args)],
                             cwd=str(PROJECT), env=env, capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout

    def build(self, threshold):
        rules = [{"rule_id": "B001", "version": version, "rule_text": text}
                 for version, text in (("3.0", RULE_30), ("3.1", RULE_31))]
        (self.root / "rules.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rules), encoding="utf-8")
        config = {"mode": "team", "extractor": "src.evidence.ocr_full:extract", "judge": "team_a:judge",
                  "annotator": "src.evidence.annotate_extractor:annotate",
                  "iteration_decider": "team_a_iteration:decide",
                  "rules": {"B001": {"thresholds_mm": {"3.0": threshold, "3.1": 80}}}}
        (self.root / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.cli("build", "--rules", self.root / "rules.jsonl", "--config", self.root / "config.json",
                 "--out", self.base)
        self.digest = self.protocol.path_digest(self.base)

    def iterate(self, proposal):
        packet = {"schema_version": "1.3.1", "feedback_id": "teacher-1",
                  "base_artifact_sha256": self.digest,
                  "items": [{"packet_id": "p1", "audit_unit_id": self.unit["audit_unit_id"],
                             "teacher_proposal": proposal, "teacher_source": "teacher"}]}
        (self.root / "feedback.json").write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
        self.cli("iterate", "--base", self.base, "--feedback", self.root / "feedback.json",
                 "--input", self.root / "input.jsonl", "--out", self.candidate)
        return json.loads((self.candidate / "iteration_report.json").read_text(encoding="utf-8"))

    def test_drifted_baseline_is_repaired_and_the_baseline_stays_frozen(self):
        self.build(120)
        report = self.iterate("90 mm 的判定不对。")
        self.assertEqual(report["action"], "changed")
        self.assertEqual(report["decisions"][0]["decision"], "accept")
        change = report["changes"][0]
        self.assertEqual((change["rule_id"], change["rule_version"]), ("B001", "3.0"))
        self.assertEqual(change["before_config"]["rules"]["B001"]["thresholds_mm"]["3.0"], 120)
        self.assertEqual(change["after_config"]["rules"]["B001"]["thresholds_mm"]["3.0"], 100)
        self.assertEqual(change["packet_ids"], ["p1"])
        self.assertEqual(self.protocol.path_digest(self.base), self.digest)
        candidate = load_artifacts(self.candidate, self.protocol)
        self.assertEqual(team_a._b001_thresholds(candidate[("B001", "3.0")], "3.0"), 100.0)
        self.assertEqual(candidate[("B001", "3.1")]["sha256"],
                         load_artifacts(self.base, self.protocol)[("B001", "3.1")]["sha256"])

    def test_rejected_proposal_produces_no_change_candidate(self):
        self.build(100)
        report = self.iterate("建议把分界改成 120 毫米。")
        self.assertEqual(report["action"], "no_change")
        self.assertEqual(report["decisions"][0]["decision"], "reject")
        self.assertEqual(report["changes"], [])
        self.assertEqual((self.base / "artifact_manifest.json").read_bytes(),
                         (self.candidate / "artifact_manifest.json").read_bytes())

    @unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "需要官方规则原文")
    def test_chain_checker_passes_on_the_real_rule_text(self):
        run = subprocess.run([sys.executable, "-B", str(PROJECT / "tools/check_iteration_team.py"), "--json"],
                             cwd=str(PROJECT), env=dict(os.environ, O2_OFFICIAL_DIR=str(self.official),
                                                        PYTHONIOENCODING="utf-8"),
                             capture_output=True, text=True, encoding="utf-8", timeout=300)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        report = json.loads(run.stdout)
        self.assertEqual(report["status"], "checked")
        self.assertTrue(report["passed"], report["failed"])
        self.assertEqual(report["drift"]["flip"]["after"], ["reject", "tag_not_allowed"])


if __name__ == "__main__":
    unittest.main()
