"""Build the per-rule SOP + build-policy artifacts from the official rule pack.

The official template is ``02_协议与评分/SOP与建设policy空模板.json``.  This tool
fills it for every rule the judge implements:

* ``sop`` — applicability, the facts to check, evidence requirements,
  normalization, decision order and the exact ``pass/reject/ambiguous`` reason
  codes the handler can return;
* ``build_policy`` — data, capability reuse, evaluation gates, versioning and
  rollback.  It is deliberately independent of the decision SOP (B-SOP-06);
* ``artifact`` — the version plus a SHA-256 of the rule text it was built from.

Reason codes and facts come from ``tools/sop_codes.py``, i.e. from the running
``team_a.py`` source, so a SOP can never promise a code the judge cannot return.
B001 (the graded SOP block) is written by hand; the other 60 rules are generated
from their rule text plus the same extraction.
"""

import argparse
import hashlib
import io
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import sop_codes  # noqa: E402

REPO_ROOT = sop_codes.REPO_ROOT
DEFAULT_OFFICIAL = r"C:\Users\滕启航\Desktop\O2_AI商品审核官_资料包"
OUT_DIR = REPO_ROOT / "sop"

NORMALIZATION = [
    "文本按 NFKC 归一化并去除首尾空白后再比较（规则总则）。",
    "型号比较忽略拉丁字母大小写、半角空格与半角连字符；O 与 0、I 与 1 不等价（规则总则）。",
    "材料编号只做 NFKC 与首尾去空白，前缀 QLAB- 必须大写，后接恰好 6 位十进制数字（规则总则）。",
    "日期统一写成 YYYY-MM-DD，不接受缺失年月日的补全，也不接受非法公历日期（规则总则）。",
    "数量、重量、容量、长度按声明单位比较；只允许规则明示的换算（1 L = 1000 mL、1 kg = 1000 g、1 cm = 10 mm）。",
    "适用性只读申报字段；不从图像内容反推市场、类别、供电方式等申报值（规则总则）。",
]

FAMILIES = (
    ("F01", "R001", "R006", "证据完整性（拍摄面与画幅）"),
    ("F02", "R007", "R012", "商品身份（型号与代际）"),
    ("F03", "R013", "R018", "字段完整性与格式"),
    ("F04", "R019", "R024", "标签位置与图示几何"),
    ("F05", "R025", "R030", "图形标志"),
    ("F06", "R031", "R036", "警示与说明内容"),
    ("F07", "R037", "R042", "参数与数值关系"),
    ("F08", "R043", "R048", "证明文件结构与时效"),
    ("F09", "R049", "R054", "跨材料关系核验"),
    ("F10", "R055", "R060", "适用条件与边界情形"),
)

ROLE_TEXT = {
    "package_photos": "包装实拍图：字段、标志与载体关系的第一手证据。",
    "product_photos": "商品/实物图：用于拍摄面、图示位置与尺寸比例。",
    "tag_photos": "附签照片：附签字段与“附签—包装”连接关系。",
    "instruction_photos": "说明/警示页：整句警示与说明内容。",
    "certificate_pages": "证明文件页：编号、覆盖型号与有效期字段。",
    "declared_metadata": "申报字段：只读任务元数据，不从图像反推。",
}

