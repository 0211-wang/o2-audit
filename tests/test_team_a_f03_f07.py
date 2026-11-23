"""Unit checks for the F03 / F07 judges (R013–R018, R037–R042).

The public development set only ships gold labels for R014 and R041 in these
two families, so the remaining cases are written straight from the rule text:
each test names the sentence it enforces. Two input shapes are exercised on
purpose — B's typed facts and B's raw evidence text — because the judge has to
survive whichever the extractor manages to produce.
"""

import json
import os
import sys
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import team_a  # noqa: E402


def make_context(
    rule_id,
    *,
    version="3.0",
    review_date="2029-03-01",
    metadata=None,
    materials=None,
    unit="unit-f03",
):
    if materials is None:
        materials = [("mat-package_photos", "package_photos")]
    records = []
    for material_id, role in materials:
        records.append({
            "material_id": material_id,
            "role": role,
            "relative_path": "assets/%s.png" % material_id,
            "media_type": "image/png",
            "page_index": 1,
        })
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f03",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": review_date,
        "metadata": dict(metadata or {}),
        "materials": records,
    }


def make_artifact(rule_id, version="3.0"):
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "规则原文"},
        "config": {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"},
    }


def fact(name, value=None, status="observed", ref="ev-1", index=0):
    return {
        "fact_id": "f-%s-%d" % (name, index),
        "key": name,
        "status": status,
        "value": value,
        "evidence_refs": [ref] if ref else [],
    }


def line_evidence(text, *, material_id="mat-package_photos", role="package_photos",
                  evidence_id="ev-1", page=1):
    return {
        "evidence_id": evidence_id,
        "source": role,
        "material_id": material_id,
        "page": page,
        "bbox": [0.1, 0.1, 0.9, 0.2],
        "location": "指定视图",
        "evidence_text": text,
        "confidence": 0.9,
    }


def judge(context, facts=(), evidence=(), missing=(), artifact=None):
    b_result = {
        "schema_version": "team-0.2",
        "unit_id": context["audit_unit_id"],
        "execution_status": "completed",
        "facts": list(facts),
        "evidence": list(evidence),
        "missing_materials": list(missing),
        "conflicts": [],
        "warnings": [],
    }
    if artifact is None:
        artifact = make_artifact(context["rule_id"], context["rule_version"])
    return team_a.judge(context, b_result, artifact)


def verdict(result):
    return result.get("verdict"), result.get("reason_code")


class R013MaterialNumberTests(unittest.TestCase):
    """R013: 大写 QLAB- 前缀 + 恰好 6 位数字，前导零保留。"""

    def test_six_digits_pass(self):
        result = judge(make_context("R013"), [fact("material_number", "QLAB-753826")])
        self.assertEqual(("pass", "material_number_valid"), verdict(result))

    def test_leading_zero_is_kept_and_valid(self):
        result = judge(make_context("R013"), [fact("material_number", "QLAB-000123")])
        self.assertEqual("pass", result["verdict"])

    def test_five_digits_reject(self):
        result = judge(make_context("R013"), [fact("material_number", "QLAB-75382")])
        self.assertEqual(("reject", "material_number_invalid"), verdict(result))

    def test_seven_digits_reject(self):
        result = judge(make_context("R013"), [fact("material_number", "QLAB-7538266")])
        self.assertEqual("reject", result["verdict"])

    def test_lowercase_prefix_reject(self):
        result = judge(make_context("R013"), [fact("material_number", "qlab-753826")])
        self.assertEqual("reject", result["verdict"])

    def test_letter_lookalike_in_digits_reject(self):
        result = judge(make_context("R013"), [fact("material_number", "QLAB-75382O")])
        self.assertEqual("reject", result["verdict"])

    def test_field_read_from_evidence_text(self):
        context = make_context("R013")
        evidence = [line_evidence("材料编号：QLAB-184207")]
        self.assertEqual("pass", judge(context, evidence=evidence)["verdict"])

    def test_missing_field_reject(self):
        result = judge(make_context("R013"), [])
        self.assertEqual(("reject", "material_number_missing"), verdict(result))

    def test_unreadable_field_ambiguous(self):
        result = judge(make_context("R013"), [fact("material_number", status="unreadable")])
        self.assertEqual(("ambiguous", "material_number_unreadable"), verdict(result))


