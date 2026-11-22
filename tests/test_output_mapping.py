"""Protect official evidence mapping and the full B001 boundary cases."""

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.pipeline import AuditPipeline, StageError, _official_evidence
from src.protocol import Protocol


PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests/fixtures/contracts"


class EvidenceMappingTests(unittest.TestCase):
    def test_distinct_internal_ids_share_one_official_evidence(self):
        case = json.loads((FIXTURES / "r014/cases.json").read_text(encoding="utf-8"))[0]
        extracted = deepcopy(case["b_result"])
        duplicate = dict(extracted["evidence"][0], evidence_id="same_observation_again")
        extracted["evidence"].append(duplicate)
        judged = dict(case["a_result"], evidence_refs=[extracted["evidence"][0]["evidence_id"], duplicate["evidence_id"]])
        self.assertEqual(_official_evidence(case["context"], extracted, judged), case["expected"]["evidence"])
        self.assertEqual(len(extracted["evidence"]), 2)
        judged["evidence_refs"].append("not_emitted")
        with self.assertRaises(StageError) as failure:
            _official_evidence(case["context"], extracted, judged)
        self.assertEqual(failure.exception.code, "invalid_evidence_reference")

    def test_full_extractor_thresholds_pass_through_official_mapping(self):
        import team_a

        cases = json.loads((FIXTURES / "b001/cases.json").read_text(encoding="utf-8"))
        template = next(case for case in cases if case["name"] == "attached_tag_connection_observed")
        official = os.environ.get("O2_OFFICIAL_DIR")
        protocol = Protocol(Path(official)) if official else SimpleNamespace(
            prediction_errors=lambda *args: [], safe_relative=lambda path: path.startswith("assets/"),
        )
        image = (FIXTURES / "r014/assets/placeholder.png").read_bytes()

        def line(text, y):
            return [[[.1,y],[.5,y],[.5,y+.05],[.1,y+.05]], text, .99]

        package = [line("型号：EDU-753", .2), line("材料编号：QLAB-184207", .3), line("附签连接线固定", .4)]
        certificate = [line("材料编号：QLAB-184207", .1), line("覆盖型号：EDU-753", .2),
                       line("有效起始日：2025-01-01", .3), line("有效截止日：2027-12-31", .4)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for version, size, label in (("3.0",90,"pass"),("3.1",90,"reject"),
                                         ("3.0",79,"pass"),("3.1",79,"pass")):
                with self.subTest(version=version, size=size):
                    context = deepcopy(template["context"])
                    context["rule_version"] = version
                    context["metadata"]["package_longest_edge_mm"] = size
                    for material in context["materials"]:
                        path = root / material["relative_path"]
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(image)
                    artifact = {
                        "artifact_version": "synthetic", "sha256": "0"*64, "path": "engine/synthetic.json",
                        "rule": {"rule_id": "B001", "version": version, "rule_text": "Synthetic frozen B001 rule."},
                        "config": {"mode": "team", "extractor": "src.evidence.ocr_full:extract", "judge": "team_a:judge"},
                    }
                    pipeline = AuditPipeline(protocol, PROJECT)
                    ocr = Mock(side_effect=[(deepcopy(package),None), (deepcopy(certificate),None)])
                    with patch("src.evidence.ocr_extractor._get_ocr", return_value=ocr):
                        prediction, trace = pipeline.run_unit(root/"inputs.jsonl", context, artifact)
                    self.assertEqual(prediction["execution_status"], "completed", trace)
                    self.assertEqual(prediction["label"], label)
                    self.assertEqual(prediction["applicability"], "applicable")
                    self.assertGreater(len(trace["evidence_refs"]), len(prediction["evidence"]))
                    self.assertEqual(set(trace["evidence_refs"]), set(trace["evidence_sources"]))
                    encoded = [json.dumps(item, sort_keys=True) for item in prediction["evidence"]]
                    self.assertEqual(len(encoded), len(set(encoded)))
