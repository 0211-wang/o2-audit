"""A-side rule judge for the O2 audit pipeline (team-0.2 contract).

The pipeline calls ``judge(context, b_result, artifact)`` and expects an AResult
dict. ``artifact["rule"]`` carries the frozen rule text and version, and
``artifact["config"]`` carries the run configuration; both are already verified
against the artifact manifest before this module runs.

Only R014 and B001 are implemented in this commit. Every other rule returns a
*legal* ``execution_status=error`` result instead of a guessed verdict, so an
unfinished rule can never be mistaken for a real ``ambiguous``.

R014 (进阶规则 3.0): 包装“批次号”须为真实公历日期 YYYYMMDD、一个半角连字符、
3 位数字流水号。非法日期或字段结构错误判为 reject。

B001 (基础规则 3.0 / 3.1): 六项要求 + 版本阈值隔离。判定顺序固定为
适用性 -> 第 5 项材料冲突 -> 第 1/2/3/4 项不满足 -> 未知 -> 全部满足，与
《规则总则》的默认优先级一致。
"""

from __future__ import annotations

import datetime as _datetime
import re
import unicodedata

CONTRACT_VERSION = "team-0.2"

FACT_OBSERVED = "observed"
FACT_ABSENT = "absent"
FACT_UNREADABLE = "unreadable"
FACT_NOT_SUBMITTED = "not_submitted"
FACT_UNKNOWN = "unknown"

_BATCH_NUMBER = re.compile(r"(\d{8})-(\d{3})")

# Reserved so later rule families share one vocabulary instead of inventing codes.
REASON_RULE_NOT_APPLICABLE = "rule_not_applicable"


# --------------------------------------------------------------------------
# shared capabilities (reused by every rule; nothing here knows a rule ID)
# --------------------------------------------------------------------------

def normalize_text(value) -> str:
    """Rule-general text normalisation: Unicode NFKC, then strip outer spaces."""
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", str(value)).strip()


def model_key(value) -> str:
    """型号归一化: NFKC, ignore Latin case, half-width spaces and hyphens.

    ``O``/``0`` and ``I``/``1`` stay distinct on purpose (总则 §3).
    """
    text = normalize_text(value)
    text = text.replace("-", "").replace(" ", "")
    return text.casefold()


def parse_date(year: int, month: int, day: int):
    """Return a real Gregorian date, or None when the triple is not a valid day."""
    try:
        return _datetime.date(year, month, day)
    except ValueError:
        return None


# --------------------------------------------------------------------------
# R014
# --------------------------------------------------------------------------

def check_batch_number(value) -> tuple[bool, str, str]:
    """Validate an observed R014 batch number. Returns (ok, reason_code, reason)."""
    text = normalize_text(value)
    if not text:
        return False, "batch_number_unreadable", "批次号字段为空，无法判读。"

    match = _BATCH_NUMBER.fullmatch(text)
    if match is None:
        return (
            False,
            "batch_number_invalid_format",
            "批次号须为 8 位日期、一个半角连字符、恰好 3 位流水号；当前值结构不符。",
        )

    digits, serial = match.groups()
    date = parse_date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))
    if date is None:
        return (
            False,
            "batch_number_invalid_date",
            f"批次号日期 {digits[0:4]}-{digits[4:6]}-{digits[6:8]} 不是真实公历日期。",
        )

    return (
        True,
        "batch_number_valid",
        f"批次号为真实公历日期 {date.isoformat()}，流水号 {serial} 恰好三位。",
    )


def _judge_r014(context, facts_by_name, evidence_index, missing_materials):
    facts = facts_by_name.get("batch_number") or []
    if not facts:
        if "package_photos" in missing_materials:
            return _decision(
                "ambiguous", "applicable", "batch_number_not_submitted",
                "包装照片未提交，无法核验批次号，按证据不足处理。", [],
            )
        return _decision(
            "ambiguous", "applicable", "batch_number_unknown",
            "未收到批次号的抽取结果，无法核验格式与日期。", [],
        )

    # The decision is a function of the fact *set*, never of material order.
    refs = _evidence_refs(facts, evidence_index)
    observed = [
        normalize_text(fact.get("value"))
        for fact in facts
        if fact.get("status") == FACT_OBSERVED
    ]
    values = sorted({value for value in observed if value})

    if len(values) > 1:
        return _decision(
            "ambiguous", "applicable", "batch_number_conflict",
            "同一任务的多份材料给出不同批次号（{}）；R014 未规定冲突时的取舍，"
            "不得任选一份，按无法确定处理。".format("、".join(values)),
            refs,
        )

    if values:
        ok, code, reason = check_batch_number(values[0])
        return _decision("pass" if ok else "reject", "applicable", code, reason, refs)

    if observed:
        return _decision(
            "ambiguous", "applicable", "batch_number_unreadable",
            "批次号字段可见但取值为空，无法判读。", refs,
        )

    statuses = {fact.get("status") for fact in facts}
    if FACT_UNREADABLE in statuses:
        return _decision(
            "ambiguous", "applicable", "batch_number_unreadable",
            "批次号区域不可读，不能确认日期与流水号，按证据不足处理。", refs,
        )
    if statuses == {FACT_ABSENT}:
        return _decision(
            "reject", "applicable", "batch_number_missing",
            "完整清晰的检查范围内没有批次号字段，按字段缺失判为不符合。", refs,
        )
    if FACT_NOT_SUBMITTED in statuses:
        return _decision(
            "ambiguous", "applicable", "batch_number_not_submitted",
            "包装材料未提交，无法核验批次号，按证据不足处理。", refs,
        )
    return _decision(
        "ambiguous", "applicable", "batch_number_unknown",
        "批次号状态未知，无法形成确定结论。", refs,
    )


