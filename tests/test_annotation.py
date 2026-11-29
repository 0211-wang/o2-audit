"""Exercise the annotation CLI with synthetic adapters and the official protocol."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


from src.protocol import resolve_official_dir

PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "contracts" / "r014"
BBOX = [0.1, 0.2, 0.7, 0.4]


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class AnnotationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.official_dir = resolve_official_dir(os.environ.get("O2_OFFICIAL_DIR"))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.input_path = self.workspace / "inputs" / "tasks.jsonl"
        self.targets = self.workspace / "targets.jsonl"
        self.predictions = self.workspace / "annotations.jsonl"
        self.trace = self.workspace / "annotations.jsonl.trace.jsonl"
        self.artifacts = self.workspace / "artifacts"
        shutil.copytree(FIXTURES / "assets", self.input_path.parent / "assets")

        cases = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
        self.context = next(case["context"] for case in cases if case["name"] == "invalid_non_leap_day")
        (self.material,) = self.context["materials"]
        other = dict(self.material, material_id="synthetic_second_material")
        self.context["materials"].append(other)
        write_jsonl(self.input_path, [self.context])

        (self.workspace / "annotation_adapters.py").write_text(
            textwrap.dedent(
                """
                def extract(context, read_material):
                    for material in context["materials"]:
                        assert read_material(material["material_id"]).startswith(bytes.fromhex("89504e47"))
                    material = context["materials"][0]
                    evidence = {
                        "evidence_id": "batch", "material_id": material["material_id"],
                        "page": material["page_index"], "evidence_text": "批次号：20230229-007",
                    }
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", facts=[], evidence=[evidence],
                        missing_materials=[], conflicts=[], warnings=[],
                    )

                def judge(context, b_result, artifact):
                    assert artifact["rule"]["version"] == context["rule_version"]
                    if context["metadata"].get("synthetic_judge_failure"):
                        raise RuntimeError("synthetic whole-unit audit failure")
                    return dict(
                        schema_version="team-0.2", unit_id=context["audit_unit_id"],
                        execution_status="completed", verdict="reject", applicability="applicable",
                        reason_code="batch_date_invalid", reason="日期不是公历日期。",
                        evidence_refs=["batch"], hit_rules=["R014"], rule_results=[],
                    )

                def annotate(context, target, read_material):
                    material_id = target["material_id"]
                    assert read_material(material_id).startswith(bytes.fromhex("89504e47"))
                    instruction = target["target"]
                    result = dict(value="包装资料", status="value", bbox=[0.1, 0.2, 0.7, 0.4])
                    if instruction == "read_occluded_line":
                        result.update(value=None, status="unreadable")
                    if instruction == "read_invalid_line":
                        result.update(value="批次号：ABC", status="invalid_value")
                    if instruction == "return_numeric_value":
                        result["value"] = 123
                    if instruction == "return_reversed_bbox":
                        result["bbox"] = [0.7, 0.2, 0.1, 0.4]
                    if instruction == "fail_extraction":
                        raise TimeoutError("synthetic OCR timeout")
                    if instruction == "read_other_material":
                        other = next(item for item in context["materials"] if item["material_id"] != material_id)
                        read_material(other["material_id"])
                    if instruction == "supply_label":
                        result["label"] = "pass"
                    return result
                """
            ),
            encoding="utf-8",
        )

    def run_cli(self, *args):
        environment = dict(os.environ, O2_OFFICIAL_DIR=str(self.official_dir), PYTHONIOENCODING="utf-8")
        pythonpath = [str(self.workspace), environment.get("PYTHONPATH")]
        environment["PYTHONPATH"] = os.pathsep.join(part for part in pythonpath if part)
        return subprocess.run(
            [sys.executable, "-B", str(PROJECT / "app.py"), *map(str, args)],
            cwd=self.workspace,
            env=environment,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )

    def build(self, *, include_annotator=True):
        config = {
            "mode": "team",
            "extractor": "annotation_adapters:extract",
            "judge": "annotation_adapters:judge",
        }
        if include_annotator:
            config["annotator"] = "annotation_adapters:annotate"
        config_path = self.workspace / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        rules_path = self.workspace / "rules.jsonl"
        write_jsonl(rules_path, [{"rule_id": "R014", "version": "3.0", "rule_text": "Synthetic annotation fixture."}])
        completed = self.run_cli("build", "--rules", rules_path, "--config", config_path, "--out", self.artifacts)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        manifest = self.artifacts / "artifact_manifest.json"
        (entry,) = json.loads(manifest.read_text(encoding="utf-8"))["entries"]
        return entry

    def target(self, annotation_id, instruction="read_title", **overrides):
        return {
            "annotation_id": annotation_id,
            "audit_unit_id": self.context["audit_unit_id"],
            "material_id": self.material["material_id"],
            "page_index": self.material["page_index"],
            "target": instruction,
            "value_type": "string_or_null",
            "normalization": "unicode_nfkc_strip",
            "bbox_format": "normalized_xyxy",
            **overrides,
        }

    def annotate(self):
        return self.run_cli(
            "annotate", "--input", self.input_path, "--targets", self.targets,
            "--artifacts", self.artifacts, "--out", self.predictions,
        )

    def test_targets_share_the_whole_unit_audit_and_keep_their_own_status(self):
        entry = self.build()
        targets = [
            self.target("title"), self.target("occluded", "read_occluded_line"),
            self.target("invalid", "read_invalid_line"),
        ]
        write_jsonl(self.targets, targets)
        completed = self.annotate()
        self.assertEqual(completed.returncode, 0, completed.stderr)

        expected = []
        for target, (status, value) in zip(
            targets, [("value", "包装资料"), ("unreadable", None), ("invalid_value", "批次号：ABC")], strict=True
        ):
            row = {key: target[key] for key in ("annotation_id", "audit_unit_id", "material_id", "page_index")}
            expected.append(dict(row, value=value, status=status, label="reject", bbox=BBOX))
        self.assertEqual(read_jsonl(self.predictions), expected)
        first_trace, *remaining_traces = read_jsonl(self.trace)
        audit_trace_id = first_trace["audit_trace"]["trace_id"]
        self.assertTrue(audit_trace_id)
        for trace in remaining_traces:
            self.assertNotIn("audit_trace", trace)
        for trace in (first_trace, *remaining_traces):
            self.assertEqual(trace["audit_trace_id"], audit_trace_id)
            self.assertEqual(trace["execution_status"], "completed")
            self.assertEqual(trace["artifact_version"], entry["artifact_version"])
            self.assertEqual(trace["artifact_sha256"], entry["sha256"])
            self.assertEqual(trace["artifact_path"], entry["path"])

        validator = self.official_dir / "02_协议与评分" / "校验工具" / "validate_annotations.py"
        checked = subprocess.run(
            [sys.executable, "-B", str(validator), "--inputs", str(self.input_path),
             "--targets", str(self.targets), "--predictions", str(self.predictions)],
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            capture_output=True, encoding="utf-8", timeout=30, check=False,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        report = json.loads(checked.stdout)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["missing"], [])

    def test_failed_requests_leave_healthy_target_and_trace_each_failure(self):
        self.build()
        failed_unit = dict(
            self.context, audit_unit_id="synthetic_failed_audit", sample_id="synthetic_failed_sample",
            metadata=dict(self.context["metadata"], synthetic_judge_failure=True),
        )
        write_jsonl(self.input_path, [self.context, failed_unit])
        targets = [
            self.target("wrong_page", page_index=self.material["page_index"] + 1),
            self.target("float_page", page_index=float(self.material["page_index"])),
            self.target("duplicate"),
            self.target("duplicate", "read_occluded_line"),
            self.target("timeout", "fail_extraction"),
            self.target("other_material", "read_other_material"),
            self.target("fake_label", "supply_label"),
            self.target("numeric_value", "return_numeric_value"),
            self.target("reversed_bbox", "return_reversed_bbox"),
            self.target("failed_audit", audit_unit_id=failed_unit["audit_unit_id"]),
            self.target("healthy"),
        ]
        write_jsonl(self.targets, targets)
        completed = self.annotate()
        self.assertNotEqual(completed.returncode, 0)
        (row,) = read_jsonl(self.predictions)
        self.assertEqual((row["annotation_id"], row["status"], row["label"]), ("healthy", "value", "reject"))
        traces = read_jsonl(self.trace)
        self.assertEqual([trace["target_record"] for trace in traces], list(range(1, len(targets) + 1)))
        self.assertEqual([trace["annotation_id"] for trace in traces], [target["annotation_id"] for target in targets])
        self.assertEqual(
            [trace.get("error_code") for trace in traces],
            [
                "annotation_source_mismatch", "annotation_target_invalid", "duplicate_annotation_id",
                "duplicate_annotation_id", "annotation_extractor_failed", "annotation_source_mismatch",
                "annotation_provider_invalid", "annotation_output_invalid", "annotation_output_invalid",
                "annotation_audit_failed", None,
            ],
        )
        self.assertEqual(traces[-2]["audit_trace"]["error_code"], "judge_failed")

    def test_missing_annotator_has_no_silent_fallback(self):
        self.build(include_annotator=False)
        write_jsonl(self.targets, [self.target("title")])
        completed = self.annotate()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(read_jsonl(self.predictions), [])
        (trace,) = read_jsonl(self.trace)
        self.assertEqual(trace["error_code"], "annotator_not_configured")

    def test_label_is_the_same_source_as_infer(self):
        """标注的 label 必须与 infer 对同一单位给出的 label 一致。

        两个命令走同一条 pipeline（同一产物、同一 extractor + judge），
        annotate 只为每个目标额外调用 annotator 取 value/status/bbox；
        一个单位只审一次，多个目标共享同一次审核。
        """
        self.build()
        write_jsonl(self.targets, [self.target("title"), self.target("occluded", "read_occluded_line")])
        predictions = self.workspace / "predictions.jsonl"
        inferred = self.run_cli(
            "infer", "--input", self.input_path, "--artifacts", self.artifacts, "--out", predictions,
        )
        self.assertEqual(inferred.returncode, 0, inferred.stderr)
        (prediction,) = read_jsonl(predictions)

        completed = self.annotate()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        rows = read_jsonl(self.predictions)
        self.assertEqual([row["annotation_id"] for row in rows], ["title", "occluded"])
        for row in rows:
            self.assertEqual(row["label"], prediction["label"])
            self.assertEqual(row["audit_unit_id"], prediction["audit_unit_id"])

        traces = read_jsonl(self.trace)
        self.assertEqual(len({trace["audit_trace_id"] for trace in traces}), 1)
        self.assertEqual(sum(1 for trace in traces if "audit_trace" in trace), 1)


if __name__ == "__main__":
    unittest.main()
