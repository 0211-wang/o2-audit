"""Verify durable batch builds across retries, process death and config changes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from src.artifacts import OFFICIAL_LEDGER_COLUMNS, load_artifacts
from src.dependencies import DEFAULT_CAPABILITIES
from src.protocol import Protocol


PROJECT = Path(__file__).resolve().parents[1]


class BatchBuildTests(unittest.TestCase):
    def setUp(self):
        self.protocol = Protocol(os.environ.get("O2_OFFICIAL_DIR"))
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = self.root / "store"
        self.rules = self.root / "rules.jsonl"
        self.config = self.root / "config.json"
        self.rule_rows = [
            {"rule_id": rid, "version": "3.0", "rule_text": f"Synthetic rule {rid}"}
            for rid in ("R001", "R002", "R014")
        ]
        self.rules.write_text("".join(json.dumps(rule)+"\n" for rule in self.rule_rows), encoding="utf-8")
        self.settings = {
            "mode": "team", "extractor": "src.evidence.ocr_extractor:extract", "judge": "team_a:judge",
            "rule_overrides": {"R002@3.0": {"extractor": "src.evidence.ocr_full:extract"}},
        }
        self.config.write_text(json.dumps(self.settings), encoding="utf-8")

    def command(self, *args, probe=None):
        executable = [sys.executable, "-B", str(probe or PROJECT/"app.py")]
        return [*executable, *map(str, args)]

    def run_cli(self, *args, ok=True, probe=None):
        result = subprocess.run(self.command(*args, probe=probe), cwd=self.root,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                capture_output=True, encoding="utf-8", timeout=30)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def build(self, name, *extra, ok=True, probe=None):
        output = self.root / name
        result = self.run_cli("batch-build", "--rules", self.rules, "--config", self.config,
                              "--store", self.store, "--out", output, *extra, ok=ok, probe=probe)
        return json.loads(result.stdout), json.loads((output/"batch_report.json").read_text()), output

    def test_checkpoint_resume_reuses_completed_jobs_and_freezes_rule_config(self):
        first, initial, _ = self.build("first", "--limit", "1")
        self.assertEqual(first["counts"], {"completed": 1, "pending": 2})
        self.assertFalse(first["complete"])
        self.assertEqual(len(initial["jobs"][0]["attempts"]), 1)
        second, resumed, output = self.build("resumed")
        self.assertTrue(second["complete"])
        self.assertEqual(second["run"], {"attempted": 2, "reused": 1})
        self.assertEqual([j["job_id"] for j in initial["jobs"]], [j["job_id"] for j in resumed["jobs"]])
        self.assertEqual(initial["jobs"][0]["attempts"], resumed["jobs"][0]["attempts"])
        artifacts = load_artifacts(output, self.protocol)
        self.assertEqual(artifacts[("R014","3.0")]["config"]["extractor"], "src.evidence.ocr_extractor:extract")
        self.assertEqual(artifacts[("R002","3.0")]["config"]["extractor"], "src.evidence.ocr_full:extract")
        self.assertNotIn("rule_overrides", artifacts[("R014","3.0")]["config"])
        single = self.root / "single-build"
        self.run_cli("build", "--rules", self.rules, "--config", self.config, "--out", single)
        expected = load_artifacts(single, self.protocol)
        self.assertEqual({key: value["sha256"] for key, value in expected.items()},
                         {key: value["sha256"] for key, value in artifacts.items()})
        repeated, final, _ = self.build("repeated")
        self.assertEqual(repeated["run"], {"attempted": 0, "reused": 3})
        self.assertTrue(all(len(job["attempts"])==1 for job in final["jobs"]))

    def test_bad_records_and_duplicates_have_line_numbers_and_preserve_good_rules(self):
        lines = [
            json.dumps(self.rule_rows[0]), json.dumps(self.rule_rows[1]), json.dumps(self.rule_rows[0]),
            json.dumps({"rule_id": "R003", "version": "3.0"}), "{damaged json",
        ]
        self.rules.write_text("\n".join(lines)+"\n", encoding="utf-8")
        summary, report, output = self.build("bad-records", ok=False)
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["counts"], {"completed": 1})
        self.assertEqual([item["line"] for item in summary["import_errors"]], [1,3,4,5])
        self.assertEqual(set(load_artifacts(output, self.protocol)), {("R002","3.0")})
        self.assertEqual(report["jobs"][0]["line"], 2)

    def test_only_changed_rule_config_gets_a_new_job(self):
        _, before, old = self.build("before")
        self.settings["rule_overrides"]["R002@3.0"]["synthetic_parameter"] = "updated"
        self.config.write_text(json.dumps(self.settings), encoding="utf-8")
        summary, after, new = self.build("after")
        self.assertEqual(summary["run"], {"attempted": 1, "reused": 2})
        old_artifacts = load_artifacts(old, self.protocol)
        new_artifacts = load_artifacts(new, self.protocol)
        self.assertEqual(old_artifacts[("R014","3.0")]["sha256"], new_artifacts[("R014","3.0")]["sha256"])
        self.assertNotEqual(old_artifacts[("R002","3.0")]["sha256"], new_artifacts[("R002","3.0")]["sha256"])
        self.assertNotEqual(before["batch_id"], after["batch_id"])

    def test_tampered_completed_cache_is_rebuilt_before_export(self):
        _, before, _ = self.build("initial")
        damaged = before["jobs"][0]
        policy = self.store / "objects" / damaged["job_id"] / "engine/000001.json"
        original = policy.read_bytes()
        policy.write_bytes(original + b" ")
        summary, after, output = self.build("repaired")
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["run"], {"attempted": 1, "reused": 2})
        self.assertEqual(policy.read_bytes(), original)
        repaired = next(job for job in after["jobs"] if job["job_id"] == damaged["job_id"])
        self.assertEqual(len(repaired["attempts"]), 2)
        self.assertEqual(len(load_artifacts(output, self.protocol)), 3)

    def probe(self, behavior):
        path = self.root / f"probe_{behavior}.py"
        code = (
            "import json,sys,time\nfrom pathlib import Path\n"
            f"sys.path.insert(0,{str(PROJECT)!r})\n"
            "import src.batch as batch\noriginal=batch._execute\n"
            "def execute(store,job,protocol):\n"
            "    if job['rule_id']=='R002':\n"
        )
        if behavior == "fail":
            code += "        raise RuntimeError('synthetic isolated build failure')\n"
        else:
            code += f"        Path({str(self.root/'running-marker')!r}).touch()\n        time.sleep(60)\n"
        code += "    return original(store,job,protocol)\nbatch._execute=execute\nimport app\nraise SystemExit(app.main())\n"
        path.write_text(code, encoding="utf-8")
        return path

    def test_failure_retry_keeps_attempt_history_and_other_jobs(self):
        summary, first, _ = self.build("failed", probe=self.probe("fail"), ok=False)
        self.assertEqual(summary["counts"], {"completed": 2, "error": 1})
        failed = next(job for job in first["jobs"] if job["status"] == "error")
        self.assertEqual(failed["attempts"][0]["code"], "build_failed")
        unchanged, _, _ = self.build("no-retry", ok=False)
        self.assertEqual(unchanged["run"]["attempted"], 0)
        status = self.run_cli("batch-status", "--store", self.store, "--batch-id", summary["batch_id"], "--status", "error")
        self.assertEqual(len(json.loads(status.stdout)["jobs"]), 1)
        retried, last, _ = self.build("retry", "--retry-failed")
        self.assertTrue(retried["complete"])
        self.assertEqual(retried["run"], {"attempted": 1, "reused": 2})
        recovered = next(job for job in last["jobs"] if job["job_id"] == failed["job_id"])
        self.assertEqual([a["status"] for a in recovered["attempts"]], ["error","completed"])

    def test_killed_worker_recovers_and_an_active_worker_cannot_be_replaced(self):
        probe = self.probe("pause")
        output = self.root / "interrupted"
        args = ("batch-build", "--rules", self.rules, "--config", self.config,
                "--store", self.store, "--out", output)
        process = subprocess.Popen(self.command(*args, probe=probe), cwd=self.root,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 10
            while not (self.root/"running-marker").exists() and process.poll() is None and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertTrue((self.root/"running-marker").exists(), "Worker never reached the second job")
            blocked = self.run_cli(*args, ok=False)
            self.assertIn("worker is already running", blocked.stderr)
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)
        self.assertFalse(output.exists())
        summary, recovered, _ = self.build("recovered")
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["run"], {"attempted": 2, "reused": 1})
        second = next(job for job in recovered["jobs"] if job["rule_id"]=="R002")
        self.assertEqual([a["status"] for a in second["attempts"]], ["interrupted","completed"])

    def test_artifact_companions_idempotency_and_rule_threshold_isolation(self):
        """B-BUILD-01 + B-BUILD-04: deterministic SOP/ledger companions and B001 version-scoped threshold rebuilds."""
        import csv

        rules = [
            {"rule_id": "B001", "version": "3.0", "rule_text": "基础规则 3.0：包装最长边小于 100 毫米可使用附签。"},
            {"rule_id": "B001", "version": "3.1", "rule_text": "基础规则 3.1：包装最长边小于 80 毫米可使用附签。"},
            {"rule_id": "R014", "version": "3.0", "rule_text": "进阶规则 R014：批次号格式与公历日期核验。"},
            {"rule_id": "R025", "version": "3.0", "rule_text": "进阶规则 R025：空心圆图形标志完整性核验。"},
        ]
        self.rules.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rules), encoding="utf-8")
        cfg = {
            "mode": "team",
            "extractor": "src.evidence.ocr_full:extract",
            "judge": "team_a:judge",
            "capabilities": dict(DEFAULT_CAPABILITIES),
            "rules": {"B001": {"thresholds_mm": {"3.0": 100, "3.1": 80}}},
        }
        self.config.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

        # 1. Deterministic single build & companion files (SOP + 11-col rule_ledger.csv + manifest)
        b1, b2 = self.root / "b1", self.root / "b2"
        self.run_cli("build", "--rules", self.rules, "--config", self.config, "--out", b1)
        self.run_cli("build", "--rules", self.rules, "--config", self.config, "--out", b2)
        self.assertEqual(self.protocol.path_digest(b1), self.protocol.path_digest(b2))
        self.assertTrue((b1 / "sop" / "B001_3.0.json").is_file())
        self.assertTrue((b1 / "sop" / "B001_3.1.json").is_file())
        with (b1 / "rule_ledger.csv").open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(tuple(reader.fieldnames or ()), OFFICIAL_LEDGER_COLUMNS)
            self.assertEqual(len(list(reader)), 4)

        # 2. B-BUILD-04: changing B001@3.1 threshold ONLY rebuilds B001@3.1; B001@3.0, R014, R025 reuse hashes
        first_sum, _, first_out = self.build("b001-base")
        self.assertEqual(first_sum["run"], {"attempted": 4, "reused": 0})
        cfg_updated = json.loads(json.dumps(cfg))
        cfg_updated["rules"]["B001"]["thresholds_mm"]["3.1"] = 75
        cfg_after_path = self.root / "config_after_b001.json"
        cfg_after_path.write_text(json.dumps(cfg_updated, ensure_ascii=False), encoding="utf-8")

        impact_res = self.run_cli(
            "impact", "--rules", self.rules, "--before-config", self.config, "--after-config", cfg_after_path,
        )
        impact = json.loads(impact_res.stdout)
        self.assertEqual([r["rule_key"] for r in impact["affected_rules"]], ["B001@3.1"])
        self.assertEqual(impact["reused_count"], 3)

        self.config.write_text(json.dumps(cfg_updated, ensure_ascii=False), encoding="utf-8")
        second_sum, _, second_out = self.build("b001-updated")
        self.assertEqual(second_sum["run"], {"attempted": 1, "reused": 3})
        old_art = load_artifacts(first_out, self.protocol)
        new_art = load_artifacts(second_out, self.protocol)
        self.assertNotEqual(old_art[("B001", "3.1")]["sha256"], new_art[("B001", "3.1")]["sha256"])
        for untouched in (("B001", "3.0"), ("R014", "3.0"), ("R025", "3.0")):
            self.assertEqual(old_art[untouched]["sha256"], new_art[untouched]["sha256"])

    def test_transitive_capability_impact_and_10_rule_selective_rebuild(self):
        """A-INCR-02: impact list equals real transitive dependency closure, and 10-rule clean rebuild succeeds."""
        sampled_ids = ("R001", "R010", "R014", "R021", "R023", "R025", "R026", "R029", "R037", "R048")
        self.rules.write_text(
            "".join(
                json.dumps({"rule_id": rid, "version": "3.0", "rule_text": f"规则 {rid} 抽样重建验证原文。"}, ensure_ascii=False) + "\n"
                for rid in sampled_ids
            ),
            encoding="utf-8",
        )
        before_cfg = {
            "mode": "team",
            "extractor": "src.evidence.ocr_full:extract",
            "judge": "team_a:judge",
            "capabilities": dict(DEFAULT_CAPABILITIES),
        }
        before_path = self.root / "before_cap.json"
        after_path = self.root / "after_cap.json"
        before_path.write_text(json.dumps(before_cfg), encoding="utf-8")
        self.config.write_text(json.dumps(before_cfg), encoding="utf-8")

        initial_sum, _, initial_out = self.build("ten-clean")
        self.assertTrue(initial_sum["complete"])
        self.assertEqual(initial_sum["run"], {"attempted": 10, "reused": 0})

        # Bump model_normalization -> must transitively rebuild R023 (via bbox_geometry -> field_evidence_reader -> model_normalization)
        # while keeping pure graphics rules (R025, R026, R029) untouched!
        after_cfg = json.loads(json.dumps(before_cfg))
        after_cfg["capabilities"]["model_normalization"] = "1.1.0"
        after_path.write_text(json.dumps(after_cfg), encoding="utf-8")

        impact_res = self.run_cli(
            "impact", "--rules", self.rules, "--before-config", before_path, "--after-config", after_path,
        )
        impact = json.loads(impact_res.stdout)
        affected_ids = {r["rule_id"] for r in impact["affected_rules"]}
        reused_ids = {r["rule_id"] for r in impact["reused_rules"]}
        self.assertIn("R023", affected_ids)  # 2-hop indirect dependent included
        self.assertEqual(reused_ids, {"R025", "R026", "R029"})  # pure graphics rules reused

        self.config.write_text(json.dumps(after_cfg), encoding="utf-8")
        selective_sum, _, selective_out = self.build("ten-selective")
        self.assertEqual(selective_sum["run"], {"attempted": len(affected_ids), "reused": len(reused_ids)})

        old_art = load_artifacts(initial_out, self.protocol)
        new_art = load_artifacts(selective_out, self.protocol)
        for rid in affected_ids:
            self.assertNotEqual(old_art[(rid, "3.0")]["sha256"], new_art[(rid, "3.0")]["sha256"])
        for rid in reused_ids:
            self.assertEqual(old_art[(rid, "3.0")]["sha256"], new_art[(rid, "3.0")]["sha256"])


if __name__ == "__main__":
    unittest.main()