class R015QuantityTests(unittest.TestCase):
    """R015: 件数须为不带小数点的正整数并后接“件”。"""

    def test_integer_with_unit_pass(self):
        result = judge(make_context("R015"), [fact("quantity", "12件")])
        self.assertEqual(("pass", "quantity_valid"), verdict(result))

    def test_decimal_reject(self):
        result = judge(make_context("R015"), [fact("quantity", "1.5件")])
        self.assertEqual(("reject", "quantity_invalid"), verdict(result))

    def test_zero_reject(self):
        result = judge(make_context("R015"), [fact("quantity", "0件")])
        self.assertEqual("reject", result["verdict"])

    def test_word_unit_reject(self):
        result = judge(make_context("R015"), [fact("quantity", "一套")])
        self.assertEqual("reject", result["verdict"])

    def test_bare_number_without_unit_reject(self):
        result = judge(make_context("R015"), [fact("quantity", "12")])
        self.assertEqual("reject", result["verdict"])

    def test_missing_field_reject(self):
        self.assertEqual(("reject", "quantity_missing"), verdict(judge(make_context("R015"), [])))


class R016SupportAddressTests(unittest.TestCase):
    """R016: 支持地址须 https:// 开头且主机名非空。"""

    def test_https_with_host_pass(self):
        result = judge(make_context("R016"), [fact("support_address", "https://support.edu-lab.example/help")])
        self.assertEqual(("pass", "support_address_valid"), verdict(result))

    def test_http_reject(self):
        result = judge(make_context("R016"), [fact("support_address", "http://support.edu-lab.example")])
        self.assertEqual(("reject", "support_address_invalid"), verdict(result))

    def test_bare_host_reject(self):
        result = judge(make_context("R016"), [fact("support_address", "support.edu-lab.example")])
        self.assertEqual("reject", result["verdict"])

    def test_https_without_host_reject(self):
        result = judge(make_context("R016"), [fact("support_address", "https://")])
        self.assertEqual("reject", result["verdict"])

    def test_text_with_space_reject(self):
        result = judge(make_context("R016"), [fact("support_address", "https://example.com/a b")])
        self.assertEqual("reject", result["verdict"])

    def test_missing_field_reject(self):
        self.assertEqual(("reject", "support_address_missing"), verdict(judge(make_context("R016"), [])))


class R017DateRangeTests(unittest.TestCase):
    """R017: 启用日与截止日必须同时给出、合法，且启用日不晚于截止日。"""

    def test_ordered_range_pass(self):
        context = make_context("R017")
        facts = [fact("enable_date", "2029-01-01", ref="ev-1"), fact("deadline_date", "2029-07-12", ref="ev-1")]
        self.assertEqual(("pass", "date_range_valid"), verdict(judge(context, facts)))

    def test_reversed_range_reject(self):
        context = make_context("R017")
        facts = [fact("enable_date", "2029-08-01"), fact("deadline_date", "2029-07-12")]
        self.assertEqual(("reject", "date_range_order_invalid"), verdict(judge(context, facts)))

    def test_single_endpoint_reject(self):
        context = make_context("R017")
        self.assertEqual(("reject", "date_range_missing"), verdict(judge(context, [fact("enable_date", "2029-01-01")])))

    def test_invalid_calendar_date_reject(self):
        context = make_context("R017")
        facts = [fact("enable_date", "2029-01-01"), fact("deadline_date", "2029-02-30")]
        self.assertEqual(("reject", "date_range_invalid"), verdict(judge(context, facts)))

    def test_endpoints_equal_pass(self):
        context = make_context("R017")
        facts = [fact("enable_date", "2029-03-01"), fact("deadline_date", "2029-03-01")]
        self.assertEqual("pass", judge(context, facts)["verdict"])

    def test_read_from_evidence_text(self):
        context = make_context("R017")
        evidence = [line_evidence("启用日：2029-01-01"), line_evidence("截止日：2029-07-12", evidence_id="ev-2")]
        self.assertEqual("pass", judge(context, evidence=evidence)["verdict"])