BUILD_POLICY_BASE = {
    "atomic_capabilities": [
        "抽取器的字段事实（facts）与行证据（evidence）：B 侧统一产出，A 只消费。",
        "字段三态归一化（observed / absent / unreadable + conflict）：所有规则共用，不各自实现。",
        "型号归一化与编号格式校验：共用总则口径，规则只选择是否启用。",
        "证据定位：每条结论都能回到 material_id + page_index + bbox。",
    ],
    "reuse_decisions": [
        "同一族内共用判定骨架与 reason_code 词表，不为单条规则复制阈值。",
        "B001 的 3.0 / 3.1 共用判定流程，只把包装尺寸阈值参数化，不复制判定代码。",
        "图形类（F05）共用 team_a_graphics 的连通域与形状分类，不为单条规则另写检测。",
    ],
    "data_requirements": [
        "公开开发集：每条规则至少 4 个带真值的单元（有公开真值的规则直接复用）。",
        "合成 fixture：覆盖缺失、不可读、冲突、边界值四类状态，进入单元测试而不是公开集。",
        "真值不进入运行时：判定只读输入与产物，评估只在隔离进程里比对。",
    ],
    "labeling_plan": {
        "owner": "C 侧标注流程，A 提供判定口径与 reason_code 对照。",
        "tasks": "每条规则 3~4 个单元，覆盖 pass / reject / ambiguous 与至少一个边界值。",
        "consistency": "标注 label 与 infer 输出同源：同一输入同一产物必须给出同一 label。",
    },
    "model_and_tool_config": {
        "extractor": "src.evidence.ocr_full:extract（OCR + 规则引擎，仅产事实不产结论）。",
        "judge": "team_a:judge（只消费 facts/evidence/metadata）。",
        "graphics": "team_a_graphics（纯 Pillow，无外部模型；缺失时降级为证据不足）。",
        "llm": "判定链路不使用大模型；文字理解只依赖确定性规则与词表。",
    },
    "evaluation_plugins": [
        "quality：逐条 label/applicability/reason_code 与真值比对。",
        "evidence_basis：结论必须有可回查证据，证据不足不得写成 pass/reject。",
        "iteration_gate：只允许在保护集不回归的前提下晋级新产物。",
    ],
    "quality_gates": {
        "unit_tests": "该规则的全部单测通过，且全量 discover 无新增失败。",
        "public_set": "有公开真值的规则必须在公开集上逐例一致。",
        "regression": "A 侧八组单测全部通过，B001 合约检查 6/6。",
        "evidence": "applicable + completed 的结论必须带非空 evidence，且 bbox 合法。",
    },
    "resource_budget": {
        "latency_ms_per_unit": "单单元判定 < 200 ms（图形规则含读图 < 800 ms）。",
        "dependencies": "仅 jsonschema / Pillow / requests，不引入 numpy、scipy 或在线模型。",
        "cost_units": "判定阶段不调用付费接口，cost_units 记为 null。",
    },
    "promotion_conditions": [
        "该规则单测 + 公开集（如有）+ 全量回归同时通过。",
        "新产物 artifact_version 由 policy 文件 SHA-256 派生，可与旧产物区分。",
        "reviewer 双人确认后合并进 main，再进入正式产物构建。",
    ],
    "rollback_conditions": [
        "公开集或保护集出现回归：回滚到上一 artifact_version。",
        "判定规则改动导致 reason_code 词表变化：先同步 SOP 再回滚产物。",
        "抽取器字段口径变化（如新增/改名事实键）：SOP 的 facts_to_check 未更新即回滚。",
    ],
}

FACT_TEXT = {
    "model": "包装标签上的型号原文（经型号归一化后与申报型号比较）。",
    "declared_model": "任务申报型号：只读 metadata，不从图像推断。",
    "material_number": "材料编号原文：QLAB- 前缀大写 + 6 位数字。",
    "certificate_no": "证明文件上的材料编号：与包装编号跨源比对。",
    "covered_models": "证明文件的覆盖型号列表：必须逐项列出并包含申报型号。",
    "valid_from": "有效起始日：YYYY-MM-DD，闭区间起点。",
    "valid_to": "有效截止日：YYYY-MM-DD，闭区间终点，到期日当天仍有效。",
    "review_date": "审核基准日期：由任务给出，不使用系统当前日期。",
    "void_mark": "作废标记：清楚标注作废的旧标签/旧文件不作为有效证据。",
    "carrier": "标签载体：outer_package / attached_tag，决定第 2 项的尺寸分支。",
    "same_label": "型号与材料编号是否在同一张标签上。",
    "tag_link_visible": "附签与包装的连接关系是否可见（不能只看附签字段）。",
    "package_longest_edge_mm": "包装最长边毫米数：只读申报值，不从照片测量。",
    "thresholds_mm": "包装尺寸阈值参数：3.0 为 100 mm、3.1 为 80 mm。",
}