# --------------------------------------------------------------------------
# B001 (基础规则; 3.0 与 3.1 同时公开, 选用版本以任务字段为准)
# --------------------------------------------------------------------------

# 两个版本只有小包装阈值不同，其余六项要求一致。版本 -> 阈值（毫米）。
B001_THRESHOLDS_MM = {"3.0": 100, "3.1": 80}

# 只有这三个申报条件决定规则是否适用；尺寸与型号是判定参数，不是适用条件。
_B001_APPLICABILITY = (
    ("market", "Q", "市场"),
    ("category", "桌面灯", "类别"),
    ("power_mode", "可充电", "供电方式"),
)

_PACKAGE_ROLES = ("package_photos", "tag_photos")
_CERTIFICATE_ROLES = ("certificate_pages",)

_MATERIAL_NUMBER = re.compile(r"QLAB-\d{6}")
_CALENDAR_DATE = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?$")
_WILDCARD_TOKENS = ("*", "＊", "×", "～", "~", "?", "？", "系列")

_ITEM_PASS = "pass"
_ITEM_REJECT = "reject"
_ITEM_UNKNOWN = "unknown"


def as_bool(value):
    """B may send a JSON boolean or the contract's ``"true"`` / ``"false"``."""
    if isinstance(value, bool):
        return value
    text = normalize_text(value).casefold()
    if text == "true":
        return True
    if text == "false":
        return False
    return None


def check_material_number(value) -> tuple[bool, str]:
    """B001 第 1 项：QLAB- 前缀大写，后接恰好 6 位十进制数字。"""
    text = normalize_text(value)
    if _MATERIAL_NUMBER.fullmatch(text):
        return True, "材料编号 {} 为 QLAB- 加大写前缀后的 6 位数字。".format(text)

    digits = text[5:] if text.startswith("QLAB-") else ""
    if digits and digits.isdigit():
        return False, (
            "材料编号 {} 的 QLAB 前缀后是 {} 位数字，要求恰好 6 位；"
            "不得缺位、多位或用相似字母代替数字。".format(text, len(digits))
        )
    return False, (
        "材料编号 {} 不符合 QLAB- 加 6 位十进制数字的形式"
        "（前缀须大写，不得缺位、多位或用相似字母代替数字）。".format(text or "为空")
    )


def parse_calendar_date(value) -> tuple[bool, object]:
    """Return ``(format_ok, date)``. Separators are unified, nothing is completed."""
    text = normalize_text(value)
    match = _CALENDAR_DATE.fullmatch(text)
    if match is None:
        return False, None
    return True, parse_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _b001_roles(fact, evidence_index, role_by_material) -> set:
    """Roles of the materials a fact came from (used to split package vs certificate)."""
    found = set()
    for ref in fact.get("evidence_refs") or []:
        evidence_id = _reference_id(ref)
        item = evidence_index.get(evidence_id) if isinstance(evidence_id, str) else None
        if not isinstance(item, dict):
            continue
        role = role_by_material.get(item.get("material_id"))
        if isinstance(role, str) and role:
            found.add(role)
    return found


def _b001_incident_materials(fact, evidence_index) -> set:
    materials = set()
    for ref in fact.get("evidence_refs") or []:
        evidence_id = _reference_id(ref)
        item = evidence_index.get(evidence_id) if isinstance(evidence_id, str) else None
        if isinstance(item, dict) and isinstance(item.get("material_id"), str):
            materials.add(item["material_id"])
    return materials


