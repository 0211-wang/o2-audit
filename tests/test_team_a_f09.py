"""Unit checks for the F09 cross-material judges (R049–R054).

These rules compare facts that live on *different* materials: package photos,
certificate pages and the declared metadata. The tests build each side
explicitly so a regression shows up as a wrong verdict instead of a silent
fallback to "ambiguous".
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

import team_a  # noqa: E402

PKG = "mat-package"
CERT = "mat-cert"
CERT2 = "mat-cert-2"


def material(material_id, role="certificate_pages", page=1):
    return {
        "material_id": material_id,
        "role": role,
        "relative_path": "assets/%s.png" % material_id,
        "media_type": "image/png",
        "page_index": page,
    }


def materials(cert_pages=((CERT, 1),), package=True):
    items = []
    if package:
        items.append(material(PKG, "package_photos", 1))
    for material_id, page in cert_pages:
        items.append(material(material_id, "certificate_pages", page))
    return items


def make_context(rule_id, *, version="3.0", metadata=None, material_list=None,
                 unit="unit-f09", review_date="2029-03-01"):
    return {
        "audit_unit_id": unit,
        "sample_id": "sample-f09",
        "rule_id": rule_id,
        "rule_version": version,
        "review_date": review_date,
        "metadata": dict(metadata or {}),
        "materials": material_list if material_list is not None else materials(),
    }


def make_artifact(rule_id, version="3.0"):
    return {
        "artifact_version": "sha256-" + "0" * 64,
        "sha256": "0" * 64,
        "path": "engine/000001.json",
        "rule": {"rule_id": rule_id, "version": version, "rule_text": "规则原文"},
        "config": {"mode": "team", "extractor": "team_b:extract", "judge": "team_a:judge"},
    }


def fact(name, value=None, status="observed", ref="ev-pkg", index=0):
    return {
        "fact_id": "f-%s-%d" % (name, index),
        "key": name,
        "status": status,
        "value": value,
        "evidence_refs": [ref] if ref else [],
    }


def line_evidence(text, *, material_id=CERT, evidence_id="ev-1", page=1):
    role = "package_photos" if material_id == PKG else "certificate_pages"
    return {
        "evidence_id": evidence_id,
        "source": role,
        "material_id": material_id,
        "page": page,
        "bbox": [0.1, 0.1, 0.9, 0.2],
        "location": "字段行",
        "evidence_text": text,
        "confidence": 0.9,
    }


def lines(*texts, material_id=CERT, page=1):
    """One evidence record per line: the pipeline keys evidence by id."""
    return [
        line_evidence(text, material_id=material_id, page=page,
                      evidence_id="ev-%s-%d" % (material_id, index))
        for index, text in enumerate(texts)
    ]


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


class R049MaterialNumberTests(unittest.TestCase):
    """R049：包装、证明首页、商品申报三方编号一致。"""

    def _sides(self, package="QLAB-753826", certificate="QLAB-753826",
               declared="QLAB-753826"):
        facts = [
            fact("material_number", package, ref="ev-pkg"),
            fact("certificate_no", certificate, ref="ev-cert", index=1),
        ]
        evidence = [
            line_evidence("材料编号：%s" % package, material_id=PKG, evidence_id="ev-pkg"),
            line_evidence("材料编号：%s" % certificate, evidence_id="ev-cert"),
        ]
        metadata = {"material_number": declared} if declared else {}
        return make_context("R049", metadata=metadata), facts, evidence

    def test_three_way_match_passes(self):
        context, facts, evidence = self._sides()
        self.assertEqual(("pass", "material_number_consistent"),
                         verdict(judge(context, facts=facts, evidence=evidence)))

    def test_declared_mismatch_is_rejected(self):
        context, facts, evidence = self._sides(declared="QLAB-753827")
        self.assertEqual(("reject", "material_number_mismatch"),
                         verdict(judge(context, facts=facts, evidence=evidence)))

    def test_package_and_certificate_mismatch_is_rejected(self):
        context, facts, evidence = self._sides(package="QLAB-753827")
        self.assertEqual(("reject", "material_number_mismatch"),
                         verdict(judge(context, facts=facts, evidence=evidence)))

    def test_missing_declared_number_is_ambiguous(self):
        context, facts, evidence = self._sides(declared=None)
        self.assertEqual(("ambiguous", "material_number_incomplete"),
                         verdict(judge(context, facts=facts, evidence=evidence)))

    def test_two_agreeing_sides_are_not_enough(self):
        context = make_context("R049", metadata={},
                               material_list=materials(cert_pages=((CERT, 1),)))
        facts = [fact("certificate_no", "QLAB-753826", ref="ev-cert")]
        evidence = [line_evidence("材料编号：QLAB-753826", evidence_id="ev-cert")]
        self.assertEqual(("ambiguous", "material_number_incomplete"),
                         verdict(judge(context, facts=facts, evidence=evidence)))

    def test_unreadable_certificate_number_is_ambiguous(self):
        context = make_context("R049", metadata={"material_number": "QLAB-753826"})
        facts = [
            fact("material_number", "QLAB-753826", ref="ev-pkg"),
            fact("certificate_no", None, status="unreadable", ref="ev-cert", index=1),
        ]
        evidence = [line_evidence("材料编号：QLAB-753826", material_id=PKG,
                                  evidence_id="ev-pkg")]
        self.assertEqual(("ambiguous", "material_number_incomplete"),
                         verdict(judge(context, facts=facts, evidence=evidence)))


class R050ComponentTests(unittest.TestCase):
    """R050：证明组件表 component_id—型号配对须与申报清单逐项一致。"""

    def _context(self, declared=None, **kwargs):
        metadata = {"declared_components": declared if declared is not None else [
            {"component_id": "a", "model": "EDU-753"},
            {"component_id": "b", "model": "EDU-268"},
        ]}
        return make_context("R050", metadata=metadata, **kwargs)

    def test_matching_pairs_pass(self):
        result = judge(self._context(), evidence=lines("a → EDU-753", "b → EDU-268"))
        self.assertEqual(("pass", "components_match"), verdict(result))

    def test_swapped_pairs_are_rejected(self):
        result = judge(self._context(), evidence=lines("a → EDU-268", "b → EDU-753"))
        self.assertEqual(("reject", "component_model_mismatch"), verdict(result))

    def test_missing_component_is_rejected(self):
        result = judge(self._context(), evidence=lines("a → EDU-753"))
        self.assertEqual(("reject", "component_missing"), verdict(result))

    def test_arrow_empty_model_is_ambiguous(self):
        result = judge(self._context(), evidence=lines("a → EDU-753", "b → "))
        self.assertEqual(("ambiguous", "component_model_unreadable"), verdict(result))

    def test_arrow_compact_format_without_spaces_passes(self):
        result = judge(self._context(), evidence=lines("a →EDU-753", "b→EDU-268"))
        self.assertEqual(("pass", "components_match"), verdict(result))

    def test_unreadable_model_is_ambiguous(self):
        result = judge(self._context(), evidence=lines("a → EDU-753", "b → {MASK}"))
        self.assertEqual(("ambiguous", "component_model_unreadable"), verdict(result))

    def test_extra_component_is_rejected(self):
        result = judge(self._context(),
                       evidence=lines("a → EDU-753", "b → EDU-268", "c → EDU-100"))
        self.assertEqual(("reject", "component_undeclared"), verdict(result))

    def test_matrix_labels_without_pairing_are_ambiguous(self):
        result = judge(self._context(), evidence=lines("T1", "T2", "T3", "P470", "P438", "P279"))
        self.assertEqual(("ambiguous", "component_pairing_unknown"), verdict(result))

    def test_missing_declared_components_is_ambiguous(self):
        result = judge(self._context(declared=[]), evidence=lines("a → EDU-753"))
        self.assertEqual(("ambiguous", "declared_components_unknown"), verdict(result))

    # --- B 的矩阵新格式：component_model_pair 事实，每格一条 ---

    def _cell(self, value, *, status="observed", ref="ev-cell", index=0):
        return fact("component_model_pair", value, status=status, ref=ref, index=index)

    def _cells(self, pairs, hatched=0):
        facts = [self._cell(value, ref="ev-cell-%d" % i, index=i)
                 for i, value in enumerate(pairs)]
        for i in range(hatched):
            facts.append(fact("component_model_pair", None, status="unreadable",
                              ref="ev-cell-%d" % (len(pairs) + i), index=len(pairs) + i))
        evidence = [
            line_evidence("格子 %d" % i, material_id=CERT, evidence_id="ev-cell-%d" % i)
            for i in range(len(pairs) + hatched)
        ]
        return facts, evidence

    def test_typed_pairs_match_pass(self):
        facts, evidence = self._cells(["a=EDU-753", "b=EDU-268"])
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("pass", "components_match"), verdict(result))

    def test_typed_swapped_pairs_are_rejected(self):
        facts, evidence = self._cells(["a=EDU-268", "b=EDU-753"])
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("reject", "component_model_mismatch"), verdict(result))

    def test_typed_undeclared_component_is_rejected(self):
        facts, evidence = self._cells(["a=EDU-753", "b=EDU-268", "c=EDU-100"])
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("reject", "component_undeclared"), verdict(result))

    def test_typed_missing_component_with_no_hatch_is_rejected(self):
        facts, evidence = self._cells(["a=EDU-753"])
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("reject", "component_missing"), verdict(result))

    def test_typed_missing_component_with_hatch_is_ambiguous(self):
        facts, evidence = self._cells(["a=EDU-753"], hatched=1)
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("ambiguous", "component_model_unreadable"), verdict(result))

    def test_typed_all_correct_with_hatch_is_ambiguous(self):
        facts, evidence = self._cells(["a=EDU-753", "b=EDU-268"], hatched=1)
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("ambiguous", "component_model_unreadable"), verdict(result))

    def test_typed_pair_accepts_colon_separator(self):
        facts, evidence = self._cells(["a：EDU-753", "b:EDU-268"])
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("pass", "components_match"), verdict(result))

    def test_typed_facts_win_over_text_evidence(self):
        facts, evidence = self._cells(["a=EDU-753", "b=EDU-268"])
        evidence.extend(lines("a → EDU-268", "b → EDU-100"))
        result = judge(self._context(), facts=facts, evidence=evidence)
        self.assertEqual(("pass", "components_match"), verdict(result))


class R050GridVisionTests(unittest.TestCase):
    """R050 矩阵黑点：视觉解码路径（PIL 合成矩阵图，无 typed 事实）。

    图布局：720×540，竖网格线 x=125/308、y 143–473；2 行 2 列，
    黑点 14×14 落在格心；斜纹格画对角斜线（覆盖率 ≥4%）。
    """

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="r050-grid-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _draw(self, dots, hatched=()):
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (720, 540), (248, 248, 248))
        draw = ImageDraw.Draw(img)
        ink = (20, 20, 20)
        for x in (125, 308):
            draw.line((x, 143, x, 473), fill=ink, width=2)
        col_centers = [216.5, 399.5]
        row_centers = [225.5, 390.5]
        for row, col in dots:
            cx, cy = col_centers[col], row_centers[row]
            draw.rectangle((cx - 7, cy - 7, cx + 7, cy + 7), fill=ink)
        for row, col in hatched:
            x0 = 308 if col else 125
            y0 = 308 if row else 143
            for k in range(5):
                draw.line((x0 + 4 + 18 * k, y0, x0 + 18 * k + 161, y0 + 165),
                          fill=ink, width=2)
        path = os.path.join(self._tmp, "matrix.png")
        img.save(path)
        return path

    def _context(self):
        metadata = {"declared_components": [
            {"component_id": "a", "model": "EDU-753"},
            {"component_id": "b", "model": "EDU-268"},
        ]}
        cert = material(CERT, "certificate_pages", 1)
        cert["relative_path"] = "matrix.png"
        context = make_context("R050", metadata=metadata, material_list=[cert])
        context["_material_root"] = self._tmp
        return context

    def _evidence(self):
        return lines("组件编号为行，型号为列。网格内每个黑点表示一条对应记录。",
                     "EDU-753；EDU-268", "a；b")

    def test_grid_all_dots_correct_passes(self):
        self._draw([(0, 0), (1, 1)])
        result = judge(self._context(), evidence=self._evidence())
        self.assertEqual(("pass", "components_match"), verdict(result))

    def test_grid_swapped_dots_are_rejected(self):
        self._draw([(0, 1), (1, 0)])
        result = judge(self._context(), evidence=self._evidence())
        self.assertEqual(("reject", "component_model_mismatch"), verdict(result))

    def test_grid_missing_cell_blank_is_rejected(self):
        self._draw([(0, 0)])
        result = judge(self._context(), evidence=self._evidence())
        self.assertEqual(("reject", "component_missing"), verdict(result))

    def test_grid_missing_cell_hatched_is_ambiguous(self):
        self._draw([(0, 0)], hatched=[(1, 1)])
        result = judge(self._context(), evidence=self._evidence())
        self.assertEqual(("ambiguous", "component_model_unreadable"), verdict(result))


class R051BatchRangeTests(unittest.TestCase):
    """R051：包装数字批次号须落在证明给出的闭区间内。"""

    def _context(self):
        return make_context("R051")

    def _facts(self, batch="000123", status="observed"):
        return [fact("batch_number", batch, status=status, ref="ev-pkg")]

    def test_in_range_passes(self):
        result = judge(self._context(), facts=self._facts(),
                       evidence=lines("批次区间：100-200"))
        self.assertEqual(("pass", "batch_in_range"), verdict(result))

    def test_out_of_range_is_rejected(self):
        result = judge(self._context(), facts=self._facts("000250"),
                       evidence=lines("批次区间：100-200"))
        self.assertEqual(("reject", "batch_out_of_range"), verdict(result))

    def test_non_numeric_batch_is_rejected(self):
        result = judge(self._context(), facts=self._facts("20320229-753"),
                       evidence=lines("批次区间：100-200"))
        self.assertEqual(("reject", "batch_number_invalid"), verdict(result))

    def test_missing_range_is_ambiguous(self):
        result = judge(self._context(), facts=self._facts(),
                       evidence=lines("材料编号：QLAB-753826"))
        self.assertEqual(("ambiguous", "batch_range_unknown"), verdict(result))

    def test_reversed_range_is_rejected(self):
        result = judge(self._context(), facts=self._facts(),
                       evidence=lines("批次区间：200-100"))
        self.assertEqual(("reject", "batch_range_invalid"), verdict(result))

    def test_leading_zeros_do_not_change_the_value(self):
        result = judge(self._context(), facts=self._facts("000100"),
                       evidence=lines("批次区间：100-200"))
        self.assertEqual(("pass", "batch_in_range"), verdict(result))

    def test_unreadable_batch_is_ambiguous(self):
        result = judge(self._context(), facts=self._facts(None, "unreadable"),
                       evidence=lines("批次区间：100-200"))
        self.assertEqual(("ambiguous", "batch_number_unreadable"), verdict(result))


class R052SpecTests(unittest.TestCase):
    """R052：申报型号的证明规格须等于包装规格，不得借用别型号的规格。"""

    def _context(self, model="EDU-753"):
        return make_context("R052", metadata={"declared_model": model})

    def _package(self, spec="500 mL"):
        return [fact("spec", spec, ref="ev-pkg")]

    def test_matching_spec_passes(self):
        result = judge(self._context(), facts=self._package(),
                       evidence=lines("EDU-753 → 500 mL"))
        self.assertEqual(("pass", "package_spec_matches"), verdict(result))

    def test_mismatched_spec_is_rejected(self):
        result = judge(self._context(), facts=self._package(),
                       evidence=lines("EDU-753 → 750 mL"))
        self.assertEqual(("reject", "package_spec_mismatch"), verdict(result))

    def test_spec_of_another_model_is_rejected(self):
        result = judge(self._context(), facts=self._package("500 mL"),
                       evidence=lines("EDU-753 → 750 mL", "EDU-268 → 500 mL"))
        self.assertEqual(("reject", "spec_borrowed_from_other_model"), verdict(result))

    def test_missing_package_spec_is_ambiguous(self):
        result = judge(self._context(), evidence=lines("EDU-753 → 500 mL"))
        self.assertEqual(("ambiguous", "package_spec_unknown"), verdict(result))

    def test_missing_spec_table_is_ambiguous(self):
        result = judge(self._context(), facts=self._package(),
                       evidence=lines("材料编号：QLAB-753826"))
        self.assertEqual(("ambiguous", "certificate_spec_table_unknown"), verdict(result))

    def test_declared_model_absent_from_table_is_ambiguous(self):
        result = judge(self._context(), facts=self._package(),
                       evidence=lines("EDU-268 → 500 mL"))
        self.assertEqual(("ambiguous", "declared_spec_unknown"), verdict(result))


class R053AppendixAnchorTests(unittest.TestCase):
    """R053：包装主型号与材料编号须同时匹配证明附图可见字段。"""

    def _facts(self):
        return [
            fact("model", "EDU-753", ref="ev-pkg"),
            fact("material_number", "QLAB-753826", ref="ev-pkg", index=1),
        ]

    def test_matching_anchors_pass(self):
        result = judge(make_context("R053"), facts=self._facts(),
                       evidence=lines("附图型号：EDU-753", "附图材料编号：QLAB-753826"))
        self.assertEqual(("pass", "appendix_anchor_matches"), verdict(result))

    def test_number_mismatch_is_rejected(self):
        result = judge(make_context("R053"), facts=self._facts(),
                       evidence=lines("附图型号：EDU-753", "附图材料编号：QLAB-753827"))
        self.assertEqual(("reject", "appendix_anchor_mismatch"), verdict(result))

    def test_missing_appendix_fields_is_ambiguous(self):
        result = judge(make_context("R053"), facts=self._facts(),
                       evidence=lines("材料编号：QLAB-753826"))
        self.assertEqual(("ambiguous", "appendix_anchor_missing"), verdict(result))

    def test_missing_package_anchor_is_ambiguous(self):
        result = judge(make_context("R053"),
                       facts=[fact("model", "EDU-753", ref="ev-pkg")],
                       evidence=lines("附图型号：EDU-753", "附图材料编号：QLAB-753826"))
        self.assertEqual(("ambiguous", "package_anchor_unknown"), verdict(result))

    def test_unreadable_appendix_is_ambiguous(self):
        result = judge(make_context("R053"), facts=self._facts(),
                       evidence=lines("附图型号：{MASK}", "附图材料编号：QLAB-753826"))
        self.assertEqual(("ambiguous", "appendix_anchor_unreadable"), verdict(result))


class R054ContactTests(unittest.TestCase):
    """R054：同号且均未作废的两份证明，联系方不同判 ambiguous。"""

    def _context(self):
        return make_context("R054", material_list=materials(
            cert_pages=((CERT, 1), (CERT2, 2)),
        ))

    def _facts(self, first_party="甲公司", second_party="甲公司", void_first=False):
        facts = [
            fact("certificate_no", "QLAB-753826", ref="ev-c1"),
            fact("certificate_no", "QLAB-753826", ref="ev-c2", index=1),
            fact("contact_party", first_party, ref="ev-c1", index=2),
            fact("contact_party", second_party, ref="ev-c2", index=3),
        ]
        if void_first:
            facts.append(fact("void_mark", "true", ref="ev-c1", index=4))
        return facts

    def _evidence(self):
        return [
            line_evidence("材料编号：QLAB-753826", evidence_id="ev-c1"),
            line_evidence("材料编号：QLAB-753826", material_id=CERT2,
                          evidence_id="ev-c2", page=2),
        ]

    def test_different_parties_are_ambiguous(self):
        result = judge(self._context(), facts=self._facts("甲公司", "乙公司"),
                       evidence=self._evidence())
        self.assertEqual(("ambiguous", "contact_party_conflict"), verdict(result))

    def test_same_party_passes(self):
        result = judge(self._context(), facts=self._facts("甲公司", "甲公司"),
                       evidence=self._evidence())
        self.assertEqual(("pass", "contact_party_consistent"), verdict(result))

    def test_single_certificate_is_not_applicable(self):
        context = make_context("R054", material_list=materials(cert_pages=((CERT, 1),)))
        facts = [
            fact("certificate_no", "QLAB-753826", ref="ev-c1"),
            fact("contact_party", "甲公司", ref="ev-c1", index=1),
        ]
        result = judge(context, facts=facts,
                       evidence=[line_evidence("材料编号：QLAB-753826", evidence_id="ev-c1")])
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))
        self.assertEqual("not_applicable", result.get("applicability"))

    def test_voided_certificate_is_ignored(self):
        result = judge(self._context(),
                       facts=self._facts("甲公司", "乙公司", void_first=True),
                       evidence=self._evidence())
        self.assertEqual(("pass", "rule_not_applicable"), verdict(result))


class VersionIsolationTests(unittest.TestCase):
    def test_unsupported_version_raises_a_legal_error(self):
        result = judge(make_context("R051", version="9.9"))
        self.assertEqual("error", result.get("execution_status"))
        self.assertEqual("rule_version_unsupported", result.get("error_code"))
        self.assertNotIn("verdict", result)


@unittest.skipUnless(os.environ.get("O2_OFFICIAL_DIR"), "O2_OFFICIAL_DIR is not set")
class R050PublicCaseTests(unittest.TestCase):
    """Gold regression for the public R050 units."""

    @classmethod
    def setUpClass(cls):
        root = Path(os.environ["O2_OFFICIAL_DIR"]) / "03_公开开发集"
        with (root / "inputs" / "audit_inputs.jsonl").open(encoding="utf-8") as handle:
            cls.inputs = [json.loads(line) for line in handle if line.strip()]
        with (root / "references" / "audit_gold.jsonl").open(encoding="utf-8") as handle:
            cls.gold = {
                item["audit_unit_id"]: item
                for item in (json.loads(line) for line in handle if line.strip())
            }

    def _cases(self, of_matrix):
        return [
            item for item in self.inputs
            if item.get("rule_id") == "R050" and item["audit_unit_id"] in self.gold
            and self.gold[item["audit_unit_id"]]["case_group"].startswith("V034") == of_matrix
        ]

    def _run(self, item, gold):
        materials_list = [
            material(entry["material_id"], entry.get("role", "certificate_pages"),
                     entry.get("page_index", 1))
            for entry in item["materials"]
        ]
        evidence = []
        for block in gold["evidence"]:
            for index, fact_block in enumerate(block.get("visible_facts") or []):
                # 不可读的证据仍保留字段标签（如 "b → {MASK}"），只在标签也丢失时才退化成裸掩码。
                text = fact_block.get("text") or ""
                if not fact_block.get("readable", True) and "{MASK}" not in text:
                    text = "{MASK}"
                evidence.append(line_evidence(
                    text, material_id=block["material_id"],
                    evidence_id="ev-%s-%d" % (block["material_id"], index),
                    page=block.get("page_index", 1),
                ))
        context = make_context(
            item["rule_id"], metadata=item.get("metadata") or {},
            material_list=materials_list, unit=item["audit_unit_id"],
        )
        return judge(context, evidence=evidence)

    def test_public_text_cases_match_gold(self):
        cases = self._cases(of_matrix=False)
        self.assertEqual(4, len(cases))
        labels = []
        for item in sorted(cases, key=lambda entry: self.gold[entry["audit_unit_id"]]["case_group"]):
            gold = self.gold[item["audit_unit_id"]]
            result = self._run(item, gold)
            self.assertEqual(gold["label"], result.get("verdict"), msg=gold.get("case_name"))
            labels.append(result.get("verdict"))
        self.assertEqual(["pass", "reject", "reject", "ambiguous"], labels)

    def test_matrix_cases_report_unknown_pairing(self):
        """矩阵式组件表的配对画成黑点，B 目前只输出行列标签，A 不能猜排列。"""
        cases = self._cases(of_matrix=True)
        self.assertEqual(4, len(cases))
        for item in cases:
            gold = self.gold[item["audit_unit_id"]]
            result = self._run(item, gold)
            self.assertEqual("ambiguous", result.get("verdict"), msg=gold.get("case_name"))
            self.assertEqual("component_pairing_unknown", result.get("reason_code"))


if __name__ == "__main__":
    unittest.main()