class R018BilingualTests(unittest.TestCase):
    """R018: 双语版包装须同时有“产品名称”与“Product Name”两个非空字段。"""

    def bilingual_context(self, mode="双语"):
        metadata = {} if mode is None else {"language_mode": mode}
        return make_context("R018", metadata=metadata)

    def bilingual_evidence(self):
        return [
            line_evidence("产品名称：便携折叠灯"),
            line_evidence("Product Name: Portable Lamp", evidence_id="ev-2"),
        ]

    def test_both_fields_pass(self):
        result = judge(self.bilingual_context(), evidence=self.bilingual_evidence())
        self.assertEqual(("pass", "bilingual_valid"), verdict(result))

    def test_monolingual_package_not_applicable(self):
        result = judge(self.bilingual_context("中文"), evidence=self.bilingual_evidence())
        self.assertEqual("pass", result["verdict"])
        self.assertEqual("not_applicable", result["applicability"])
        self.assertEqual("rule_not_applicable", result["reason_code"])

    def test_missing_language_mode_ambiguous(self):
        result = judge(self.bilingual_context(None), evidence=self.bilingual_evidence())
        self.assertEqual("ambiguous", result["verdict"])
        self.assertEqual("unknown", result["applicability"])

    def test_missing_english_field_reject(self):
        context = self.bilingual_context()
        evidence = [line_evidence("产品名称：便携折叠灯")]
        self.assertEqual(("reject", "bilingual_field_missing"), verdict(judge(context, evidence=evidence)))

    def test_unreadable_english_field_ambiguous(self):
        context = self.bilingual_context()
        evidence = [
            line_evidence("产品名称：便携折叠灯"),
            line_evidence("Product Name: {MASK}", evidence_id="ev-2"),
        ]
        self.assertEqual(("ambiguous", "bilingual_unreadable"), verdict(judge(context, evidence=evidence)))


class R037CapacityTests(unittest.TestCase):
    """R037: 容量须与 declared_capacity_ml 一致，允许 1 L = 1000 mL。"""

    def capacity_context(self, declared=500):
        metadata = {} if declared is None else {"declared_capacity_ml": declared}
        return make_context("R037", metadata=metadata)

    def test_ml_matches(self):
        result = judge(self.capacity_context(500), [fact("capacity", "500 mL")])
        self.assertEqual(("pass", "capacity_valid"), verdict(result))

    def test_litre_converted(self):
        result = judge(self.capacity_context(1000), [fact("capacity", "1 L")])
        self.assertEqual("pass", result["verdict"])

    def test_half_litre_converted(self):
        result = judge(self.capacity_context(500), [fact("capacity", "0.5 L")])
        self.assertEqual("pass", result["verdict"])

    def test_mismatch_reject(self):
        result = judge(self.capacity_context(500), [fact("capacity", "600 mL")])
        self.assertEqual(("reject", "capacity_mismatch"), verdict(result))

    def test_wrong_unit_reject(self):
        result = judge(self.capacity_context(500), [fact("capacity", "500 g")])
        self.assertEqual(("reject", "capacity_unit_invalid"), verdict(result))

    def test_missing_declared_value_ambiguous(self):
        result = judge(self.capacity_context(None), [fact("capacity", "500 mL")])
        self.assertEqual(("ambiguous", "declared_capacity_unknown"), verdict(result))

    def test_missing_package_field_reject(self):
        self.assertEqual(("reject", "capacity_missing"), verdict(judge(self.capacity_context(500), [])))

    def test_read_from_evidence_text(self):
        evidence = [line_evidence("容量：500 mL")]
        self.assertEqual("pass", judge(self.capacity_context(500), evidence=evidence)["verdict"])


class R038WeightTests(unittest.TestCase):
    """R038: 净重与总重均为正数且净重不大于总重，只允许 g / kg。"""

    def test_net_below_gross_pass(self):
        facts = [fact("net_weight", "500 g"), fact("gross_weight", "0.6 kg")]
        self.assertEqual(("pass", "weights_valid"), verdict(judge(make_context("R038"), facts)))

    def test_net_above_gross_reject(self):
        facts = [fact("net_weight", "700 g"), fact("gross_weight", "600 g")]
        self.assertEqual(("reject", "net_exceeds_gross"), verdict(judge(make_context("R038"), facts)))

    def test_equal_weights_pass(self):
        facts = [fact("net_weight", "600 g"), fact("gross_weight", "0.6 kg")]
        self.assertEqual("pass", judge(make_context("R038"), facts)["verdict"])

    def test_missing_gross_reject(self):
        facts = [fact("net_weight", "500 g")]
        self.assertEqual(("reject", "weight_missing"), verdict(judge(make_context("R038"), facts)))

    def test_wrong_unit_reject(self):
        facts = [fact("net_weight", "500 g"), fact("gross_weight", "0.6 lb")]
        self.assertEqual(("reject", "weight_unit_invalid"), verdict(judge(make_context("R038"), facts)))