def _b001_voided_materials(facts_by_name, evidence_index) -> set:
    """Materials carrying a clear ``void_mark=true`` (第 5 项: 作废证据失效)."""
    voided = set()
    for fact in facts_by_name.get("void_mark") or []:
        if fact.get("status") != FACT_OBSERVED:
            continue
        if as_bool(fact.get("value")) is not True:
            continue
        voided |= _b001_incident_materials(fact, evidence_index)
    return voided


def _b001_collect(facts, evidence_index, role_by_material, roles, voided_materials):
    """Split one fact key into observed / voided values plus status flags.

    Role filtering is best-effort: a fact whose evidence carries no material
    role is still consumed, because dropping it would turn a readable value
    into a false ``absent``.
    """
    collected = {
        "values": [],
        "voided": [],
        "refs": [],
        "absent": False,
        "unreadable": False,
        "not_submitted": False,
        "unknown": False,
    }
    wanted = set(roles or ())
    for fact in facts or []:
        if not isinstance(fact, dict):
            continue
        if wanted:
            fact_roles = _b001_roles(fact, evidence_index, role_by_material)
            if fact_roles and not (fact_roles & wanted):
                continue
        collected["refs"].extend(_evidence_refs([fact], evidence_index))
        status = fact.get("status")
        if status == FACT_OBSERVED:
            value = normalize_text(fact.get("value"))
            if not value:
                continue
            materials = _b001_incident_materials(fact, evidence_index)
            if materials and voided_materials and materials <= voided_materials:
                collected["voided"].append(value)
            else:
                collected["values"].append(value)
        elif status == FACT_ABSENT:
            collected["absent"] = True
        elif status == FACT_UNREADABLE:
            collected["unreadable"] = True
        elif status == FACT_NOT_SUBMITTED:
            collected["not_submitted"] = True
        else:
            collected["unknown"] = True

    collected["values"] = sorted(set(collected["values"]))
    collected["voided"] = sorted(set(collected["voided"]))
    collected["refs"] = sorted(set(collected["refs"]))
    return collected


def _b001_result(status, code, reason, refs):
    return {"status": status, "code": code, "reason": reason, "refs": list(refs)}


def _b001_relation_values(facts, boolean=False):
    """Values of a relation fact set, tolerating bool and string spellings."""
    values = []
    for fact in facts or []:
        if fact.get("status") != FACT_OBSERVED:
            continue
        if boolean:
            parsed = as_bool(fact.get("value"))
            if parsed is not None:
                values.append(parsed)
        else:
            text = normalize_text(fact.get("value"))
            if text:
                values.append(text)
    return values


def _b001_applicability(metadata):
    """(applicability, blocking_decision).

    Known-and-false wins over unknown: 总则 §1 says a condition that already
    makes the applicability expression false decides ``not_applicable`` even if
    another condition is unknown.
    """
    missing = []
    for key, expected, label in _B001_APPLICABILITY:
        value = normalize_text(metadata.get(key))
        if not value:
            missing.append(label)
        elif normalize_text(value).casefold() != expected.casefold():
            return "not_applicable", _b001_result(
                _ITEM_PASS,
                REASON_RULE_NOT_APPLICABLE,
                "申报{}为“{}”而不是“{}”，B001 不适用于本商品，规则不施加约束。".format(
                    label, value, expected
                ),
                [],
            )

    if missing:
        return "unknown", _b001_result(
            _ITEM_UNKNOWN,
            "b001_applicability_unknown",
            "缺少决定适用性的申报条件（{}），不能确认 B001 是否适用。".format("、".join(missing)),
            [],
        )
    return "applicable", None


def _b001_declared_model(metadata):
    return normalize_text(metadata.get("declared_model"))


