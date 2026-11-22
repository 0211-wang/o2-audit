"""Verify durable batch builds across retries, process death and config changes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from src.artifacts import load_artifacts
from src.protocol import Protocol


PROJECT = Path(__file__).resolve().parents[1]


class BatchBuildTests(unittest.TestCase):
    def setUp(self):
        official = os.environ.get("O2_OFFICIAL_DIR")
        if not official:
            self.skipTest("Set O2_OFFICIAL_DIR to test exported artifacts")
        self.protocol = Protocol(Path(official))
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
        self.rules.write_text("".join(json.dumps(rule)+"\n" for rule in self.rule_rows))
        self.settings = {
            "mode": "team", "extractor": "src.evidence.ocr_extractor:extract", "judge": "team_a:judge",
            "rule_overrides": {"R002@3.0": {"extractor": "src.evidence.ocr_full:extract"}},
        }
        self.config.write_text(json.dumps(self.settings))

    def command(self, *args, probe=None):
        executable = [sys.executable, "-B", str(probe or PROJECT/"app.py")]
        return [*executable, *map(str, args)]

    def run_cli(self, *args, ok=True, probe=None):
        result = subprocess.run(self.command(*args, probe=probe), cwd=self.root,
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
        self.rules.write_text("\n".join(lines)+"\n")
        summary, report, output = self.build("bad-records", ok=False)
        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["counts"], {"completed": 1})
        self.assertEqual([item["line"] for item in summary["import_errors"]], [1,3,4,5])
        self.assertEqual(set(load_artifacts(output, self.protocol)), {("R002","3.0")})
        self.assertEqual(report["jobs"][0]["line"], 2)

    def test_only_changed_rule_config_gets_a_new_job(self):
        _, before, old = self.build("before")
        self.settings["rule_overrides"]["R002@3.0"]["synthetic_parameter"] = "updated"
        self.config.write_text(json.dumps(self.settings))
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
        path.write_text(code)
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


if __name__ == "__main__":
    unittest.main()