class R039HeightTests(unittest.TestCase):
    """R039: 可调高度区间须包含 declared_height_cm，端点允许相等。"""

    def height_context(self, declared=100):
        metadata = {} if declared is None else {"declared_height_cm": declared}
        return make_context("R039", metadata=metadata)

    def test_inside_range_pass(self):
        result = judge(self.height_context(100), [fact("height_range", "60-120 cm")])
        self.assertEqual(("pass", "height_range_valid"), verdict(result))

    def test_millimetre_range_converted(self):
        result = judge(self.height_context(100), [fact("height_range", "600-1200 mm")])
        self.assertEqual("pass", result["verdict"])

    def test_outside_range_reject(self):
        result = judge(self.height_context(130), [fact("height_range", "60-120 cm")])
        self.assertEqual(("reject", "height_not_contained"), verdict(result))

    def test_endpoint_inclusive_pass(self):
        result = judge(self.height_context(120), [fact("height_range", "60-120 cm")])
        self.assertEqual("pass", result["verdict"])

    def test_missing_declared_value_ambiguous(self):
        result = judge(self.height_context(None), [fact("height_range", "60-120 cm")])
        self.assertEqual(("ambiguous", "declared_height_unknown"), verdict(result))

    def test_bad_range_reject(self):
        result = judge(self.height_context(100), [fact("height_range", "可调")])
        self.assertEqual(("reject", "height_range_invalid"), verdict(result))


class R040FillerTests(unittest.TestCase):
    """R040: 三类填充物百分比均在 0–100 且合计恰好 100%。"""

    def test_three_parts_sum_to_hundred_pass(self):
        facts = [
            fact("filler_pp_percent", "30"),
            fact("filler_pet_percent", "30"),
            fact("filler_pe_percent", "40"),
        ]
        self.assertEqual(("pass", "filler_valid"), verdict(judge(make_context("R040"), facts)))

    def test_sum_not_hundred_reject(self):
        facts = [
            fact("filler_pp_percent", "30"),
            fact("filler_pet_percent", "30"),
            fact("filler_pe_percent", "30"),
        ]
        self.assertEqual(("reject", "filler_sum_invalid"), verdict(judge(make_context("R040"), facts)))

    def test_missing_class_reject(self):
        facts = [fact("filler_pp_percent", "30"), fact("filler_pet_percent", "70")]
        self.assertEqual(("reject", "filler_field_missing"), verdict(judge(make_context("R040"), facts)))

    def test_out_of_range_reject(self):
        facts = [
            fact("filler_pp_percent", "120"),
            fact("filler_pet_percent", "30"),
            fact("filler_pe_percent", "40"),
        ]
        self.assertEqual(("reject", "filler_out_of_range"), verdict(judge(make_context("R040"), facts)))