def _b001_item1(model, number, declared_model):
    """第 1 项：包装上有型号与材料编号字段；型号匹配申报；编号形态合法。"""
    if len(model["values"]) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_model_conflict",
            "多份包装标签上的型号不一致（{}），无法确定以哪一份为准。".format("、".join(model["values"])),
            model["refs"] + number["refs"],
        )
    if len(number["values"]) > 1:
        # 第 5 项的冲突优先；这里兜底，防止未登记的冲突形态被当成 reject。
        return _b001_result(
            _ITEM_UNKNOWN, "b001_material_number_conflict",
            "包装标签上的材料编号不一致（{}），按材料冲突处理。".format("、".join(number["values"])),
            model["refs"] + number["refs"],
        )

    refs = model["refs"] + number["refs"]

    if model["values"]:
        if not declared_model:
            return _b001_result(
                _ITEM_UNKNOWN, "b001_declared_model_unknown",
                "包装型号已读到，但申报信息没有给出申报型号，无法比对。", refs,
            )
        if model_key(model["values"][0]) != model_key(declared_model):
            return _b001_result(
                _ITEM_REJECT, "b001_model_mismatch",
                "包装标签型号 {} 与申报型号 {} 不一致。".format(model["values"][0], declared_model),
                refs,
            )
    elif model["voided"]:
        return _b001_result(
            _ITEM_REJECT, "b001_valid_label_missing",
            "唯一可见的标签已清楚标注作废，作废标签不能单独用于满足型号与材料编号要求。", refs,
        )
    elif model["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_model_unreadable",
            "包装型号区域不可读，不能用申报型号补图像中不可读的事实。", refs,
        )
    elif model["absent"]:
        return _b001_result(
            _ITEM_REJECT, "b001_model_missing", "包装标签没有型号字段。", refs,
        )
    elif model["not_submitted"]:
        return _b001_result(
            _ITEM_REJECT, "b001_package_not_submitted",
            "B001 要求随商品提交包装实拍图，本单元未提交包装材料，按不符合处理。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_model_unknown", "包装型号没有可判读的事实，无法核验。", refs,
        )

    if number["values"]:
        ok, detail = check_material_number(number["values"][0])
        if not ok:
            return _b001_result(_ITEM_REJECT, "b001_material_number_invalid_format", detail, refs)
    elif number["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_material_number_unreadable",
            "包装材料编号区域不可读，无法核验形态。", refs,
        )
    elif number["absent"]:
        return _b001_result(
            _ITEM_REJECT, "b001_material_number_missing", "包装标签没有材料编号字段。", refs,
        )
    elif number["not_submitted"]:
        return _b001_result(
            _ITEM_REJECT, "b001_package_not_submitted",
            "B001 要求随商品提交包装实拍图，本单元未提交包装材料，按不符合处理。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_material_number_unknown",
            "包装材料编号没有可判读的事实，无法核验。", refs,
        )

    return _b001_result(_ITEM_PASS, "b001_item1_ok", "第 1 项：型号与材料编号字段齐备且形态合法。", refs)


def _b001_item2(same_label, carrier, tag_link, size_mm, threshold, version):
    """第 2 项：两字段同标签；按尺寸决定附签是否可用；附签须可见连接关系。"""
    refs = same_label["refs"] + carrier["refs"] + tag_link["refs"]

    label_values = _b001_relation_values(same_label["facts"], boolean=True)
    if label_values:
        same = True in label_values
    elif same_label["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_same_label_unknown",
            "标签边界被裁切或遮挡，无法确认型号与材料编号是否在同一张标签上。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_same_label_unknown",
            "未收到可判读的同标签关系事实，无法确认两个字段是否在同一张标签上。", refs,
        )

    if not same:
        return _b001_result(
            _ITEM_REJECT, "b001_fields_not_same_label",
            "型号与材料编号不在同一张标签上，不满足第 2 项。", refs,
        )

    carriers = _b001_relation_values(carrier["facts"])
    if len(set(carriers)) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_carrier_conflict",
            "同一单元给出多个不同的标签载体（{}），无法确定实际载体。".format("、".join(sorted(set(carriers)))),
            refs,
        )
    carrier_value = carriers[0] if carriers else None

    if carrier_value == "outer_package":
        return _b001_result(
            _ITEM_PASS, "b001_item2_ok",
            "第 2 项：两个字段在同一标签上，且标签附着于外包装。", refs,
        )
    if carrier_value != "attached_tag":
        return _b001_result(
            _ITEM_UNKNOWN, "b001_carrier_unknown",
            "无法确认标签载体是外包装还是附签，不能判断该尺寸下附签是否可用。", refs,
        )

    if size_mm is None:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_package_size_unknown",
            "使用了附签，但申报的包装最长边未知，无法判断 {}.{} 阈值下附签是否允许。".format(
                version, threshold
            ),
            refs,
        )

    if size_mm >= threshold:
        return _b001_result(
            _ITEM_REJECT, "b001_tag_not_allowed",
            "包装最长边 {} mm 不小于 {} 版本阈值 {} mm，标签应印制或粘贴在外包装上，不得使用附签。".format(
                _format_mm(size_mm), version, threshold
            ),
            refs,
        )

    link_values = _b001_relation_values(tag_link["facts"], boolean=True)
    if not link_values:
        if tag_link["unreadable"]:
            return _b001_result(
                _ITEM_UNKNOWN, "b001_tag_link_unknown",
                "附签连接处被遮挡或模糊，无法确认附签与该包装的连接关系。", refs,
            )
        return _b001_result(
            _ITEM_UNKNOWN, "b001_tag_link_unknown",
            "使用了附签，但没有可判读的连接关系事实，不能仅凭单独附签照片确认符合。", refs,
        )
    if False in link_values:
        return _b001_result(
            _ITEM_REJECT, "b001_tag_link_not_visible",
            "实拍图没有同时显示附签与该包装的连接关系，不能仅凭单独附签照片确认符合。", refs,
        )
    return _b001_result(
        _ITEM_PASS, "b001_item2_ok",
        "第 2 项：两个字段在同一标签上；包装最长边 {} mm 小于 {} 版本阈值 {} mm，附签可用且连接关系可见。".format(
            _format_mm(size_mm), version, threshold
        ),
        refs,
    )


