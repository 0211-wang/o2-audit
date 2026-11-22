"""Pipeline-level regression: two package photos must not flip the verdict.

C reproduced a pass/reject flip by only reordering two photos of the same audit
unit. The unit tests in ``test_team_a.py`` prove the judge is a function of the
fact set; this test proves the same thing through C's real pipeline, with B's
real extractor and the published validator.
"""

import json
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from PIL import Image, PngImagePlugin  # noqa: E402

from src.artifacts import build, load_artifacts  # noqa: E402
from src.pipeline import AuditPipeline  # noqa: E402
from src.protocol import Protocol  # noqa: E402


def png_with_batch(value):
    """A valid PNG whose tEXt chunk carries the batch number the stub OCR reads."""
    info = PngImagePlugin.PngInfo()
    info.add_text("batch", value)
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, "PNG", pnginfo=info)
    return buffer.getvalue()


PHOTO_A = png_with_batch("20240229-007")   # conforming
PHOTO_B = png_with_batch("20240229-07")    # two-digit serial


CONFIG = {
    "mode": "team",
    "extractor": "tests.team_b_stub:extract",
    "judge": "team_a:judge",
}


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "Set O2_OFFICIAL_DIR for the real pipeline")
class PhotoOrderPipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        (self.workspace / "assets").mkdir()
        (self.workspace / "assets" / "a.png").write_bytes(PHOTO_A)
        (self.workspace / "assets" / "b.png").write_bytes(PHOTO_B)

        self.protocol = Protocol(Path(os.environ["O2_OFFICIAL_DIR"]).expanduser().resolve())
        rules = self.workspace / "rules.jsonl"
        rules.write_text(
            json.dumps({"rule_id": "R014", "version": "3.0", "rule_text": "批次号格式规则。"},
                       ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        config = self.workspace / "config.json"
        config.write_text(json.dumps(CONFIG), encoding="utf-8")

        self.artifacts_dir = self.workspace / "artifacts"
        build(rules, config, self.artifacts_dir, self.protocol)
        self.artifact = load_artifacts(self.artifacts_dir, self.protocol)[("R014", "3.0")]
        self.pipeline = AuditPipeline(self.protocol, PROJECT)

    def material(self, key):
        return {
            "material_id": "mat_" + key,
            "role": "package_photos",
            "relative_path": "assets/%s.png" % key,
            "media_type": "image/png",
            "page_index": 1,
        }

    def run_order(self, order):
        context = {
            "audit_unit_id": "unit_two_photos",
            "sample_id": "sample_two_photos",
            "rule_id": "R014",
            "rule_version": "3.0",
            "review_date": "2026-01-31",
            "metadata": {},
            "materials": [self.material(key) for key in order],
        }
        input_path = self.workspace / ("inputs_%s.jsonl" % "".join(order))
        input_path.write_text(json.dumps(context, ensure_ascii=False) + "\n", encoding="utf-8")
        prediction, _ = self.pipeline.run_unit(input_path, context, self.artifact)
        return prediction

    def test_two_photos_do_not_flip_the_verdict_when_reordered(self):
        first = self.run_order("ab")
        second = self.run_order("ba")

        self.assertEqual("completed", first["execution_status"])
        self.assertEqual("ambiguous", first["label"])
        self.assertEqual("batch_number_conflict", first["reason_code"])

        for field in ("execution_status", "label", "applicability", "reason_code", "reason", "evidence"):
            with self.subTest(field=field):
                self.assertEqual(first[field], second[field])

    def test_identical_photos_still_pass_in_either_order(self):
        (self.workspace / "assets" / "c.png").write_bytes(PHOTO_A)
        first = self.run_order("ac")
        second = self.run_order("ca")
        self.assertEqual("pass", first["label"])
        self.assertEqual(first["label"], second["label"])
        self.assertEqual(first["reason_code"], second["reason_code"])
        self.assertEqual(first["evidence"], second["evidence"])


if __name__ == "__main__":
    unittest.main()