class R041DualWeightTests(unittest.TestCase):
    """R041: 正反两面标称重量差不超过较大值的 1%，且两值均为正。"""

    def test_gram_and_kilogram_agree_pass(self):
        facts = [fact("weight_front", "750 g"), fact("weight_back", "0.75 kg")]
        self.assertEqual(("pass", "dual_weight_valid"), verdict(judge(make_context("R041"), facts)))

    def test_exactly_one_percent_pass(self):
        # gold case DEV-46: 742.5 g vs 750 g is exactly 1% of the larger value.
        facts = [fact("weight_front", "742.5 g"), fact("weight_back", "750 g")]
        self.assertEqual("pass", judge(make_context("R041"), facts)["verdict"])

    def test_gap_over_one_percent_reject(self):
        # gold case DEV-45: 750 g vs 725 g.
        facts = [fact("weight_front", "750 g"), fact("weight_back", "725 g")]
        self.assertEqual(("reject", "weight_tolerance_exceeded"), verdict(judge(make_context("R041"), facts)))

    def test_faces_split_by_material_context(self):
        context = make_context(
            "R041",
            materials=[("mat-front", "package_photos"), ("mat-back", "package_photos")],
            metadata={"material_context": {"mat-front": {"face_id": "front"}, "mat-back": {"face_id": "back"}}},
        )
        evidence = [
            line_evidence("标称重量：750 g", material_id="mat-front", evidence_id="ev-front"),
            line_evidence("标称重量：0.75 kg", material_id="mat-back", evidence_id="ev-back"),
        ]
        self.assertEqual("pass", judge(context, evidence=evidence)["verdict"])

    def test_unreadable_face_ambiguous(self):
        # gold case DEV-47: the back face is unreadable.
        context = make_context(
            "R041",
            materials=[("mat-front", "package_photos"), ("mat-back", "package_photos")],
            metadata={"material_context": {"mat-front": {"face_id": "front"}, "mat-back": {"face_id": "back"}}},
        )
        evidence = [
            line_evidence("标称重量：750 g", material_id="mat-front", evidence_id="ev-front"),
            line_evidence("标称重量：{MASK}", material_id="mat-back", evidence_id="ev-back"),
        ]
        self.assertEqual(("ambiguous", "weight_unreadable"), verdict(judge(context, evidence=evidence)))

    def two_face_context(self):
        return make_context(
            "R041",
            materials=[("mat-front", "package_photos"), ("mat-back", "package_photos")],
            metadata={"material_context": {
                "mat-front": {"face_id": "front"},
                "mat-back": {"face_id": "back"},
            }},
        )

    def test_semicolon_joined_evidence_is_split_before_parsing(self):
        # B 会把同一页的多个字段用「；」拼进一条 evidence_text；不拆开就只认到第一个字段。
        evidence = [
            line_evidence("产品名称：桌面灯；标称重量：742.5 g", material_id="mat-front", evidence_id="ev-front"),
            line_evidence("型号：EDU-753；标称重量：750 g", material_id="mat-back", evidence_id="ev-back"),
        ]
        self.assertEqual(("pass", "dual_weight_valid"), verdict(judge(self.two_face_context(), evidence=evidence)))

    def test_joined_evidence_still_rejects_beyond_the_tolerance(self):
        evidence = [
            line_evidence("标称重量：750 g；颜色：白色", material_id="mat-front", evidence_id="ev-front"),
            line_evidence("标称重量：725 g", material_id="mat-back", evidence_id="ev-back"),
        ]
        self.assertEqual(
            ("reject", "weight_tolerance_exceeded"),
            verdict(judge(self.two_face_context(), evidence=evidence)),
        )

    def test_duplicate_readings_on_one_face_are_collapsed_and_both_refs_kept(self):
        evidence = [
            line_evidence("标称重量：742.5 g", material_id="mat-front", evidence_id="ev-front"),
            line_evidence("标称重量：750 g", material_id="mat-back", evidence_id="ev-back-a"),
            line_evidence("标称重量：750 g", material_id="mat-back", evidence_id="ev-back-b"),
        ]
        result = judge(self.two_face_context(), evidence=evidence)
        self.assertEqual(("pass", "dual_weight_valid"), verdict(result))
        self.assertIn("ev-back-a", result["evidence_refs"])
        self.assertIn("ev-back-b", result["evidence_refs"])

    def test_two_different_readings_on_one_face_are_ambiguous(self):
        evidence = [
            line_evidence("标称重量：750 g", material_id="mat-front", evidence_id="ev-front"),
            line_evidence("标称重量：750 g", material_id="mat-back", evidence_id="ev-back-a"),
            line_evidence("标称重量：800 g", material_id="mat-back", evidence_id="ev-back-b"),
        ]
        self.assertEqual(("ambiguous", "weight_conflict"), verdict(judge(self.two_face_context(), evidence=evidence)))

    def test_typed_side_facts_win_over_the_text_fallback(self):
        facts = [fact("weight_front", "750 g"), fact("weight_back", "750 g")]
        evidence = [line_evidence("标称重量：500 g", material_id="mat-front", evidence_id="ev-front")]
        self.assertEqual(("pass", "dual_weight_valid"), verdict(judge(self.two_face_context(), facts, evidence)))