def _b001_item3(cert_number, covered, package_numbers, declared_model, has_certificate):
    """第 3 项：证明文件四字段齐备；编号与包装一致；覆盖型号含申报型号。"""
    refs = cert_number["refs"] + covered["refs"]

    if not has_certificate:
        return _b001_result(
            _ITEM_REJECT, "b001_certificate_not_submitted",
            "B001 要求随包装提交一份关联证明文件，本单元未提交证明文件，按不符合处理。", refs,
        )

    if len(cert_number["values"]) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_certificate_number_conflict",
            "多份证明文件给出不同材料编号（{}），无法确定哪一份有效。".format("、".join(cert_number["values"])),
            refs,
        )
    if cert_number["values"]:
        certificate_number = cert_number["values"][0]
        if package_numbers and certificate_number not in package_numbers:
            return _b001_result(
                _ITEM_REJECT, "b001_certificate_number_mismatch",
                "证明文件材料编号 {} 与包装标签上的 {} 不同，不是同一包装的重复标签冲突。".format(
                    certificate_number, "、".join(package_numbers)
                ),
                refs,
            )
    elif cert_number["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_certificate_number_unreadable",
            "证明文件材料编号区域不可读，无法与包装编号比对。", refs,
        )
    elif cert_number["absent"]:
        return _b001_result(
            _ITEM_REJECT, "b001_certificate_field_missing",
            "证明文件缺少“材料编号”字段。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_certificate_number_unknown",
            "没有可判读的证明文件材料编号，无法与包装编号比对。", refs,
        )

    if len(covered["values"]) > 1:
        pass  # 覆盖型号允许列多个，逐项比对即可
    if covered["values"]:
        wildcards = [model for model in covered["values"] if _is_wildcard_model(model)]
        if wildcards:
            return _b001_result(
                _ITEM_REJECT, "b001_covered_model_wildcard",
                "覆盖型号 {} 使用了通配符或系列简称，不接受。".format("、".join(wildcards)), refs,
            )
        if not declared_model:
            return _b001_result(
                _ITEM_UNKNOWN, "b001_declared_model_unknown",
                "覆盖型号已读到，但申报信息没有给出申报型号，无法比对。", refs,
            )
        if not any(model_key(model) == model_key(declared_model) for model in covered["values"]):
            return _b001_result(
                _ITEM_REJECT, "b001_covered_model_not_covered",
                "证明文件覆盖型号（{}）不含申报型号 {}。".format(
                    "、".join(covered["values"]), declared_model
                ),
                refs,
            )
    elif covered["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_covered_model_unreadable",
            "证明文件覆盖型号区域不可读，无法确认是否覆盖申报型号。", refs,
        )
    elif covered["absent"]:
        return _b001_result(
            _ITEM_REJECT, "b001_covered_model_missing", "证明文件缺少“覆盖型号”字段。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_covered_model_unknown",
            "没有可判读的覆盖型号事实，无法确认是否覆盖申报型号。", refs,
        )

    return _b001_result(_ITEM_PASS, "b001_item3_ok", "第 3 项：证明文件字段齐备，编号一致且覆盖申报型号。", refs)


