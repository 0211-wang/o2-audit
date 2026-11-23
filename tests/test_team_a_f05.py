# -*- coding: utf-8 -*-
"""F05 图形标志判定（R025–R030）的单元测试。

合成图用 Pillow 现场绘制（白底 + 深色描边 + 一个“标签框”），风格对齐官方
公开集的合成渲染图：整页外框、内层标签框、框内画标志。R026 另有真实公开图
用例，需要 ``O2_OFFICIAL_DIR``。
"""

import json
import math
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from PIL import Image, ImageDraw  # noqa: E402

import team_a  # noqa: E402

PKG = "mat-pkg"
WIDTH = 600
HEIGHT = 450


def _star_points(cx, cy, radius):
    points = []
    for index in range(10):
        angle = -math.pi / 2 + index * math.pi / 5
        length = radius if index % 2 == 0 else radius * 0.42
        points.append((cx + length * math.cos(angle), cy + length * math.sin(angle)))
    return points


class ImageFixture(object):
    """Draws one synthetic package photo into a temp directory."""

    root = None

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="f05-")

    @classmethod
    def tearDownClass(cls):
        if cls.root and os.path.isdir(cls.root):
            shutil.rmtree(cls.root, ignore_errors=True)


class F05TestBase(ImageFixture, unittest.TestCase):
    def image(self, name, painter):
        path = os.path.join(self.root, name + ".png")
        canvas = Image.new("RGB", (WIDTH, HEIGHT), (250, 249, 245))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([12, 12, WIDTH - 12, HEIGHT - 12], outline=(34, 34, 38), width=3)
        draw.rectangle([80, 120, WIDTH - 80, 380], outline=(34, 34, 38), width=3)
        painter(draw)
        canvas.save(path)
        return os.path.basename(path)

    # -- 常用画法 ---------------------------------------------------------
    def hollow_circle(self, draw, box=(200, 200, 300, 300), color=(34, 34, 38)):
        draw.ellipse(box, outline=color, width=6)

    def solid_circle(self, draw, box=(220, 220, 280, 280), color=None):
        draw.ellipse(box, fill=color or (34, 34, 38))

    def triangle(self, draw, top=(250, 170), height=130):
        left = (top[0] - height * 0.55, top[1] + height)
        right = (top[0] + height * 0.55, top[1] + height)
        draw.line([top, left, right, top], fill=(34, 34, 38), width=6)

    def dot(self, draw, center, radius=10, color=None):
        x, y = center
        draw.ellipse(
            [x - radius, y - radius, x + radius, y + radius], fill=color or (34, 34, 38)
        )

    def context(self, rule_id, relative, metadata=None, version="3.0", review_date="2029-03-01"):
        return {
            "audit_unit_id": "unit-f05",
            "rule_id": rule_id,
            "rule_version": version,
            "review_date": review_date,
            "materials": [
                {
                    "material_id": PKG,
                    "role": "package_photos",
                    "page_index": 1,
                    "relative_path": relative,
                }
            ],
            "metadata": metadata or {},
            "_material_root": self.root,
        }

    def artifact(self, rule_id, version="3.0"):
        return {"rule": {"rule_id": rule_id, "version": version}, "config": {}}

    def b_result(self, evidence=()):
        return {
            "schema_version": "team-0.1",
            "unit_id": "unit-f05",
            "execution_status": "completed",
            "facts": [],
            "objects": [],
            "relations": [],
            "evidence": list(evidence),
            "missing_materials": [],
            "warnings": [],
            "conflicts": [],
        }

    def line_evidence(self, text, bbox, material_id=PKG, evidence_id="ev-1", page=1):
        return {
            "evidence_id": evidence_id,
            "material_id": material_id,
            "source": "ocr",
            "page": page,
            "bbox": list(bbox),
            "location": "text",
            "evidence_text": text,
            "confidence": 0.9,
        }

    def judge(self, rule_id, relative, metadata=None, version="3.0", evidence=(), context=None):
        context = context or self.context(rule_id, relative, metadata, version)
        return team_a.judge(context, self.b_result(evidence), self.artifact(rule_id, version))

    def assertVerdict(self, result, verdict, reason_code):
        self.assertEqual(result.get("execution_status"), "completed", result)
        self.assertEqual((result.get("verdict"), result.get("reason_code")), (verdict, reason_code))


