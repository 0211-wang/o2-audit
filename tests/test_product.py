"""End-to-end HTTP, CLI, SQLite and restart-persistence tests for P-TASK-01..16."""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from src.product.server import create_server


PROJECT = Path(__file__).resolve().parents[1]
HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None

# Valid 1x1 PNG bytes for offline material rendering tests.
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class _HTTPMixin:
    def start_server(self, workspace: Path, *, plugin_dir: Path | None = None):
        server = create_server(workspace, host="127.0.0.1", port=0, plugin_dir=plugin_dir, quiet=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        base_url = f"http://{host}:{port}"

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        return server, base_url, stop

    def http_json(self, base_url: str, path: str, *, method: str = "GET", body: dict | None = None, expect_status: int = 200):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = Request(
            base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urlopen(req, timeout=60) as resp:
                self.assertEqual(resp.status, expect_status)
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            self.assertEqual(exc.code, expect_status, exc.read().decode("utf-8", errors="replace"))
            return json.loads(exc.read().decode("utf-8"))

    def http_bytes(self, base_url: str, path: str, *, expect_status: int = 200) -> tuple[bytes, str]:
        req = Request(base_url + path, method="GET")
        try:
            with urlopen(req, timeout=60) as resp:
                self.assertEqual(resp.status, expect_status)
                return resp.read(), resp.headers.get("Content-Type", "")
        except HTTPError as exc:
            self.assertEqual(exc.code, expect_status)
            return exc.read(), exc.headers.get("Content-Type", "")


class ProductUIAndRulesTests(_HTTPMixin, unittest.TestCase):
    """Pure-stdlib HTTP, UI contract, rule import, evidence serving and restart tests."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workspace = self.root / "workspace"
        self.server, self.base_url, self._stop = self.start_server(self.workspace)
        self.addCleanup(self._stop)

    def test_ui_offline_and_ux_entrypoints(self):
        html_bytes, content_type = self.http_bytes(self.base_url, "/")
        self.assertIn("text/html", content_type)
        html = html_bytes.decode("utf-8")
        # 100% offline: no external CDN script/stylesheet links
        self.assertNotIn("https://", html)
        self.assertNotIn("http://", html)
        # P-UX-01: all 5 fixed discoverable entrypoints
        for task_id in ("P-TASK-01", "P-TASK-04", "P-TASK-07", "P-TASK-13", "P-TASK-14"):
            self.assertIn(task_id, html)
        for label in ("导入全部规则", "单条真实构建", "证据定位", "候选激活", "版本回滚"):
            self.assertIn(label, html)
        # P-UX-04: all 5 key views
        for view_label in ("规则管理", "构建状态", "审核证据", "版本比较", "插件配置"):
            self.assertIn(view_label, html)

    def test_ptask_01_02_03_import_60_rules_dedup_and_bad_lines(self):
        # P-TASK-01: Import 60 unique rules
        rules_60 = [
            {
                "rule_id": f"R{i:03d}",
                "version": "3.0",
                "title": f"进阶规则 {i:03d}",
                "rule_family_id": f"F{(i - 1) // 6 + 1:02d}",
                "rule_text": f"规则 R{i:03d} v3.0 原文内容。",
            }
            for i in range(1, 61)
        ]
        jsonl_60 = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rules_60)
        first = self.http_json(
            self.base_url,
            "/api/rules/import",
            method="POST",
            body={"rules_jsonl": jsonl_60, "source_name": "进阶规则60条.jsonl"},
        )
        self.assertEqual(first["valid_count"], 60)
        self.assertEqual(first["inserted_count"], 60)
        self.assertEqual(first["error_count"], 0)
        self.assertEqual(first["active_rule_count"], 60)
        self.assertEqual(first["unique_rule_ids_count"], 60)

        listed = self.http_json(self.base_url, "/api/rules")
        self.assertEqual(listed["active_rule_count"], 60)
        self.assertEqual(listed["unique_rule_ids_count"], 60)
        self.assertEqual(len({r["rule_id"] for r in listed["rules"]}), 60)

        # P-TASK-02: Duplicate import keeps unique count at 60 with no duplicate active items
        second = self.http_json(
            self.base_url,
            "/api/rules/import",
            method="POST",
            body={"rules_jsonl": jsonl_60, "source_name": "进阶规则60条_repeat.jsonl"},
        )
        self.assertEqual(second["inserted_count"], 0)
        self.assertEqual(second["unchanged_count"], 60)
        self.assertEqual(second["error_count"], 0)
        self.assertEqual(second["active_rule_count"], 60)
        self.assertEqual(second["unique_rule_ids_count"], 60)

        # P-TASK-03: Malformed import locates exact line numbers while preserving valid rules
        mixed_lines = [
            json.dumps({"rule_id": "B001", "version": "3.0", "rule_text": "基础规则 3.0：100 毫米边界"}, ensure_ascii=False),
            "{broken json line",
            json.dumps({"rule_id": "BAD1", "version": "3.0"}, ensure_ascii=False),
            json.dumps({"rule_id": "B001", "version": "3.0", "rule_text": "重复行"}, ensure_ascii=False),
            json.dumps({"rule_id": "B001", "version": "3.1", "rule_text": "基础规则 3.1：80 毫米边界"}, ensure_ascii=False),
        ]
        mixed = self.http_json(
            self.base_url,
            "/api/rules/import",
            method="POST",
            body={"rules_jsonl": "\n".join(mixed_lines) + "\n", "source_name": "mixed_bad.jsonl"},
        )
        self.assertTrue(mixed["has_errors"])
        self.assertEqual(mixed["valid_count"], 2)
        self.assertEqual(mixed["error_count"], 3)
        self.assertEqual([(e["line"], e["code"]) for e in mixed["errors"]], [
            (2, "invalid_json"),
            (3, "missing_rule_text"),
            (4, "duplicate_in_file"),
        ])
        self.assertEqual(mixed["error_feedback"]["scenario"], "bad_rule_import")
        self.assertEqual(mixed["active_rule_count"], 62)

        # P-TASK-08: Exact version rule text traceability
        b30 = self.http_json(self.base_url, "/api/rules/B001/3.0")
        b31 = self.http_json(self.base_url, "/api/rules/B001/3.1")
        self.assertIn("100 毫米", b30["rule_text"])
        self.assertIn("80 毫米", b31["rule_text"])
        self.assertNotEqual(b30["rule_text_sha256"], b31["rule_text_sha256"])

    def test_ptask_07_08_12_evidence_serving_and_export_on_imported_run(self):
        self.http_json(
            self.base_url,
            "/api/rules/import",
            method="POST",
            body={
                "rules_jsonl": json.dumps(
                    {"rule_id": "R014", "version": "3.0", "rule_text": "批次号须为合法公历日期加三位流水号。"},
                    ensure_ascii=False,
                ) + "\n"
            },
        )
        run_src = self.root / "imported_sample"
        (run_src / "assets").mkdir(parents=True)
        (run_src / "assets" / "pkg.png").write_bytes(_TINY_PNG)
        inputs_path = run_src / "audit_inputs.jsonl"
        preds_path = run_src / "predictions.jsonl"
        inputs_path.write_text(
            json.dumps({
                "audit_unit_id": "u_r014_1",
                "sample_id": "s1",
                "rule_id": "R014",
                "rule_version": "3.0",
                "review_date": "2026-06-15",
                "metadata": {},
                "materials": [{
                    "material_id": "m_pkg_1",
                    "role": "package_photos",
                    "relative_path": "assets/pkg.png",
                    "media_type": "image/png",
                    "page_index": 1,
                }],
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        preds_path.write_text(
            json.dumps({
                "audit_unit_id": "u_r014_1",
                "rule_id": "R014",
                "rule_version": "3.0",
                "label": "reject",
                "applicability": "applicable",
                "execution_status": "completed",
                "reason_code": "batch_number_missing",
                "reason": "包装标签未见批次号字段。",
                "evidence": [{
                    "material_id": "m_pkg_1",
                    "page_index": 1,
                    "fact": "批次号：20320229-753",
                    "bbox": [0.1, 0.2, 0.6, 0.35],
                }],
                "artifact_version": "sha256-" + "a" * 64,
                "trace_id": "tr_1",
                "latency_ms": 12.5,
                "cost_units": None,
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        imported = self.http_json(
            self.base_url,
            "/api/runs/import",
            method="POST",
            body={"input_path": str(inputs_path), "predictions_path": str(preds_path), "label": "sample"},
        )
        run_id = imported["run_id"]
        detail = self.http_json(self.base_url, f"/api/runs/{run_id}/units/u_r014_1")
        # P-UX-02 all 5 items on the same result + SOP label_conditions lookup
        self.assertEqual((detail["rule_id"], detail["rule_version"]), ("R014", "3.0"))
        self.assertIn("合法公历日期", detail["rule_source"]["rule_text"])
        self.assertEqual(detail["rule_source"].get("sop_file"), "sop/R014_3.0.json")
        self.assertEqual(detail["verdict"]["label"], "reject")
        self.assertIsNotNone(detail["verdict"]["sop_condition"])
        self.assertEqual(detail["verdict"]["sop_condition"]["reason_code"], "batch_number_missing")
        self.assertTrue(detail["verdict"]["sop_condition"]["condition"])
        self.assertTrue(detail["evidence"][0]["page_match"])
        self.assertEqual(detail["evidence"][0]["bbox"], [0.1, 0.2, 0.6, 0.35])
        self.assertEqual(detail["artifact"]["trace_id"], "tr_1")

        # R001-R060 60-rule construction ledger & CSV export
        ledger = self.http_json(self.base_url, "/api/ledger")
        self.assertEqual(ledger["summary"]["total_advanced"], 60)
        self.assertEqual(ledger["summary"]["sop_ready_count"], 60)
        self.assertEqual(ledger["summary"]["handler_ready_count"], 60)
        self.assertEqual(len(ledger["base_rules"]), 2)
        self.assertEqual(len(ledger["advanced_rules"]), 60)
        r014_row = next(r for r in ledger["advanced_rules"] if r["rule_id"] == "R014")
        self.assertTrue(r014_row["imported"])
        self.assertEqual(r014_row["infer_completed"], 1)
        ledger_csv_raw, _ = self.http_bytes(self.base_url, "/api/ledger/export?format=csv")
        ledger_csv_rows = list(csv.DictReader(io.StringIO(ledger_csv_raw.decode("utf-8"))))
        self.assertEqual(len(ledger_csv_rows), 62)
        off_csv_raw, _ = self.http_bytes(self.base_url, "/api/ledger/export?format=official_csv")
        off_reader = csv.DictReader(io.StringIO(off_csv_raw.decode("utf-8")))
        self.assertEqual(
            off_reader.fieldnames,
            [
                "rule_id", "rule_version", "build_status", "artifact_version", "artifact_sha256",
                "trace_path", "shared_capabilities", "build_seconds", "manual_edit_count",
                "accuracy", "machine_review_rate",
            ],
        )
        self.assertEqual(len(list(off_reader)), 60)

        # Impact analysis endpoint (A-INCR-02 / B-BUILD-04)
        impact = self.http_json(
            self.base_url,
            "/api/builds/impact",
            method="POST",
            body={
                "before_config": {
                    "mode": "team", "extractor": "src.evidence.ocr_full:extract", "judge": "team_a:judge",
                    "rules": {"B001": {"thresholds_mm": {"3.0": 100, "3.1": 80}}},
                },
                "after_config": {
                    "mode": "team", "extractor": "src.evidence.ocr_full:extract", "judge": "team_a:judge",
                    "rules": {"B001": {"thresholds_mm": {"3.0": 100, "3.1": 75}}},
                },
                "rule_keys": ["B001@3.0", "B001@3.1", "R014@3.0"],
            },
        )
        self.assertEqual([r["rule_key"] for r in impact["affected_rules"]], ["B001@3.1"])
        self.assertEqual(impact["reused_count"], 2)

        # P-TASK-07: material bytes served cleanly, unknown ID blocked
        img_bytes, mime = self.http_bytes(self.base_url, detail["evidence"][0]["image_url"])
        self.assertEqual(img_bytes, _TINY_PNG)
        self.assertEqual(mime, "image/png")
        self.http_bytes(self.base_url, f"/api/runs/{run_id}/materials/nonexistent", expect_status=404)

        # P-TASK-12: JSONL / CSV / JSON exports match backend rows
        jsonl_raw, _ = self.http_bytes(self.base_url, f"/api/runs/{run_id}/export?format=jsonl")
        self.assertEqual(len(jsonl_raw.decode("utf-8").splitlines()), 1)
        csv_raw, _ = self.http_bytes(self.base_url, f"/api/runs/{run_id}/export?format=csv")
        csv_rows = list(csv.DictReader(io.StringIO(csv_raw.decode("utf-8"))))
        self.assertEqual(len(csv_rows), 1)
        self.assertEqual(csv_rows[0]["audit_unit_id"], "u_r014_1")
        self.assertEqual(csv_rows[0]["rule_version"], "3.0")

    def test_plugin_toggle_persists_across_restart_without_mutating_repo(self):
        repo_manifest_before = (PROJECT / "plugins" / "quality.json").read_bytes()
        res = self.http_json(self.base_url, "/api/plugins/quality", method="PATCH", body={"enabled": False})
        self.assertFalse(res["enabled"])
        self.assertEqual((PROJECT / "plugins" / "quality.json").read_bytes(), repo_manifest_before)

        # Restart brand-new server on the same workspace
        self._stop()
        _, url2, stop2 = self.start_server(self.workspace)
        self.addCleanup(stop2)
        plugins = self.http_json(url2, "/api/plugins")["plugins"]
        quality = next(p for p in plugins if p["plugin_id"] == "quality")
        self.assertFalse(quality["enabled"])


@unittest.skipUnless(HAS_JSONSCHEMA, "Full CLI workflow tests require jsonschema (installed in requirements.lock)")
class ProductEndToEndWorkflowTests(_HTTPMixin, unittest.TestCase):
    """Full end-to-end tests exercising real app.py CLI subprocesses for P-TASK-04..16."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workspace = self.root / "workspace"
        self.plugins_src = self.root / "plugins_src"
        self.plugins_src.mkdir()
        # Copy quality plugin and add two test plugins (disabled probe + crashing probe)
        for name in ("quality.json", "conclusion_quality.py"):
            (self.plugins_src / name).write_bytes((PROJECT / "plugins" / name).read_bytes())

        self.disabled_marker = self.root / "disabled_probe_invoked.flag"
        (self.plugins_src / "disabled_probe.py").write_text(
            f"from pathlib import Path\n"
            f"def evaluate(inputs, outputs, references, context):\n"
            f"    Path({str(self.disabled_marker)!r}).write_text('called', encoding='utf-8')\n"
            f"    return dict(plugin_id='disabled_probe', plugin_version='1.0.0', input_schema_version='1.3.1',\n"
            f"                metrics=dict(ran=1), diagnostics=[], errors=[])\n",
            encoding="utf-8",
        )
        (self.plugins_src / "disabled_probe.json").write_text(
            json.dumps({
                "plugin_id": "disabled_probe",
                "plugin_version": "1.0.0",
                "input_schema_version": "1.3.1",
                "entrypoint": "disabled_probe:evaluate",
                "enabled": True,
            }),
            encoding="utf-8",
        )
        (self.plugins_src / "crash_probe.py").write_text(
            "def evaluate(inputs, outputs, references, context):\n"
            "    raise RuntimeError('synthetic plugin crash for isolation check')\n",
            encoding="utf-8",
        )
        (self.plugins_src / "crash_probe.json").write_text(
            json.dumps({
                "plugin_id": "crash_probe",
                "plugin_version": "1.0.0",
                "input_schema_version": "1.3.1",
                "entrypoint": "crash_probe:evaluate",
                "enabled": True,
            }),
            encoding="utf-8",
        )

        # Synthetic A/B adapters on PYTHONPATH so real infer runs cleanly without OCR deps
        (self.root / "product_test_adapters.py").write_text(
            "def extract(context, read_material):\n"
            "    m = context['materials'][0]\n"
            "    read_material(m['material_id'])\n"
            "    return dict(\n"
            "        schema_version='team-0.2', unit_id=context['audit_unit_id'], execution_status='completed',\n"
            "        objects=[], relations=[], facts=[], evidence=[dict(\n"
            "            evidence_id='ev1', material_id=m['material_id'], page=m['page_index'],\n"
            "            source='ocr', location='package_label',\n"
            "            evidence_text='材料编号：QLAB-753826', bbox=[0.12, 0.2, 0.68, 0.34], confidence=0.98,\n"
            "        )], missing_materials=[], conflicts=[], warnings=[],\n"
            "    )\n"
            "def judge(context, b_result, artifact):\n"
            "    profile = artifact['config'].get('policy_profile', 'baseline')\n"
            "    if context['rule_version'] == '3.1' and profile == 'candidate':\n"
            "        verdict, code, reason = 'reject', 'carrier_over_threshold_80mm', '90mm 超过 3.1 的 80mm 附签阈值。'\n"
            "    else:\n"
            "        verdict, code, reason = 'pass', 'all_satisfied', '满足当前版本规则要求。'\n"
            "    return dict(\n"
            "        schema_version='team-0.2', unit_id=context['audit_unit_id'], execution_status='completed',\n"
            "        verdict=verdict, applicability='applicable', reason_code=code, reason=reason,\n"
            "        evidence_refs=['ev1'], hit_rules=[], rule_results=[],\n"
            "    )\n",
            encoding="utf-8",
        )
        old_pypath = os.environ.get("PYTHONPATH")
        os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (str(self.root), old_pypath) if p)
        def restore_env():
            if old_pypath is None:
                os.environ.pop("PYTHONPATH", None)
            else:
                os.environ["PYTHONPATH"] = old_pypath
        self.addCleanup(restore_env)

        self.server, self.base_url, self._stop = self.start_server(self.workspace, plugin_dir=self.plugins_src)
        self.addCleanup(self._stop)

    def test_ptask_04_05_06_10_11_single_batch_failures_retry_and_resume(self):
        # Import 60 rules first (P-TASK-01)
        rules_60 = [
            {"rule_id": f"R{i:03d}", "version": "3.0", "title": f"规则 {i:03d}", "rule_text": f"规则 R{i:03d} 原文。"}
            for i in range(1, 61)
        ]
        self.http_json(
            self.base_url,
            "/api/rules/import",
            method="POST",
            body={"rules_jsonl": "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rules_60)},
        )
        cfg = {"mode": "team", "extractor": "product_test_adapters:extract", "judge": "product_test_adapters:judge"}

        # P-TASK-04: Single-rule real build
        single = self.http_json(
            self.base_url,
            "/api/builds/single",
            method="POST",
            body={"rule_id": "R014", "rule_version": "3.0", "config_json": cfg},
        )
        self.assertEqual(single["status"], "completed")
        self.assertGreater(single["process_pid"], 0)
        self.assertTrue(single["job_id"])
        self.assertTrue(single["attempt_id"])
        self.assertTrue((Path(single["export_dir"]) / "artifact_manifest.json").is_file())

        # P-TASK-05 + P-TASK-11: Batch build 60 rules with checkpoint limit=10
        part = self.http_json(
            self.base_url,
            "/api/builds/batch",
            method="POST",
            body={"source": "registry", "config_json": cfg, "limit": 10},
        )
        batch_id = part["batch_id"]
        self.assertEqual(part["total"], 60)
        # R014 was already cached by single build so reused=1, attempted=10 -> completed=11, pending=49
        self.assertEqual(part["counts"]["completed"], 11)
        self.assertEqual(part["counts"]["pending"], 49)
        self.assertFalse(part["complete"])

        # Simulate an interrupted worker leaving 1 pending job in 'running' state
        builds_db = self.workspace / "builds" / "builds.sqlite3"
        bconn = sqlite3.connect(builds_db)
        try:
            pending_job = bconn.execute(
                "SELECT j.job_id FROM jobs j JOIN batch_jobs bj USING(job_id) "
                "WHERE bj.batch_id=? AND j.status='pending' ORDER BY bj.line LIMIT 1",
                (batch_id,),
            ).fetchone()[0]
            with bconn:
                bconn.execute("UPDATE jobs SET status='running' WHERE job_id=?", (pending_job,))
                bconn.execute(
                    "INSERT INTO attempts(attempt_id, job_id, status, operation) VALUES ('att_interrupted', ?, 'running', 'build')",
                    (pending_job,),
                )
        finally:
            bconn.close()

        pre_resume = self.http_json(self.base_url, f"/api/builds/{batch_id}")
        self.assertTrue(pre_resume["recovery"]["needs_resume"])
        self.assertTrue(pre_resume["recovery"]["has_interrupted_attempts"])

        # Resume batch -> recovers interrupted attempt, reuses 11 completed, completes all 60
        resumed = self.http_json(self.base_url, f"/api/builds/{batch_id}/resume", method="POST", body={})
        self.assertTrue(resumed["complete"])
        self.assertEqual(resumed["total"], 60)
        self.assertEqual(resumed["counts"]["completed"], 60)
        self.assertEqual(resumed["recovery"]["interrupted_recovered"], 1)
        self.assertEqual(resumed["recovery"]["preserved_completed"], 11)
        self.assertEqual(resumed["recovery"]["reused"], 11)
        recovered_job = next(j for j in resumed["jobs"] if j["job_id"] == pending_job)
        self.assertEqual([a["status"] for a in recovered_job["attempts"]], ["interrupted", "completed"])

        # P-TASK-06 (bad records in raw batch)
        bad_jsonl = "\n".join([
            json.dumps({"rule_id": "R001", "version": "3.0", "rule_text": "good 1"}),
            "{damaged json",
            json.dumps({"rule_id": "R002", "version": "3.0"}),
            json.dumps({"rule_id": "R003", "version": "3.0", "rule_text": "good 2"}),
        ]) + "\n"
        bad_batch = self.http_json(
            self.base_url,
            "/api/builds/batch",
            method="POST",
            body={"rules_jsonl": bad_jsonl, "config_json": cfg},
        )
        self.assertEqual(len(bad_batch["import_errors"]), 2)
        self.assertEqual([e["line"] for e in bad_batch["import_errors"]], [2, 3])
        self.assertEqual(bad_batch["counts"]["completed"], 2)
        self.assertEqual(bad_batch["error_feedback"]["scenario"], "build_failure")

        # P-TASK-06 + P-TASK-10: Failure filter + idempotent retry preserving old attempt history
        bconn = sqlite3.connect(builds_db)
        try:
            failed_job_id = bconn.execute(
                "SELECT j.job_id FROM jobs j JOIN batch_jobs bj USING(job_id) "
                "WHERE bj.batch_id=? ORDER BY bj.line LIMIT 1",
                (batch_id,),
            ).fetchone()[0]
            # Remove cached object and record a failed attempt so retry genuinely rebuilds it
            obj_dir = self.workspace / "builds" / "objects" / failed_job_id
            for child in sorted(obj_dir.rglob("*"), reverse=True):
                if child.is_file():
                    child.unlink()
                else:
                    child.rmdir()
            obj_dir.rmdir()
            with bconn:
                bconn.execute("UPDATE jobs SET status='error' WHERE job_id=?", (failed_job_id,))
                bconn.execute(
                    "INSERT INTO attempts(attempt_id, job_id, status, code, detail, operation) "
                    "VALUES ('att_fail_1', ?, 'error', 'build_failed', 'synthetic fail', 'build')",
                    (failed_job_id,),
                )
        finally:
            bconn.close()

        err_only = self.http_json(self.base_url, f"/api/builds/{batch_id}?status=error")
        self.assertEqual(len(err_only["jobs"]), 1)
        self.assertEqual(err_only["jobs"][0]["job_id"], failed_job_id)
        self.assertEqual(err_only["jobs"][0]["error_code"], "build_failed")

        retry1 = self.http_json(self.base_url, f"/api/builds/{batch_id}/retry", method="POST", body={})
        self.assertTrue(retry1["complete"])
        self.assertEqual(retry1["run"], {"attempted": 1, "reused": 59})
        retried_job = next(j for j in retry1["jobs"] if j["job_id"] == failed_job_id)
        attempts_after_1 = len(retried_job["attempts"])
        self.assertEqual(retried_job["attempts"][-2]["attempt_id"], "att_fail_1")
        self.assertEqual(retried_job["attempts"][-1]["status"], "completed")

        # Second retry is strictly idempotent: 0 new attempts created
        retry2 = self.http_json(self.base_url, f"/api/builds/{batch_id}/retry", method="POST", body={})
        self.assertEqual(retry2["run"], {"attempted": 0, "reused": 60})
        retried_job_2 = next(j for j in retry2["jobs"] if j["job_id"] == failed_job_id)
        self.assertEqual(len(retried_job_2["attempts"]), attempts_after_1)

    def test_ptask_07_08_09_12_13_14_15_16_lifecycle_and_restart_persistence(self):
        # Import B001 3.0 & 3.1
        b001_rules = [
            {"rule_id": "B001", "version": "3.0", "title": "桌面灯 3.0", "rule_text": "小包装附签分界为 100 毫米。"},
            {"rule_id": "B001", "version": "3.1", "title": "桌面灯 3.1", "rule_text": "小包装附签分界为 80 毫米。"},
        ]
        imp = self.http_json(
            self.base_url,
            "/api/rules/import",
            method="POST",
            body={"rules_jsonl": "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in b001_rules)},
        )

        base_cfg = {
            "mode": "team",
            "extractor": "product_test_adapters:extract",
            "judge": "product_test_adapters:judge",
            "policy_profile": "baseline",
        }
        cand_cfg = {**base_cfg, "policy_profile": "candidate"}

        base_build = self.http_json(self.base_url, "/api/builds/batch", method="POST", body={"config_json": base_cfg})
        cand_build = self.http_json(self.base_url, "/api/builds/batch", method="POST", body={"config_json": cand_cfg})
        self.assertTrue(base_build["complete"])
        self.assertTrue(cand_build["complete"])

        # Register baseline and candidate versions
        v_base = self.http_json(
            self.base_url, "/api/versions/register", method="POST",
            body={"build_run_id": base_build["run_id"], "label": "baseline"},
        )
        v_cand = self.http_json(
            self.base_url, "/api/versions/register", method="POST",
            body={"build_run_id": cand_build["run_id"], "label": "candidate"},
        )
        self.assertNotEqual(v_base["sha256"], v_cand["sha256"])

        # Activate baseline
        self.http_json(self.base_url, "/api/versions/activate", method="POST", body={"sha256": v_base["sha256"]})

        # Prepare 2-unit inputs & references with real PNG materials
        data_dir = self.root / "eval_data"
        (data_dir / "assets").mkdir(parents=True)
        (data_dir / "assets" / "u1.png").write_bytes(_TINY_PNG)
        (data_dir / "assets" / "u2.png").write_bytes(_TINY_PNG)
        inputs_path = data_dir / "audit_inputs.jsonl"
        refs_path = data_dir / "audit_gold.jsonl"
        inputs_rows = [
            {
                "audit_unit_id": "u_b001_30",
                "sample_id": "s_30",
                "rule_id": "B001",
                "rule_version": "3.0",
                "review_date": "2029-07-12",
                "metadata": {"package_longest_edge_mm": 90},
                "materials": [{
                    "material_id": "m_30", "role": "package_photos",
                    "relative_path": "assets/u1.png", "media_type": "image/png", "page_index": 1,
                }],
            },
            {
                "audit_unit_id": "u_b001_31",
                "sample_id": "s_31",
                "rule_id": "B001",
                "rule_version": "3.1",
                "review_date": "2029-07-12",
                "metadata": {"package_longest_edge_mm": 90},
                "materials": [{
                    "material_id": "m_31", "role": "package_photos",
                    "relative_path": "assets/u2.png", "media_type": "image/png", "page_index": 1,
                }],
            },
        ]
        refs_rows = [
            {"audit_unit_id": "u_b001_30", "rule_id": "B001", "rule_version": "3.0", "label": "pass", "applicability": "applicable"},
            {"audit_unit_id": "u_b001_31", "rule_id": "B001", "rule_version": "3.1", "label": "reject", "applicability": "applicable"},
        ]
        inputs_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in inputs_rows), encoding="utf-8")
        refs_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in refs_rows), encoding="utf-8")

        # Run baseline infer bound to active baseline version
        base_run = self.http_json(
            self.base_url, "/api/runs/infer", method="POST",
            body={"input_path": str(inputs_path), "label": "baseline-run"},
        )
        self.assertEqual(base_run["active_root_sha256"], v_base["sha256"])

        # P-TASK-13: Activate candidate -> new infer binds candidate version & hash
        self.http_json(
            self.base_url, "/api/versions/activate", method="POST",
            body={"sha256": v_cand["sha256"], "expected_active": v_base["sha256"]},
        )
        cand_run = self.http_json(
            self.base_url, "/api/runs/infer", method="POST",
            body={"input_path": str(inputs_path), "label": "candidate-run"},
        )
        self.assertEqual(cand_run["active_root_sha256"], v_cand["sha256"])

        # P-TASK-07 + P-TASK-08: Frozen artifact rule text & evidence bbox localization
        u30 = self.http_json(self.base_url, f"/api/runs/{cand_run['run_id']}/units/u_b001_30")
        u31 = self.http_json(self.base_url, f"/api/runs/{cand_run['run_id']}/units/u_b001_31")
        self.assertEqual(u30["rule_source"]["source"], "frozen_artifact")
        self.assertIn("100 毫米", u30["rule_source"]["rule_text"])
        self.assertIn("80 毫米", u31["rule_source"]["rule_text"])
        self.assertEqual(u31["verdict"]["label"], "reject")
        self.assertEqual(u31["evidence"][0]["bbox"], [0.12, 0.2, 0.68, 0.34])
        self.assertTrue(u31["evidence"][0]["page_match"])
        img, _ = self.http_bytes(self.base_url, u31["evidence"][0]["image_url"])
        self.assertEqual(img, _TINY_PNG)

        # P-TASK-15 + P-TASK-09: Disable disabled_probe, run [quality, disabled_probe, crash_probe]
        pred_sha_before = hashlib.sha256(Path(cand_run["predictions_path"]).read_bytes()).hexdigest()
        self.http_json(self.base_url, "/api/plugins/disabled_probe", method="PATCH", body={"enabled": False})
        ev = self.http_json(
            self.base_url,
            "/api/evaluations",
            method="POST",
            body={
                "run_id": cand_run["run_id"],
                "baseline_run_id": base_run["run_id"],
                "references_path": str(refs_path),
                "plugins": ["quality", "disabled_probe", "crash_probe"],
            },
        )
        # Disabled plugin had 0 invocations
        self.assertFalse(self.disabled_marker.exists())
        # Healthy quality plugin produced exact comparison matching official quality comparator
        self.assertEqual(ev["comparison"], {"fixed": 1, "new_error": 0, "unchanged": 1})
        self.assertEqual(ev["quality_metrics"]["accuracy"], 1.0)
        self.assertEqual(ev["quality_metrics"]["quality"], 1.0)
        # Crashing plugin isolated cleanly with P-UX-03 error feedback & original output untouched
        self.assertTrue(ev["has_plugin_errors"])
        self.assertEqual(ev["error_feedbacks"][0]["plugin_id"], "crash_probe")
        self.assertEqual(ev["error_feedbacks"][0]["code"], "plugin_failed")
        self.assertEqual(hashlib.sha256(Path(cand_run["predictions_path"]).read_bytes()).hexdigest(), pred_sha_before)

        # P-TASK-12: Run export & evaluation export match backend metrics & IDs
        exp_json_bytes, _ = self.http_bytes(self.base_url, f"/api/runs/{cand_run['run_id']}/export?format=json")
        exp_json = json.loads(exp_json_bytes.decode("utf-8"))
        self.assertEqual(exp_json["prediction_count"], 2)
        self.assertEqual({r["audit_unit_id"] for r in exp_json["rows"]}, {"u_b001_30", "u_b001_31"})
        self.assertEqual(exp_json["latest_evaluation"]["comparison"], {"fixed": 1, "new_error": 0, "unchanged": 1})
        eval_csv_bytes, _ = self.http_bytes(self.base_url, f"/api/evaluations/{ev['eval_id']}/export?format=csv")
        eval_csv_rows = list(csv.DictReader(io.StringIO(eval_csv_bytes.decode("utf-8"))))
        self.assertEqual({(r["audit_unit_id"], r["change"]) for r in eval_csv_rows}, {
            ("u_b001_30", "unchanged"),
            ("u_b001_31", "fixed"),
        })

        # P-TASK-14: Rollback restores baseline version & hash, and new infer rebinds baseline
        rb = self.http_json(
            self.base_url, "/api/versions/rollback", method="POST",
            body={"sha256": v_base["sha256"], "expected_active": v_cand["sha256"]},
        )
        self.assertEqual(rb["active_sha256"], v_base["sha256"])
        rb_run = self.http_json(
            self.base_url, "/api/runs/infer", method="POST",
            body={"input_path": str(inputs_path), "label": "post-rollback-run"},
        )
        self.assertEqual(rb_run["active_root_sha256"], v_base["sha256"])
        u31_after_rb = self.http_json(self.base_url, f"/api/runs/{rb_run['run_id']}/units/u_b001_31")
        self.assertEqual(u31_after_rb["verdict"]["label"], "pass")

        # Snapshot IDs across all 4 object categories BEFORE restart
        before_overview = self.http_json(self.base_url, "/api/overview")
        self.assertIn(imp["import_id"], before_overview["persistence"]["rules_and_imports"]["import_ids"])

        # P-TASK-16: Stop server completely and start a fresh instance on the same workspace
        self._stop()
        _, base_url_2, stop_2 = self.start_server(self.workspace, plugin_dir=self.plugins_src)
        self.addCleanup(stop_2)

        after_overview = self.http_json(base_url_2, "/api/overview")
        self.assertEqual(after_overview["persistence"], before_overview["persistence"])
        self.assertEqual(after_overview["counts"], before_overview["counts"])
        self.assertEqual(after_overview["active_version_sha256"], v_base["sha256"])
        # Verify disabled plugin state also survived restart
        plugins_after = {p["plugin_id"]: p["enabled"] for p in self.http_json(base_url_2, "/api/plugins")["plugins"]}
        self.assertFalse(plugins_after["disabled_probe"])
        self.assertTrue(plugins_after["quality"])


if __name__ == "__main__":
    unittest.main()