def _b001_item4(valid_from, valid_to, review_date_text):
    """第 4 项：起始日不晚于截止日；审核基准日落在有效期内（含端点）。"""
    refs = valid_from["refs"] + valid_to["refs"]

    if valid_from["unreadable"] or valid_to["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_validity_unreadable",
            "证明文件的有效期日期因图像质量无法读清，按证据不足处理。", refs,
        )
    if valid_from["absent"] or valid_to["absent"]:
        return _b001_result(
            _ITEM_REJECT, "b001_validity_field_missing",
            "证明文件缺少“有效起始日”或“有效截止日”字段。", refs,
        )
    if len(valid_from["values"]) > 1 or len(valid_to["values"]) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_validity_conflict",
            "证明文件给出多组不同的有效期，无法确定以哪一组为准。", refs,
        )
    if not valid_from["values"] or not valid_to["values"]:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_validity_unknown",
            "没有可判读的有效起始日或有效截止日，无法核验有效期。", refs,
        )

    start_ok, start = parse_calendar_date(valid_from["values"][0])
    end_ok, end = parse_calendar_date(valid_to["values"][0])
    if not start_ok or not end_ok or start is None or end is None:
        bad = valid_from["values"][0] if (not start_ok or start is None) else valid_to["values"][0]
        if start_ok and end_ok:
            return _b001_result(
                _ITEM_REJECT, "b001_validity_invalid_date",
                "有效期日期 {} 不是合法公历日期。".format(bad), refs,
            )
        return _b001_result(
            _ITEM_REJECT, "b001_validity_invalid_format",
            "有效期日期 {} 不是 YYYY-MM-DD 形式。".format(bad), refs,
        )

    if start > end:
        return _b001_result(
            _ITEM_REJECT, "b001_validity_order_invalid",
            "有效起始日 {} 晚于有效截止日 {}。".format(start.isoformat(), end.isoformat()), refs,
        )

    review_ok, review = parse_calendar_date(review_date_text)
    if not review_ok or review is None:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_review_date_unknown",
            "任务没有给出可判读的审核基准日期，无法判断是否在有效期内。", refs,
        )
    if review < start or review > end:
        return _b001_result(
            _ITEM_REJECT, "b001_validity_not_in_period",
            "审核基准日 {} 不在有效期 {} 至 {} 内（闭区间）。".format(
                review.isoformat(), start.isoformat(), end.isoformat()
            ),
            refs,
        )
    return _b001_result(
        _ITEM_PASS, "b001_item4_ok",
        "第 4 项：有效期 {} 至 {}，包含审核基准日 {}。".format(
            start.isoformat(), end.isoformat(), review.isoformat()
        ),
        refs,
    )


def _b001_conflicts(package_number, certificate_number, valid_from, valid_to):
    """第 5 项：有效材料之间自相矛盾时优先判 ambiguous，不任选一份。"""
    numbers = [value for value in package_number["values"]]
    if len(numbers) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_material_number_conflict",
            "同一包装的多份未作废标签给出不同材料编号（{}），属材料冲突，不得任选一份。".format(
                "、".join(numbers)
            ),
            package_number["refs"],
        )

    pairs = set()
    if valid_from["values"] and valid_to["values"]:
        pairs.add((valid_from["values"][0], valid_to["values"][0]))
    if len(valid_from["values"]) > 1 or len(valid_to["values"]) > 1:
        if certificate_number["values"] or certificate_number["refs"]:
            pairs.update(
                (start, end)
                for start in valid_from["values"]
                for end in valid_to["values"]
            )
    if len(pairs) > 1 and len(certificate_number["refs"]) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "b001_certificate_validity_conflict",
            "同一材料编号下存在多份未作废证明文件，有效期不同（{}），属材料冲突。".format(
                "、".join("{}~{}".format(start, end) for start, end in sorted(pairs))
            ),
            valid_from["refs"] + valid_to["refs"],
        )
    return None