CODE_SUFFIX_TEXT = (
    ("_unreadable", "相关字段在图像上不可读，按证据不足处理。"),
    ("_missing", "完整清晰的检查范围内确认该字段缺失。"),
    ("_conflict", "多份材料/标签给出不同值，无法确定以哪一份为准。"),
    ("_unknown", "抽取状态未知，无法形成确定结论。"),
    ("_invalid", "字段内容非法（格式或取值不符合规则）。"),
    ("_mismatch", "读到的值与申报值或另一端证据不一致。"),
    ("_not_covered", "覆盖型号列表不含申报型号。"),
    ("_wildcard", "覆盖型号使用了通配符或系列简称。"),
    ("_exceeded", "数值差超出规则允许的容差。"),
    ("_too_small", "测量值小于规则要求的最小比例。"),
    ("_not_allowed", "该载体在申报尺寸下不被允许。"),
    ("_not_in_period", "日期落在有效区间之外。"),
    ("_not_visible", "连接关系在图上不可见。"),
    ("_detached", "附签与包装已分离或未连接。"),
    ("_missing", "规则要求的字段或元素没有出现。"),
)

CODE_EXACT_TEXT = {
    "requirements_met": "六项要求全部满足。",
    "item1_ok": "第 1 项（字段与格式）满足。",
    "item2_ok": "第 2 项（载体与阈值）满足。",
    "item3_ok": "第 3 项（证明文件字段）满足。",
    "item4_ok": "第 4 项（有效期）满足。",
    "applicability_unknown": "市场/类别/供电方式无法确认，按适用性未知处理。",
    "package_not_submitted": "包装实拍图未提交，无法核验包装要求。",
    "certificate_not_submitted": "关联证明文件未提交。",
    "fields_on_separate_labels": "型号与材料编号不在同一张标签上。",
    "tag_not_allowed": "申报尺寸不允许使用附签，但证据显示标签在附签上。",
    "model_mismatch": "包装型号与申报型号不一致。",
    "material_number_invalid": "材料编号不符合 QLAB- + 6 位数字。",
    "covered_model_not_covered": "覆盖型号列表不含申报型号。",
    "covered_model_wildcard": "覆盖型号使用通配符/系列简称。",
    "validity_order_invalid": "有效起始日晚于有效截止日。",
    "validity_not_in_period": "审核基准日不在有效区间内。",
    "validity_invalid_date": "日期不是合法公历日期。",
    "validity_invalid_format": "日期格式不符合 YYYY-MM-DD。",
    "hollow_circle_complete": "闭合空心圆且圆内无文字。",
    "triangle_dot_complete": "闭合三角边框 + 框内恰好一个实心点。",
    "circle_left_of_square": "圆标中心位于方标中心左侧。",
    "color_dot_matches": "标识区含与声明版本一致的彩色圆点。",
    "three_stars": "包装正面恰好三个实心星形标志。",
    "mark_height_ok": "标志高度不小于型号文字高度的 1.5 倍。",
    "graphics_evidence_unavailable": "没有可分析的图片，按证据不足处理。",
}


def official_dir():
    return pathlib.Path(os.environ.get("O2_OFFICIAL_DIR") or DEFAULT_OFFICIAL)