class R025HollowCircleTests(F05TestBase):
    def test_hollow_circle_passes(self):
        relative = self.image("r025-pass", lambda draw: self.hollow_circle(draw))
        result = self.judge("R025", relative)
        self.assertVerdict(result, "pass", "hollow_circle_complete")
        self.assertTrue(result["evidence_items"][0]["bbox"])

    def test_solid_circle_is_rejected(self):
        relative = self.image("r025-solid", lambda draw: self.solid_circle(draw))
        result = self.judge("R025", relative)
        self.assertVerdict(result, "reject", "solid_circle")

    def test_circle_with_inner_symbol_is_rejected(self):
        def painter(draw):
            self.hollow_circle(draw)
            draw.rectangle([240, 240, 262, 260], fill=(34, 34, 38))

        relative = self.image("r025-inner", painter)
        result = self.judge("R025", relative)
        self.assertVerdict(result, "reject", "hollow_circle_contains_text")

    def test_missing_circle_is_not_applicable(self):
        relative = self.image("r025-none", lambda draw: self.triangle(draw))
        result = self.judge("R025", relative)
        self.assertVerdict(result, "pass", team_a.REASON_RULE_NOT_APPLICABLE)
        self.assertEqual(result["applicability"], "not_applicable")

    def test_without_images_is_ambiguous(self):
        context = self.context("R025", "missing.png")
        result = team_a.judge(context, self.b_result(), self.artifact("R025"))
        self.assertVerdict(result, "ambiguous", "graphics_evidence_unavailable")


class R026TriangleDotTests(F05TestBase):
    def test_complete_mark_passes(self):
        def painter(draw):
            self.triangle(draw)
            self.dot(draw, (250, 265))

        relative = self.image("r026-pass", painter)
        result = self.judge("R026", relative)
        self.assertVerdict(result, "pass", "triangle_dot_complete")

    def test_two_dots_inside_are_rejected(self):
        def painter(draw):
            self.triangle(draw)
            self.dot(draw, (234, 265))
            self.dot(draw, (268, 265))

        relative = self.image("r026-two", painter)
        result = self.judge("R026", relative)
        self.assertVerdict(result, "reject", "multiple_dots")

    def test_missing_dot_is_rejected(self):
        relative = self.image("r026-nodot", lambda draw: self.triangle(draw))
        result = self.judge("R026", relative)
        self.assertVerdict(result, "reject", "dot_missing")

    def test_dot_outside_triangle_is_rejected(self):
        def painter(draw):
            self.triangle(draw)
            self.dot(draw, (420, 265))

        relative = self.image("r026-outside", painter)
        result = self.judge("R026", relative)
        self.assertVerdict(result, "reject", "dot_outside_triangle")

    def test_dot_without_triangle_is_ambiguous(self):
        relative = self.image("r026-dotonly", lambda draw: self.dot(draw, (250, 265)))
        result = self.judge("R026", relative)
        self.assertVerdict(result, "ambiguous", "triangle_uncertain")


class R027IconOrderTests(F05TestBase):
    def test_circle_left_of_square_passes(self):
        def painter(draw):
            self.hollow_circle(draw, box=(160, 230, 220, 290))
            draw.rectangle([320, 230, 380, 290], outline=(34, 34, 38), width=5)

        relative = self.image("r027-left", painter)
        result = self.judge("R027", relative)
        self.assertVerdict(result, "pass", "circle_left_of_square")

    def test_circle_right_of_square_is_rejected(self):
        def painter(draw):
            draw.rectangle([160, 230, 220, 290], outline=(34, 34, 38), width=5)
            self.hollow_circle(draw, box=(320, 230, 380, 290))

        relative = self.image("r027-right", painter)
        result = self.judge("R027", relative)
        self.assertVerdict(result, "reject", "circle_not_left_of_square")

    def test_missing_square_is_rejected(self):
        relative = self.image(
            "r027-only-circle",
            lambda draw: self.hollow_circle(draw, box=(200, 230, 260, 290)),
        )
        result = self.judge("R027", relative)
        self.assertVerdict(result, "reject", "paired_marks_missing")

    def test_no_icons_is_not_applicable(self):
        relative = self.image("r027-none", lambda draw: self.triangle(draw))
        result = self.judge("R027", relative)
        self.assertVerdict(result, "pass", team_a.REASON_RULE_NOT_APPLICABLE)


class R028ColorTests(F05TestBase):
    def blue(self, draw):
        self.dot(draw, (250, 250), radius=16, color=(24, 78, 210))

    def yellow(self, draw):
        self.dot(draw, (250, 250), radius=16, color=(248, 202, 26))

    def test_blue_dot_matches_blue_version(self):
        relative = self.image("r028-blue", self.blue)
        result = self.judge("R028", relative, {"scenario": {"declared_color_version": "蓝版"}})
        self.assertVerdict(result, "pass", "color_dot_matches")

    def test_yellow_dot_matches_yellow_version(self):
        relative = self.image("r028-yellow", self.yellow)
        result = self.judge("R028", relative, {"scenario": {"declared_color_version": "黄版"}})
        self.assertVerdict(result, "pass", "color_dot_matches")

    def test_wrong_color_is_rejected(self):
        relative = self.image("r028-mismatch", self.yellow)
        result = self.judge("R028", relative, {"scenario": {"declared_color_version": "蓝版"}})
        self.assertVerdict(result, "reject", "color_dot_mismatch")

    def test_missing_dot_is_rejected(self):
        relative = self.image("r028-none", lambda draw: self.triangle(draw))
        result = self.judge("R028", relative, {"scenario": {"declared_color_version": "蓝版"}})
        self.assertVerdict(result, "reject", "color_dot_missing")

    def test_grayscale_image_is_ambiguous(self):
        relative = self.image("r028-gray", self.blue)
        result = self.judge(
            "R028", relative, {"scenario": {"declared_color_version": "蓝版"}, "image_color_mode": "grayscale"}
        )
        self.assertVerdict(result, "ambiguous", "color_undetermined")

    def test_without_declared_version_is_not_applicable(self):
        relative = self.image("r028-plain", self.blue)
        result = self.judge("R028", relative, {})
        self.assertVerdict(result, "pass", team_a.REASON_RULE_NOT_APPLICABLE)