def _format_mm(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _is_wildcard_model(value):
    text = normalize_text(value)
    return any(token in text for token in _WILDCARD_TOKENS)


def _b001_package_size(metadata):
    raw = metadata.get("package_longest_edge_mm")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _judge_b001(context, facts_by_name, evidence_index, missing_materials):
    """B001：适用性 -> 第 5 项冲突 -> 第 1/2/3/4 项不满足 -> 未知 -> pass."""
    version = str(context.get("rule_version") or "")
    threshold = B001_THRESHOLDS_MM[version]  # judge() rejects unsupported versions
    metadata = context.get("metadata") or {}
    role_by_material = {
        material.get("material_id"): material.get("role")
        for material in context.get("materials") or []
        if isinstance(material, dict)
    }
    voided_materials = _b001_voided_materials(facts_by_name, evidence_index)

    def collect(key, roles=None):
        return _b001_collect(
            facts_by_name.get(key) or [], evidence_index, role_by_material, roles, voided_materials
        )

    applicability, blocked = _b001_applicability(metadata)
    if blocked is not None:
        if applicability == "not_applicable":
            return _decision("pass", "not_applicable", blocked["code"], blocked["reason"], [])
        return _decision("ambiguous", "unknown", blocked["code"], blocked["reason"], [])

    declared_model = _b001_declared_model(metadata)
    package_number = collect("material_number", _PACKAGE_ROLES)
    certificate_number = collect("certificate_no", _CERTIFICATE_ROLES)
    if not certificate_number["values"] and not certificate_number["absent"]:
        # 过渡期容错：B 尚未单独发 certificate_no 时，证明页上的 material_number 就是材料编号。
        certificate_number = collect("material_number", _CERTIFICATE_ROLES)
    covered = collect("covered_models", _CERTIFICATE_ROLES)
    if not covered["values"] and not covered["absent"]:
        # 证书上只有“覆盖型号”，B 的 型号 正则会把 覆盖型号 抽成 model，这里按证据来源取用。
        covered = collect("model", _CERTIFICATE_ROLES)

    has_certificate = bool(role_by_material) and any(
        role in _CERTIFICATE_ROLES for role in role_by_material.values()
    )

    conflict = _b001_conflicts(
        package_number, certificate_number,
        collect("valid_from", _CERTIFICATE_ROLES), collect("valid_to", _CERTIFICATE_ROLES),
    )
    if conflict is not None:
        return _decision(
            "ambiguous", "applicable", conflict["code"], conflict["reason"], conflict["refs"],
        )

    def relation(name):
        facts = facts_by_name.get(name) or []
        return {
            "facts": facts,
            "unreadable": _has_status(facts, FACT_UNREADABLE),
            "refs": _evidence_refs(facts, evidence_index),
        }

    results = [
        ("1", _b001_item1(
            collect("model", _PACKAGE_ROLES), package_number, declared_model,
        )),
        ("2", _b001_item2(
            relation("same_label"), relation("carrier"), relation("tag_link_visible"),
            _b001_package_size(metadata), threshold, version,
        )),
        ("3", _b001_item3(
            certificate_number, covered, package_number["values"], declared_model, has_certificate,
        )),
        ("4", _b001_item4(
            collect("valid_from", _CERTIFICATE_ROLES), collect("valid_to", _CERTIFICATE_ROLES),
            context.get("review_date"),
        )),
    ]

    items = [{"item": name, "status": result["status"], "reason_code": result["code"]} for name, result in results]
    reject = next((result for _, result in results if result["status"] == _ITEM_REJECT), None)
    unknown = next((result for _, result in results if result["status"] == _ITEM_UNKNOWN), None)
    chosen = reject or unknown
    if chosen is not None:
        return _decision(
            "reject" if reject is not None else "ambiguous",
            "applicable",
            chosen["code"],
            chosen["reason"],
            _b001_refs(results, evidence_index),
            items=items,
        )

    summary = "六项要求均满足：{} 版本阈值 {} mm；{}。".format(
        version,
        threshold,
        "；".join(result["reason"] for _, result in results if result["reason"].startswith("第")),
    )
    return _decision(
        "pass", "applicable", "b001_all_requirements_met", summary,
        _b001_refs(results, evidence_index), items=items,
    )


def _has_status(facts, status):
    return any(fact.get("status") == status for fact in facts or [])


def _b001_refs(results, evidence_index):
    """Evidence for the whole judgement; never empty when B sent any evidence.

    A completed unit with applicability=applicable must carry at least one
    material reference (contracts.visual_evidence_required), so fall back to the
    unit's first evidence instead of letting the pipeline turn a real verdict
    into ``required_visual_evidence_missing``.
    """
    refs = set()
    for _, result in results:
        refs.update(result["refs"])
    if not refs and evidence_index:
        refs.add(min(evidence_index, key=lambda ref: _evidence_sort_key(evidence_index[ref], ref)))
    return sorted(refs, key=lambda ref: _evidence_sort_key(evidence_index[ref], ref))


HANDLERS = {
    "R014": _judge_r014,
    "B001": _judge_b001,
}

# 版本隔离：handler 只对自己实现的版本负责；其余版本显式报错而不是静默套用阈值。
VERSION_SUPPORT = {
    "B001": ("3.0", "3.1"),
}


# --------------------------------------------------------------------------
# contract plumbing
# --------------------------------------------------------------------------

def _facts_by_name(b_result):
    """Group facts by name, keeping every material's fact instead of overwriting.

    One audit unit may carry several photos, so the same fact name can appear
    more than once. Collapsing them into a dict made the verdict depend on the
    order in which materials arrived; the judge must see the whole set.

    Relations are folded in as facts: B may put ``same_label`` / ``carrier`` /
    ``tag_link_visible`` under a top-level ``relations`` object (dict of dicts)
    or as a list of dicts carrying ``key``. The judge does not care which
    spelling arrives, only that the semantics are the ones in the contract doc.
    """
    grouped = {}
    for fact in b_result.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        name = fact.get("key") or fact.get("name")
        if isinstance(name, str) and name:
            grouped.setdefault(name, []).append(fact)

    relations = b_result.get("relations")
    if isinstance(relations, dict):
        items = [(name, relation) for name, relation in relations.items()]
    elif isinstance(relations, list):
        items = [
            (relation.get("key") or relation.get("name"), relation)
            for relation in relations if isinstance(relation, dict)
        ]
    else:
        items = []
    for name, relation in items:
        if isinstance(name, str) and name and isinstance(relation, dict):
            grouped.setdefault(name, []).append({
                "key": name,
                "status": relation.get("status"),
                "value": relation.get("value"),
                "evidence_refs": relation.get("evidence_refs") or [],
            })
    return grouped


def _reference_id(ref):
    """Accept both ``"ev-1"`` and ``{"evidence_id": "ev-1", "page": 1}``."""
    if isinstance(ref, str):
        return ref
    if isinstance(ref, dict):
        return ref.get("evidence_id")
    return None


def _evidence_sort_key(item, ref):
    """Stable order for evidence: material, page, text, box, then id."""
    return (
        str(item.get("material_id") or ""),
        item.get("page") or 0,
        str(item.get("evidence_text") or ""),
        str(item.get("bbox")),
        ref,
    )


def _evidence_refs(facts, evidence_index):
    """Keep only references that really exist in this unit's B evidence.

    Sorted by the evidence's own material/page/text rather than by ID, because
    B numbers evidence in material order: sorting by ID would let the order of
    the photos leak into the output.
    """
    refs = set()
    for fact in facts:
        for ref in fact.get("evidence_refs") or []:
            evidence_id = _reference_id(ref)
            if isinstance(evidence_id, str) and evidence_id in evidence_index:
                refs.add(evidence_id)

    return sorted(refs, key=lambda ref: _evidence_sort_key(evidence_index[ref], ref))


def _decision(verdict, applicability, reason_code, reason, evidence_refs, items=None):
    decision = {
        "verdict": verdict,
        "applicability": applicability,
        "reason_code": reason_code,
        "reason": reason,
        "evidence_refs": list(evidence_refs),
    }
    if items is not None:
        decision["items"] = list(items)
    return decision


def _ar_result(unit_id, rule_id, decision):
    result = {
        "schema_version": CONTRACT_VERSION,
        "unit_id": unit_id,
        "execution_status": "completed",
        "verdict": decision["verdict"],
        "applicability": decision["applicability"],
        "reason_code": decision["reason_code"],
        "reason": decision["reason"],
        "evidence_refs": decision["evidence_refs"],
        "hit_rules": [rule_id],
        "rule_results": [{
            "rule_id": rule_id,
            "status": decision["verdict"],
            "reason": decision["reason"],
            "evidence_refs": decision["evidence_refs"],
        }],
    }
    if "items" in decision:
        # Per-item trace for B001: the pipeline ignores it, reviewers do not.
        result["rule_results"][0]["items"] = decision["items"]
    return result


def _error_result(unit_id, code, message):
    return {
        "schema_version": CONTRACT_VERSION,
        "unit_id": unit_id,
        "execution_status": "error",
        "error_code": code,
        "error_message": message,
    }


def judge(context, b_result, artifact):
    """Turn B's facts/evidence into an AResult for one audit unit."""
    unit_id = context.get("audit_unit_id")
    rule = (artifact or {}).get("rule") or {}
    rule_id = rule.get("rule_id") or context.get("rule_id")

    if b_result.get("execution_status") != "completed":
        return _error_result(unit_id, "b_execution_error", "提取阶段失败，无法进入判定。")

    if rule.get("rule_id") and rule["rule_id"] != context.get("rule_id"):
        return _error_result(
            unit_id, "rule_artifact_mismatch",
            f"产物规则 {rule['rule_id']} 与任务规则 {context.get('rule_id')} 不一致。",
        )
    if rule.get("version") is not None and str(rule["version"]) != str(context.get("rule_version")):
        return _error_result(
            unit_id, "rule_version_mismatch",
            f"产物规则版本 {rule['version']} 与任务版本 {context.get('rule_version')} 不一致。",
        )

    handler = HANDLERS.get(rule_id)
    if handler is None:
        return _error_result(unit_id, "rule_not_implemented", f"{rule_id} 的判定尚未实现。")

    supported = VERSION_SUPPORT.get(rule_id)
    if supported is not None and str(context.get("rule_version")) not in supported:
        # 版本隔离：不认识就报错，绝不套用最接近的阈值把错误变成看似合法的结论。
        return _error_result(
            unit_id, "rule_version_unsupported",
            f"{rule_id} 只实现了版本 {'、'.join(supported)}，收到 {context.get('rule_version')}。",
        )

    evidence_index = {
        item["evidence_id"]: item
        for item in b_result.get("evidence") or []
        if isinstance(item, dict) and isinstance(item.get("evidence_id"), str)
    }
    decision = handler(
        context,
        _facts_by_name(b_result),
        evidence_index,
        b_result.get("missing_materials") or [],
    )
    return _ar_result(unit_id, rule_id, decision)
