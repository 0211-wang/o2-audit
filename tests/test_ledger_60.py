"""Verify the committed 60-rule ledger CSV (R001-R060) stays accurate and drift-free."""

from __future__ import annotations

import csv
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest


from src.artifacts import OFFICIAL_LEDGER_COLUMNS


PROJECT = Path(__file__).resolve().parents[1]
LEDGER_CSV = PROJECT / "docs" / "rule_ledger_60.csv"
OFFICIAL_LEDGER_CSV = PROJECT / "docs" / "official_60_ledger.csv"
HAS_JSONSCHEMA = importlib.util.find_spec("jsonschema") is not None


class RuleLedger60Tests(unittest.TestCase):
    def test_ledger_csv_has_exact_60_unique_rules_and_passes_drift_check(self):
        self.assertTrue(LEDGER_CSV.is_file(), "docs/rule_ledger_60.csv must exist")
        with LEDGER_CSV.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))

        self.assertEqual(len(rows), 60)
        self.assertEqual([r["rule_id"] for r in rows], [f"R{i:03d}" for i in range(1, 61)])
        self.assertEqual(len({r["rule_id"] for r in rows}), 60)
        for row in rows:
            self.assertEqual(row["rule_version"], "3.0")
            self.assertEqual(row["status"], "implemented_tested")
            self.assertTrue(row["source_locator"].startswith("01_规则包/进阶规则60条.jsonl#"))
            self.assertEqual(len(row["rule_text_sha256"]), 64)
            self.assertEqual(len(row["policy_sha256"]), 64)
            self.assertTrue((PROJECT / row["sop_file"]).is_file(), row["sop_file"])
            self.assertTrue(row["handler"].startswith("team_a:"))
            self.assertTrue(row["shared_dependencies"], f"Missing shared deps for {row['rule_id']}")
            self.assertTrue(row["test_case_ids"], f"Missing executable test IDs for {row['rule_id']}")

        # Verify shared unit, date, and multi-hop transitive capabilities are accurately captured
        by_id = {r["rule_id"]: r for r in rows}
        self.assertIn("date_capability", by_id["R014"]["shared_dependencies"])
        self.assertIn("unit_capability", by_id["R041"]["shared_dependencies"])
        self.assertIn("graphics_primitives", by_id["R025"]["shared_dependencies"])
        # R023 uses bbox_geometry -> field_evidence_reader -> model_normalization (2-hop transitive)
        self.assertIn("model_normalization", by_id["R023"]["shared_dependencies"])
        self.assertEqual(by_id["R025"]["shared_dependencies"], "graphics_primitives")
        self.assertTrue(all(r["manual_edit_count"] == "0" for r in rows))

        # Verify exact 11-column official template CSV (02_协议与评分/60条建设台账模板.csv)
        self.assertTrue(OFFICIAL_LEDGER_CSV.is_file(), "docs/official_60_ledger.csv must exist")
        with OFFICIAL_LEDGER_CSV.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            self.assertEqual(tuple(reader.fieldnames or ()), OFFICIAL_LEDGER_COLUMNS)
            off_rows = list(reader)
        self.assertEqual(len(off_rows), 60)
        self.assertEqual([r["rule_id"] for r in off_rows], [f"R{i:03d}" for i in range(1, 61)])
        self.assertTrue(all(r["build_status"] == "completed" and r["manual_edit_count"] == "0" for r in off_rows))

        # Drift guard: committed CSV matches deterministic generator output byte-for-byte
        completed = subprocess.run(
            [sys.executable, "-B", str(PROJECT / "tools" / "build_ledger.py"), "--check"],
            cwd=PROJECT,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)


if __name__ == "__main__":
    unittest.main()
