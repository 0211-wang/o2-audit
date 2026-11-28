"""P4 迭代演练的离线回归：纪律审计、共用件、无资料包时跳过。

这些用例不需要 OCR、不需要官方资料包，CI 上必须全绿：

* ``tools/check_hidden_discipline.py`` 对仓库通过，并能抓到植入的违规；
* ``tools/p4_iteration_common.py`` 的规则行、反馈包、判决映射形状正确；
* 两个演练在没有官方资料包时输出 ``skipped`` 且 exit 0。
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
TOOLS = PROJECT / "tools"
SCHEMA = PROJECT / "src" / "official_protocol" / "02_协议与评分" / "feedback.schema.json"

if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))


def load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_tool(name: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    process_env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if env:
        process_env.update(env)
    return subprocess.run(
        [sys.executable, "-B", str(TOOLS / f"{name}.py"), *args],
        cwd=str(PROJECT),
        env=process_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )


class HiddenDisciplineTests(unittest.TestCase):
    """B-ITER-04：策略路径不得读取隐藏集或逐条反馈。

    ``references`` 由执行器传给插件与 ``evaluate``，属于冻结评估批次的一部分；
    审计只针对迭代与判定路径「自己按名字去找隐藏集」的行为。
    """

    def test_repository_policy_paths_pass_audit(self):
        run = run_tool("check_hidden_discipline", "--json")
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
        report = json.loads(run.stdout)
        self.assertTrue(report["passed"], report["findings"])
        self.assertIn("src/iteration.py", report["files"])
        self.assertIn("team_a_iteration.py", report["files"])

    def test_planted_io_in_iteration_decider_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "team_a_iteration.py").write_text(
                'def decide(feedback, tasks, artifacts):\n'
                '    rows = json.loads(open("audit_gold.jsonl").read())\n'
                '    return {"decisions": [], "updates": []}\n',
                encoding="utf-8",
            )
            run = run_tool("check_hidden_discipline", "--root", str(root), "--json")
            self.assertEqual(run.returncode, 1)
            report = json.loads(run.stdout)
            reasons = {finding["reason"] for finding in report["findings"]}
            self.assertIn("决策器做文件读写", reasons)
            self.assertIn("出现隐藏集线索", reasons)

    def test_feedback_access_in_judge_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "team_a.py").write_text(
                'def judge(context, b_result, artifact):\n'
                '    hint = context.get("teacher_proposal")\n'
                '    return {"label": "pass", "hint": hint}\n',
                encoding="utf-8",
            )
            run = run_tool("check_hidden_discipline", "--root", str(root), "--json")
            self.assertEqual(run.returncode, 1)
            report = json.loads(run.stdout)
            self.assertTrue(any(finding["reason"] == "判定路径读取教师反馈" for finding in report["findings"]))


class CommonHelperTests(unittest.TestCase):
    """``p4_iteration_common`` 的纯函数与文件形状。"""

    @classmethod
    def setUpClass(cls):
        cls.common = load_tool("p4_iteration_common")
        cls._directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls._directory.name)
        package = cls.root / "01_规则包"
        package.mkdir(parents=True)
        for version in ("3.0", "3.1"):
            (package / f"基础规则B001_{version}.json").write_text(
                json.dumps({"rule_id": "B001", "version": version,
                            "rule_text": f"包装最长边不小于 100 毫米，版本 {version}。"},
                           ensure_ascii=False),
                encoding="utf-8",
            )
        (package / "进阶规则60条.jsonl").write_text(
            "".join(
                json.dumps({"rule_id": rule_id, "version": "3.0",
                            "rule_text": f"{rule_id} 的规则原文。"}, ensure_ascii=False) + "\n"
                for rule_id in ("R005", "R010", "R099")
            ),
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls):
        cls._directory.cleanup()

    def test_official_dir_requires_the_rule_package(self):
        self.assertIsNone(self.common.official_dir(self.root / "does-not-exist"))
        self.assertEqual(self.common.official_dir(self.root), self.root.resolve())

    def test_rule_rows_collects_both_versions_and_advanced_rules(self):
        rows = self.common.rule_rows(self.root, rule_ids=("R005", "R010"))
        keys = {(row["rule_id"], row["version"]) for row in rows}
        self.assertEqual(keys, {("B001", "3.0"), ("B001", "3.1"), ("R005", "3.0"), ("R010", "3.0")})
        for row in rows:
            self.assertEqual(set(row), {"rule_id", "version", "rule_text"})
            self.assertTrue(row["rule_text"])

    def test_rule_rows_reports_missing_rules(self):
        with self.assertRaises(self.common.DrillFailure) as failure:
            self.common.rule_rows(self.root, rule_ids=("R005", "R060"))
        self.assertIn("R060", str(failure.exception))

    def test_feedback_file_matches_the_official_schema(self):
        sha = "a" * 64
        path = self.common.write_feedback(
            self.root / "feedback.json", sha, "unit-test-feedback",
            [{"packet_id": "p1", "audit_unit_id": "u1",
              "teacher_proposal": "把阈值改成 120 毫米。", "teacher_source": "教师反馈 #1"}],
        )
        packet = json.loads(path.read_text(encoding="utf-8"))
        try:
            import jsonschema
        except ImportError:  # pragma: no cover - CI installs jsonschema
            jsonschema = None
        if jsonschema is not None:
            jsonschema.validate(packet, json.loads(SCHEMA.read_text(encoding="utf-8")))
        self.assertEqual(packet["schema_version"], "1.3.1")
        self.assertEqual(packet["base_artifact_sha256"], sha)
        self.assertEqual(set(packet["items"][0]),
                         {"packet_id", "audit_unit_id", "teacher_proposal", "teacher_source"})

    def test_verdict_of_maps_labels_and_reason_codes(self):
        predictions = self.root / "predictions.jsonl"
        self.common.write_rows(predictions, [
            {"audit_unit_id": "u1", "label": "pass", "reason_code": "requirements_met"},
            {"audit_unit_id": "u2", "label": "reject", "reason_code": "tag_not_allowed"},
        ])
        self.assertEqual(self.common.verdict_of(predictions),
                         {"u1": ("pass", "requirements_met"), "u2": ("reject", "tag_not_allowed")})

    def test_write_config_applies_the_drift(self):
        path = self.common.write_config(self.root / "config.json", drift={"3.0": 80})
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(config["rules"]["B001"]["thresholds_mm"]["3.0"], 80)
        self.assertEqual(config["rules"]["B001"]["thresholds_mm"]["3.1"], 80)


class DrillSkipTests(unittest.TestCase):
    """没有官方资料包时演练必须显式跳过，而不是报错。"""

    def setUp(self):
        self._directory = tempfile.TemporaryDirectory()
        self.empty = Path(self._directory.name)
        self.env = {"O2_OFFICIAL_DIR": str(self.empty / "missing")}

    def tearDown(self):
        self._directory.cleanup()

    def test_no_change_drill_skips(self):
        run = run_tool("drill_iteration_no_change", "--json", env=self.env)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        self.assertEqual(json.loads(run.stdout)["status"], "skipped")

    def test_threshold_drill_skips(self):
        run = run_tool("drill_iteration_threshold", "--json", env=self.env)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        self.assertEqual(json.loads(run.stdout)["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
