# -*- coding: utf-8 -*-
"""Offline tests for the evidence-basis evaluation plugin."""

import unittest

from plugins.evidence_basis import evaluate


def task(unit_id="u1", rule_id="R014", materials=None, metadata=None):
    return {
        "audit_unit_id": unit_id,
        "sample_id": "s-" + unit_id,
        "rule_id": rule_id,
        "rule_version": "3.0",
        "review_date": "2029-03-01",
        "metadata": metadata if metadata is not None else {},
        "materials": materials if materials is not None else [
            {"material_id": "m1", "role": "package_photos",
             "relative_path": "assets/a.png", "media_type": "image/png", "page_index": 1},
        ],
    }


def evidence(entry_id="e1", material_id="m1", page_index=1, fact="批次号行", **extra):
    entry = {"material_id": material_id, "page_index": page_index, "fact": fact}
    entry.update(extra)
    return entry


def prediction(unit_id="u1", label="pass", evidence_rows=None, applicability="applicable"):
    row = {
        "audit_unit_id": unit_id,
        "execution_status": "completed",
        "label": label,
        "applicability": applicability,
        "reason_code": "batch_number_valid",
        "reason": "结构合法。",
        "evidence": evidence_rows if evidence_rows is not None else [evidence()],
        "artifact_version": "v1",
        "trace_id": "t-" + unit_id,
        "latency_ms": 10,
        "cost_units": None,
    }
    return row


class EvidenceBasisPluginTests(unittest.TestCase):
    def evaluate(self, outputs, inputs=None):
        inputs = [task()] if inputs is None else inputs
        return evaluate(inputs, outputs, [], {"schema_version": "1.3.1", "purpose": "evaluation"})

    def test_manifest_identity(self):
        report = self.evaluate([prediction()])
        self.assertEqual(report["plugin_id"], "evidence_basis")
        self.assertEqual(report["input_schema_version"], "1.3.1")
        self.assertEqual(report["errors"], [])

    def test_grounded_prediction_passes(self):
        report = self.evaluate([prediction()])
        self.assertEqual(report["metrics"]["checked"], 1)
        self.assertEqual(report["metrics"]["grounded"], 1)
        self.assertEqual(report["metrics"]["grounding_rate"], 1.0)
        self.assertEqual(report["diagnostics"], [])

    def test_missing_visual_evidence_is_flagged(self):
        report = self.evaluate([prediction(evidence_rows=[])])
        self.assertEqual(report["metrics"]["grounded"], 0)
        (item,) = report["diagnostics"]
        self.assertEqual(item["codes"], ["required_visual_evidence_missing"])

    def test_foreign_material_page_is_flagged(self):
        report = self.evaluate([prediction(evidence_rows=[evidence(material_id="ghost")])])
        (item,) = report["diagnostics"]
        self.assertIn("evidence_material_page_not_in_input", item["codes"])

    def test_blank_fact_and_bad_bbox_are_flagged(self):
        report = self.evaluate([prediction(evidence_rows=[evidence(fact="   "), evidence(bbox=[0.9, 0.1, 0.2, 0.4])])])
        (item,) = report["diagnostics"]
        self.assertIn("blank_evidence_fact", item["codes"])
        self.assertIn("invalid_bbox", item["codes"])

    def test_not_applicable_needs_no_visual_evidence(self):
        row = prediction(label="pass", evidence_rows=[], applicability="not_applicable")
        row["reason_code"] = "rule_not_applicable"
        report = self.evaluate([row])
        self.assertEqual(report["diagnostics"], [])
        self.assertEqual(report["metrics"]["grounded"], 1)

    def test_unknown_unit_and_empty_batch(self):
        report = self.evaluate([prediction(unit_id="ghost")])
        self.assertEqual(report["metrics"]["checked"], 0)
        self.assertIsNone(report["metrics"]["grounding_rate"])
        self.assertEqual(report["diagnostics"][0]["codes"], ["unknown_audit_unit"])
        empty = self.evaluate([])
        self.assertEqual(empty["metrics"], {
            "checked": 0, "grounded": 0, "grounding_rate": None, "content_supported": 0,
        })

    def test_mixed_batch_rate(self):
        inputs = [task(unit_id="u1"), task(unit_id="u2")]
        outputs = [prediction(unit_id="u1"), prediction(unit_id="u2", evidence_rows=[])]
        report = evaluate(inputs, outputs, [], {"schema_version": "1.3.1", "purpose": "evaluation"})
        self.assertEqual(report["metrics"]["grounding_rate"], 0.5)

    def test_unknown_units_never_drag_grounded_negative(self):
        # M3 fix: grounded is counted per checked row, never checked - len(all)
        inputs = [task(unit_id="u1")]
        outputs = [prediction(unit_id="u1"), prediction(unit_id="ghost"),
                   prediction(unit_id="ghost2"), prediction(unit_id="ghost3")]
        report = evaluate(inputs, outputs, [], {"schema_version": "1.3.1", "purpose": "evaluation"})
        self.assertEqual(report["metrics"]["checked"], 1)
        self.assertEqual(report["metrics"]["grounded"], 1)

    def test_pass_with_violation_facts_is_content_flagged(self):
        rows = [prediction(label="pass", evidence_rows=[evidence(fact="材料编号不符合 QLAB- 加 6 位数字形式")])]
        report = self.evaluate(rows)
        self.assertEqual(report["metrics"]["grounded"], 0)
        (item,) = [d for d in report["diagnostics"] if d.get("kind") == "content"]
        self.assertIn("evidence_fact_contradicts_conclusion", item["codes"])

    def test_reject_with_compliance_facts_is_content_flagged(self):
        rows = [prediction(label="reject", evidence_rows=[evidence(fact="型号与申报一致，材料编号符合形式")])]
        report = self.evaluate(rows)
        self.assertEqual(report["metrics"]["grounded"], 0)
        (item,) = [d for d in report["diagnostics"] if d.get("kind") == "content"]
        self.assertIn("evidence_fact_contradicts_conclusion", item["codes"])

    def test_existence_only_fact_is_content_flagged(self):
        rows = [prediction(evidence_rows=[evidence(fact="材料存在")])]
        report = self.evaluate(rows)
        self.assertEqual(report["metrics"]["grounded"], 0)
        (item,) = [d for d in report["diagnostics"] if d.get("kind") == "content"]
        self.assertIn("evidence_fact_only_existence", item["codes"])


if __name__ == "__main__":
    unittest.main()