class R029StarCountTests(F05TestBase):
    def test_three_stars_pass(self):
        def painter(draw):
            for cx in (170, 250, 330):
                draw.polygon(_star_points(cx, 250, 28), fill=(34, 34, 38))

        relative = self.image("r029-three", painter)
        result = self.judge("R029", relative)
        self.assertVerdict(result, "pass", "three_stars")

    def test_two_stars_are_rejected(self):
        def painter(draw):
            for cx in (200, 300):
                draw.polygon(_star_points(cx, 250, 28), fill=(34, 34, 38))

        relative = self.image("r029-two", painter)
        result = self.judge("R029", relative)
        self.assertVerdict(result, "reject", "star_count_mismatch")

    def test_without_stars_is_not_applicable(self):
        relative = self.image("r029-none", lambda draw: self.triangle(draw))
        result = self.judge("R029", relative)
        self.assertVerdict(result, "pass", team_a.REASON_RULE_NOT_APPLICABLE)


class R030MarkHeightTests(F05TestBase):
    def test_mark_large_enough_passes(self):
        relative = self.image("r030-pass", lambda draw: self.triangle(draw))
        evidence = [self.line_evidence("型号：EDU-753", [0.20, 0.60, 0.50, 0.66])]
        result = self.judge("R030", relative, evidence=evidence)
        self.assertVerdict(result, "pass", "mark_height_ok")

    def test_mark_too_small_is_rejected(self):
        relative = self.image("r030-small", lambda draw: self.triangle(draw))
        evidence = [self.line_evidence("型号：EDU-753", [0.20, 0.62, 0.50, 0.85])]
        result = self.judge("R030", relative, evidence=evidence)
        self.assertVerdict(result, "reject", "mark_too_small")

    def test_non_standard_view_is_ambiguous(self):
        relative = self.image("r030-view", lambda draw: self.triangle(draw))
        result = self.judge("R030", relative, {"is_standard_front_view": False})
        self.assertVerdict(result, "ambiguous", "non_standard_view")

    def test_missing_text_height_is_ambiguous(self):
        relative = self.image("r030-notext", lambda draw: self.triangle(draw))
        result = self.judge("R030", relative)
        self.assertVerdict(result, "ambiguous", "text_height_unknown")

    def test_missing_marker_is_ambiguous(self):
        relative = self.image("r030-nomark", lambda draw: None)
        result = self.judge("R030", relative)
        self.assertVerdict(result, "ambiguous", "marker_measurement_unavailable")


class VersionIsolationTests(F05TestBase):
    def test_unsupported_version_fails_loudly(self):
        relative = self.image("v31", lambda draw: self.hollow_circle(draw))
        result = self.judge("R025", relative, version="3.1")
        self.assertEqual(result.get("execution_status"), "error")
        self.assertEqual(result.get("error_code"), "rule_version_unsupported")


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "需要 O2_OFFICIAL_DIR 才能跑真实公开图")
class R026PublicImageTests(F05TestBase):
    def setUp(self):
        super(R026PublicImageTests, self).setUp()
        self.official = os.environ["O2_OFFICIAL_DIR"]

    def load(self, relative):
        path = os.path.join(self.official, relative)
        rows = []
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        return rows

    def test_public_images_match_gold(self):
        inputs = os.path.join(self.official, "03_公开开发集", "inputs", "audit_inputs.jsonl")
        gold_path = os.path.join(self.official, "03_公开开发集", "references", "audit_gold.jsonl")
        root = os.path.dirname(inputs)
        gold = {row["audit_unit_id"]: row for row in self.load(gold_path)}
        units = [unit for unit in self.load(inputs) if unit["rule_id"] == "R026"]
        units.sort(key=lambda unit: gold[unit["audit_unit_id"]].get("case_group") or "")
        self.assertEqual(len(units), 4)
        labels = []
        for unit in units:
            context = {
                "audit_unit_id": unit["audit_unit_id"],
                "rule_id": "R026",
                "rule_version": unit["rule_version"],
                "review_date": unit.get("review_date"),
                "materials": unit.get("materials") or [],
                "metadata": unit.get("metadata") or {},
                "_material_root": root,
            }
            result = team_a.judge(context, self.b_result(), self.artifact("R026"))
            self.assertEqual(result.get("execution_status"), "completed", result)
            self.assertEqual(result.get("verdict"), gold[unit["audit_unit_id"]]["label"])
            labels.append(result.get("verdict"))
        self.assertEqual(labels, ["pass", "reject", "reject", "reject"])


if __name__ == "__main__":
    unittest.main()