class R042ProductionWindowTests(unittest.TestCase):
    """R042: 审核基准日期须在生产日之后 30 个自然日内（含首尾）。"""

    def test_inside_window_pass(self):
        facts = [fact("production_date", "2029-02-01")]
        context = make_context("R042", review_date="2029-03-01")
        self.assertEqual(("pass", "window_valid"), verdict(judge(context, facts)))

    def test_last_day_inclusive_pass(self):
        # 2029-03-03 is production day + 30.
        facts = [fact("production_date", "2029-02-01")]
        context = make_context("R042", review_date="2029-03-03")
        self.assertEqual("pass", judge(context, facts)["verdict"])

    def test_expired_reject(self):
        facts = [fact("production_date", "2029-02-01")]
        context = make_context("R042", review_date="2029-03-04")
        self.assertEqual(("reject", "window_expired"), verdict(judge(context, facts)))

    def test_review_before_production_reject(self):
        facts = [fact("production_date", "2029-03-02")]
        context = make_context("R042", review_date="2029-03-01")
        self.assertEqual(("reject", "window_not_started"), verdict(judge(context, facts)))

    def test_invalid_production_date_reject(self):
        facts = [fact("production_date", "2029-02-30")]
        self.assertEqual(("reject", "production_date_invalid"), verdict(judge(make_context("R042"), facts)))

    def test_missing_production_date_ambiguous(self):
        self.assertEqual(("ambiguous", "production_date_missing"), verdict(judge(make_context("R042"), [])))


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "Set O2_OFFICIAL_DIR for the public development set")
class R041PublicCaseTests(unittest.TestCase):
    """公开开发集的四个 R041 单元：按 case_group 顺序应为 pass / reject / pass / ambiguous。"""

    @classmethod
    def setUpClass(cls):
        base = Path(os.environ["O2_OFFICIAL_DIR"]) / "03_公开开发集"
        cls.inputs = {}
        with (base / "inputs" / "audit_inputs.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    item = json.loads(line)
                    cls.inputs[item["audit_unit_id"]] = item
        cls.gold = []
        with (base / "references" / "audit_gold.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                item = json.loads(line)
                if item.get("rule_id") == "R041":
                    cls.gold.append(item)
        cls.gold.sort(key=lambda item: item["case_group"])

    def _evidence(self, gold):
        evidence = []
        for index, item in enumerate(gold["evidence"], start=1):
            texts = [
                visible["text"] if visible.get("readable") else "{MASK}"
                for visible in item.get("visible_facts") or []
            ]
            evidence.append({
                "evidence_id": "ev-%s-%d" % (gold["audit_unit_id"][:8], index),
                "source": "package_photos",
                "material_id": item["material_id"],
                "page": item.get("page_index") or 1,
                "bbox": [0.1, 0.1, 0.9, 0.2],
                "location": "指定视图",
                # B 会把同一页的字段用「；」拼成一条 evidence_text。
                "evidence_text": "；".join(texts),
                "confidence": 0.9,
            })
        return evidence

    def test_the_four_public_units_reproduce_the_published_labels(self):
        self.assertEqual(4, len(self.gold), [item["case_group"] for item in self.gold])
        labels = []
        for gold in self.gold:
            context = self.inputs[gold["audit_unit_id"]]
            result = judge(context, evidence=self._evidence(gold))
            labels.append(result.get("verdict"))
            self.assertEqual(
                gold["label"], result.get("verdict"),
                "%s %s: %s" % (gold["case_group"], gold["case_name"], result.get("reason_code")),
            )
        self.assertEqual(["pass", "reject", "pass", "ambiguous"], labels)


class VersionIsolationTests(unittest.TestCase):
    """The sixty advanced rules only exist in 3.0; other versions must error."""

    def test_unsupported_version_is_an_error(self):
        context = make_context("R037", version="3.1", metadata={"declared_capacity_ml": 500})
        result = judge(context, [fact("capacity", "500 mL")])
        self.assertEqual("error", result["execution_status"])
        self.assertEqual("rule_version_unsupported", result["error_code"])
        self.assertNotIn("verdict", result)


if __name__ == "__main__":
    unittest.main()