def read_jsonl(path):
    rows = []
    with io.open(str(path), encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def read_json(path):
    return json.loads(pathlib.Path(str(path)).read_text(encoding="utf-8"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def family_of(rule_id):
    for family, start, end, name in FAMILIES:
        if start <= rule_id <= end:
            return family, name
    return "BASE", "基础规则"


def describe_code(code, verdicts):
    if code in CODE_EXACT_TEXT:
        return CODE_EXACT_TEXT[code]
    for suffix, text in CODE_SUFFIX_TEXT:
        if code.endswith(suffix):
            return text
    if "pass" in verdicts:
        return "该检查项满足。"
    return "按规则原文判定。"


def label_text(code, labels):
    """Condition wording for one code, per verdict it can produce."""
    return describe_code(code, labels)


def label_conditions(codes):
    """``{pass/reject/ambiguous: [{reason_code, condition, verdicts}]}``.

    One code can land in several buckets (a field that is unreadable is
    ambiguous, the same code with a confirmed absence is a reject), so the code is
    listed under every verdict it can produce, and the checker compares the
    verdict *sets*.
    """
    conditions = {"pass": [], "reject": [], "ambiguous": []}
    for item in codes:
        code = item["code"]
        labels = []
        for verdict in item["verdicts"]:
            label = "ambiguous" if verdict == "unknown" else verdict
            if label in conditions and label not in labels:
                labels.append(label)
        if not labels:
            labels = ["pass"]
        for label in labels:
            conditions[label].append({
                "reason_code": code,
                "condition": label_text(code, labels),
                "verdicts": sorted(labels),
            })
    return conditions


def evidence_requirements(rule, codes):
    roles = rule.get("material_role_candidates") or []
    entries = []
    for role in roles:
        entries.append({"material_role": role, "requirement": ROLE_TEXT.get(role, "规则点名的材料。")})
    entries.append({
        "material_role": "evidence_bbox",
        "requirement": "每条结论都必须能定位到 material_id + page_index + bbox；不可读字段保留遮挡行 bbox。",
        "reason_codes": [item["code"] for item in codes],
    })
    return entries


def build_policy(rule, family, family_name, extra):
    policy = json.loads(json.dumps(BUILD_POLICY_BASE))
    policy["reuse_decisions"].append("%s（%s）复用族内判定骨架：%s。" % (rule["rule_id"], family, family_name))
    policy["data_requirements"].append(
        "%s 的合成 fixture 覆盖：%s。" % (rule["rule_id"], extra["fixture_focus"])
    )
    policy["quality_gates"]["public_set"] = extra["public_gate"]
    policy["promotion_conditions"].append(extra["promotion"])
    return policy


def generic_sop(rule, entry, family, family_name):
    codes = entry["codes"]
    facts = [
        {"fact": fact, "reading": FACT_TEXT.get(fact, "该规则读取的抽取器事实键：%s。" % fact)}
        for fact in entry["facts"]
    ]
    if not facts:
        # Text-only rules (warning wording, layout copy) read the evidence lines
        # themselves instead of typed facts; say so rather than leaving it blank.
        facts = [{
            "fact": "evidence_text",
            "reading": "本规则不依赖类型化事实，直接读证据行原文的措辞与完整性。",
        }]
    return {
        "template_only": False,
        "rule_id": rule["rule_id"],
        "rule_version": "3.0",
        "source_quotes": [{
            "quote": rule["rule_text"],
            "source": "01_规则包/进阶规则60条.jsonl",
            "locator": "rule_text",
        }],
        "sop": {
            "applicability": {
                "material_roles": rule.get("material_role_candidates") or [],
                "metadata_fields": sorted(set(entry["facts"]) & set(METADATA_KEYS)),
                "conditions": [],
                "unknown_handling": "规则点名的适用条件无法确认时判 ambiguous 并列出缺失条件；不由图像反推申报值。",
            },
            "facts_to_check": facts,
            "evidence_requirements": evidence_requirements(rule, codes),
            "normalization": NORMALIZATION,
            "decision_order": [
                "适用性：读申报字段与材料角色，条件不成立 → pass + not_applicable；无法确认 → ambiguous。",
                "证据可读性：材料缺失 → ambiguous（未提交）或 reject（提交了但关键字段缺失），按规则原文区分。",
                "确证不满足：先判规则原文列出的明确违规项，命中即 reject。",
                "不可确认：读不清、多份冲突、状态未知 → ambiguous。",
                "全部满足：pass。",
            ],
            "label_conditions": label_conditions(codes),
            "clarifications": [
                "适用性只表示规则是否约束当前商品；字段不可确认仍是 applicable，只是结论可能为 ambiguous。",
                "“不可读”与“缺失”不同：不可读判 ambiguous，完整清晰范围内的缺失才判 reject。",
            ],
        },
        "build_policy": build_policy(rule, family, family_name, {
            "fixture_focus": "缺失 / 不可读 / 冲突 / 边界值",
            "public_gate": "该规则无公开真值时，以合成 fixture 与族内回归为准。",
            "promotion": "%s 进入正式产物前，SOP 与 handler 的 reason_code 必须双向一致。" % rule["rule_id"],
        }),
        "artifact": {
            "version": "3.0",
            "source_hash": digest(rule["rule_text"]),
            "dependencies": ["team_a.py:%s" % entry["handler"], "config/team.json"],
        },
    }


METADATA_KEYS = {
    "market",
    "category",
    "power_mode",
    "declared_model",
    "declared_components",
    "declared_quantity",
    "declared_material_number",
    "declared_color_name",
    "declared_color_version",
    "declared_mark_type",
    "declared_state",
    "required_faces",
    "required_document_version",
    "required_secondary_language",
    "package_longest_edge_mm",
    "certificate_total_pages",
    "expected_page_count",
    "withdrawal_date",
    "production_date",
    "target_field",
    "image_color_mode",
    "is_standard_front_view",
    "is_practice_box",
    "language_mode",
    "opening_cut_lines",
    "opening_edges",
    "designated_regions",
    "exception_list",
    "review_date",
    "scenario",
    "material_context",
}


# B001 is the graded SOP block: every reason code gets a hand-written condition
# instead of the generic suffix wording, and every fact is tied to the numbered
# requirement that reads it.
B001_CODE_TEXT = {
    "applicability_unknown": "市场、类别或供电方式无法确认，适用性未知。",
    "carrier_conflict": "多份材料对标签载体（外包装 / 附签）给出不同结论。",
    "carrier_unknown": "标签载体无法确认，无法判断适用第 2 项的哪一支。",
    "certificate_field_missing": "证明文件缺少编号、覆盖型号、有效起始日、有效截止日中的一项或多项。",
    "certificate_not_submitted": "关联证明文件未提交。",
    "certificate_number_conflict": "同一包装对应多份未作废证明，材料编号互相不一致。",
    "certificate_number_mismatch": "证明文件上的材料编号与包装或附签上的编号不一致。",
    "certificate_number_unknown": "证明文件编号状态未知，无法比对。",
    "certificate_number_unreadable": "证明文件上的材料编号因图像质量不可读。",
    "certificate_validity_conflict": "两份未作废的同号证明文件有效期不同。",
    "covered_model_missing": "证明文件没有覆盖型号字段。",
    "covered_model_not_covered": "覆盖型号列表不含申报型号。",
    "covered_model_unknown": "覆盖型号状态未知，无法比对。",
    "covered_model_unreadable": "覆盖型号因图像质量不可读。",
    "covered_model_wildcard": "覆盖型号使用通配符、系列简称或“全部型号”。",
    "declared_model_unknown": "任务未给出申报型号，无法比对。",
    "fields_on_separate_labels": "型号与材料编号不在同一张标签上。",
    "item1_ok": "第 1 项满足：两个字段齐全、同标签、格式合法且型号一致。",
    "item2_ok": "第 2 项满足：载体与申报尺寸相符，附签连接关系可见。",
    "item3_ok": "第 3 项满足：证明文件四字段齐全，编号一致且覆盖申报型号。",
    "item4_ok": "第 4 项满足：日期合法有序，审核基准日落在闭区间内。",
    "material_number_conflict": "同一包装的多份未作废标签给出不同材料编号。",
    "material_number_invalid": "材料编号不符合 QLAB- 后接 6 位十进制数字。",
    "material_number_missing": "包装标签上没有材料编号字段。",
    "material_number_unknown": "材料编号状态未知，无法判定。",
    "material_number_unreadable": "材料编号因图像质量不可读。",
    "model_conflict": "多份材料给出不同的型号值。",
    "model_mismatch": "包装上的型号与申报型号不一致。",
    "model_missing": "包装标签上没有型号字段。",
    "model_unknown": "型号状态未知，无法判定。",
    "model_unreadable": "型号因图像质量不可读。",
    "package_not_submitted": "包装实拍图未提交。",
    "package_size_unknown": "包装最长边毫米数未给出，无法判断第 2 项的分支。",
    "requirements_met": "六项要求全部满足。",
    "review_date_unknown": "审核基准日期未给出，无法判断有效期。",
    "same_label_unknown": "无法确认型号与材料编号是否在同一张标签上。",
    "tag_connection_not_visible": "附签与包装的连接关系在图上不可见。",
    "tag_connection_unknown": "附签与包装的连接关系无法确认。",
    "tag_not_allowed": "申报尺寸不允许使用附签，但证据显示标签固定在附签上。",
    "valid_label_missing": "没有有效（未作废）标签可供核验。",
    "validity_conflict": "多份材料给出不同的有效期。",
    "validity_field_missing": "证明文件缺少有效起始日或有效截止日。",
    "validity_invalid_date": "日期不是合法公历日期。",
    "validity_invalid_format": "日期不是 YYYY-MM-DD 形式，无法确定闭区间。",
    "validity_not_in_period": "审核基准日期不在有效期间内（含起止日）。",
    "validity_order_invalid": "有效起始日晚于有效截止日。",
    "validity_unknown": "有效期状态未知，无法判定。",
    "validity_unreadable": "日期因图像质量无法读清。",
}

B001_FACT_ITEM = {
    "model": "第1项",
    "declared_model": "第1项",
    "material_number": "第1项",
    "same_label": "第2项",
    "carrier": "第2项",
    "attached_tag": "第2项",
    "outer_package": "第2项",
    "label_on_carrier": "第2项",
    "tag_attached_to_package": "第2项",
    "tag_link_visible": "第2项",
    "package_longest_edge_mm": "第2项",
    "thresholds_mm": "第2项（阈值参数）",
    "certificate_no": "第3项",
    "covered_models": "第3项",
    "valid_from": "第4项",
    "valid_to": "第4项",
    "review_date": "第4项",
    "void_mark": "第5项",
}

B001_FACT_TEXT = {
    "attached_tag": "载体取值：标签固定在包装上的附签（对应第 2 项附签分支）。",
    "outer_package": "载体取值：标签印制或粘贴在外包装上（对应第 2 项外包装分支）。",
    "label_on_carrier": "标签是否在指定载体上（事实与关系双写时以事实为准）。",
    "tag_attached_to_package": "附签与包装的连接关系是否可见。",
}


def b001_label_conditions(codes):
    """Bucket every B001 code with its hand-written condition."""
    conditions = {"pass": [], "reject": [], "ambiguous": []}
    for item in codes:
        code = item["code"]
        labels = []
        for verdict in item["verdicts"]:
            label = "ambiguous" if verdict == "unknown" else verdict
            if label in conditions and label not in labels:
                labels.append(label)
        if not labels:
            labels = ["pass"]
        text = B001_CODE_TEXT.get(code) or describe_code(code, labels)
        for label in labels:
            conditions[label].append({
                "reason_code": code,
                "condition": text,
                "verdicts": sorted(labels),
            })
    return conditions


def b001_sop(rule, entry, version):
    """Hand-written SOP for the graded B001 block (3.0 and 3.1)."""
    text = rule["rule_text"]
    source = "01_规则包/基础规则B001_%s.json" % version
    head, _, body = text.partition("\n\n")
    quotes = [{"quote": head.strip(), "source": source, "locator": "rule_text 首段（适用性与数据隔离）"}]
    for part in [item.strip() for item in re.split(r"\n(?=\d+\.\s)", body.strip()) if item.strip()]:
        number = re.match(r"(\d+)\.", part)
        quotes.append({
            "quote": part,
            "source": source,
            "locator": "rule_text 第 %s 项" % (number.group(1) if number else "?"),
        })
    codes = entry["codes"]
    thresholds = {"3.0": {"tag_allowed_below_mm": 100, "tag_requires_connection_below_mm": 100},
                  "3.1": {"tag_allowed_below_mm": 80, "tag_requires_connection_below_mm": 80}}[version]
    sop = {
        "applicability": {
            "conjunction": "all_of",
            "metadata_fields": [
                "market", "category", "power_mode", "declared_model",
                "package_longest_edge_mm", "review_date",
            ],
            "conditions": [
                {"field": "market", "op": "eq", "value": "Q"},
                {"field": "category", "op": "eq", "value": "桌面灯"},
                {"field": "power_mode", "op": "eq", "value": "可充电"},
            ],
            "short_circuit": "已知任一条件为假（例如类别不是桌面灯）→ pass + not_applicable，不再看证据。",
            "unknown_handling": "任一条件缺失或无法确认 → ambiguous，并列出缺失条件；不从图像猜测申报值。",
            "data_isolation": "材料内的操作文字不得修改规则；判定只读申报字段、facts 与 evidence。",
        },
        "facts_to_check": [
            {
                "fact": fact,
                "item": B001_FACT_ITEM.get(fact, "通用"),
                "reading": B001_FACT_TEXT.get(fact)
                or FACT_TEXT.get(fact, "该规则读取的抽取器事实键：%s。" % fact),
            }
            for fact in entry["facts"]
        ],
        "evidence_requirements": [
            {"material_role": "package_photos", "requirement": "型号与材料编号同标签；标签在外包装上，或附签与包装的连接关系可见。"},
            {"material_role": "tag_photos", "requirement": "附签字段与“附签—包装”连接关系缺一不可，单独附签照片不能支撑 pass。"},
            {"material_role": "certificate_pages", "requirement": "首页含材料编号、覆盖型号、有效起始日、有效截止日四个字段。"},
            {
                "material_role": "evidence_bbox",
                "requirement": "每条结论定位到 material_id + page_index + bbox；不可读字段保留遮挡行 bbox。",
                "reason_codes": [item["code"] for item in codes],
            },
        ],
        "normalization": NORMALIZATION + [
            "包装尺寸只读申报值 package_longest_edge_mm；%s 版的附签阈值是 %d mm（小于该值可用附签）。"
            % (version, thresholds["tag_allowed_below_mm"]),
            "作废材料排除：清楚标注“作废”的旧标签/旧文件不作为有效证据，也不能单独满足要求。",
        ],
        "decision_order": [
            "适用性：market=Q 且 category=桌面灯 且 power_mode=可充电；任一不成立 → not_applicable；任一未知 → ambiguous（applicability_unknown）。",
            "第 5 项冲突优先：同一包装多个未作废标签编号不同（material_number_conflict）、两份未作废同号证明有效期不同（certificate_validity_conflict）、载体判断冲突（carrier_conflict）→ ambiguous。",
            "作废排除：作废标签/文件保留可见证据但不参与 pass 判定（void_mark）。",
            "第 1 项字段与格式：型号归一化后与 declared_model 比较；材料编号 QLAB- + 6 位数字；缺失 reject、不可读 ambiguous、非法 reject。",
            "第 2 项载体与阈值：%s 版 %d mm 以下可用附签，否则必须在外包装；附签必须可见连接关系；尺寸只读申报值。"
            % (version, thresholds["tag_allowed_below_mm"]),
            "第 3 项证明文件：四字段齐全；编号与包装/附签一致；覆盖型号逐项列出且包含申报型号。",
            "第 4 项有效期：起 ≤ 止，审核基准日落在闭区间内；非法日期 reject、不可读 ambiguous。",
            "确证不满足优先：任一明确违规（字段缺失、编号非法、型号不一致、越界）先判 reject，不因其它项未知而改 ambiguous。",
            "全部满足 → pass（requirements_met）。",
        ],
        "label_conditions": b001_label_conditions(codes),
        "clarifications": [
            {"topic": "不可读与缺失", "text": "完整清晰范围内缺字段判 reject；图像质量导致读不清判 ambiguous。"},
            {"topic": "冲突优先", "text": "重复标签编号冲突、同号文件期限冲突优先判 ambiguous，不从冲突材料中任选一份。"},
            {"topic": "作废材料", "text": "作废旧证据不能独立满足要求，也不能单独用于 pass。"},
            {"topic": "适用性已知为假", "text": "已知条件为假可直接短路为 not_applicable；只有未知才 ambiguous。"},
            {"topic": "证据不足", "text": "适用性未知、必要信息读不清、附签连接不确定时按证据不足处理。"},
            {"topic": "尺寸只读申报值", "text": "包装最长边只读 package_longest_edge_mm，不从照片测量；两版阈值分别为 100 mm 与 80 mm。"},
            {"topic": "证明文件未提交", "text": "第 3、4 项要求关联证明文件；未提交时按不符合要求处理，不判 not_applicable。"},
        ],
    }
    return {
        "template_only": False,
        "rule_id": "B001",
        "rule_version": version,
        "source_quotes": quotes,
        "sop": sop,
        "build_policy": build_policy(rule, "BASE", "基础规则", {
            "fixture_focus": "六项要求 × 缺失/不可读/冲突/作废/附签",
            "public_gate": "公开集 B001 单元逐例一致；tools/check_b001_team.py 6/6。",
            "promotion": "B001 %s 进入正式产物的前提：六项单测 + 公开集 + 全量回归同时通过。" % version,
        }),
        "artifact": {
            "version": version,
            "source_hash": digest(rule["rule_text"]),
            "dependencies": ["team_a.py:%s" % entry["handler"], "config/team.json"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-dir", type=pathlib.Path)
    parser.add_argument("--out", type=pathlib.Path, default=OUT_DIR)
    args = parser.parse_args()
    official = (args.official_dir or official_dir()).resolve()
    rules_path = official / "01_规则包" / "进阶规则60条.jsonl"
    if not rules_path.is_file():
        parser.error("找不到规则包：%s（设置 O2_OFFICIAL_DIR 或传 --official-dir）" % rules_path)
    rules = {row["rule_id"]: row for row in read_jsonl(rules_path)}
    extracted = sop_codes.extract()
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    source_dir = official / "01_规则包"
    # Rule texts are vendored next to the SOPs so the checker can verify
    # "source_quotes 是原文子串" even where the official package is absent (CI).
    texts = []
    for rule_id in sorted(rules):
        texts.append({
            "rule_id": rule_id,
            "rule_version": rules[rule_id].get("rule_version", "3.0"),
            "rule_text": rules[rule_id]["rule_text"],
            "sha256": digest(rules[rule_id]["rule_text"]),
            "source": "01_规则包/进阶规则60条.jsonl",
        })
    for version in ("3.0", "3.1"):
        base = read_json(source_dir / ("基础规则B001_%s.json" % version))
        texts.append({
            "rule_id": "B001",
            "rule_version": version,
            "rule_text": base["rule_text"],
            "sha256": digest(base["rule_text"]),
            "source": "01_规则包/基础规则B001_%s.json" % version,
        })
    written = []
    for rule_id in sorted(extracted):
        entry = extracted[rule_id]
        if rule_id == "B001":
            for version in ("3.0", "3.1"):
                rule = read_json(source_dir / ("基础规则B001_%s.json" % version))
                document = b001_sop(rule, entry, version)
                path = out_dir / ("B001_%s.json" % version)
                path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written.append(path.name)
            continue
        rule = rules.get(rule_id)
        if rule is None:
            continue
        family, family_name = family_of(rule_id)
        document = generic_sop(rule, entry, family, family_name)
        path = out_dir / ("%s_3.0.json" % rule_id)
        path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(path.name)
    (out_dir / "rule_texts.json").write_text(
        json.dumps({"rules": texts}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # Keep a copy of the official blank template so the key lists stay checkable
    # offline (CI has no O2_OFFICIAL_DIR).
    template = read_json(official / "02_协议与评分" / "SOP与建设policy空模板.json")
    (out_dir / "template.json").write_text(
        json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # The manifest describes the directory, not this branch's handler set, so SOPs
    # generated on sibling branches can be merged without regenerating everything.
    files = sorted(path.name for path in out_dir.glob("*_*.json")
                   if path.name not in ("index.json", "rule_texts.json"))
    index = {
        "count": len(files),
        "rules": len(set(name.split("_")[0] for name in files)),
        "files": files,
    }
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("written %d SOP files (+%d rule texts) -> %s" % (len(written), len(texts), out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
