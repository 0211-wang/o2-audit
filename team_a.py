"""A-side rule judge for the O2 audit pipeline (team-0.2 contract).

The pipeline calls ``judge(context, b_result, artifact)`` and expects an AResult
dict. ``artifact["rule"]`` carries the frozen rule text and version, and
``artifact["config"]`` carries the run configuration; both are already verified
against the artifact manifest before this module runs.

Implemented rules: B001 (3.0 / 3.1), R001–R060 (3.0). Every other
rule returns a *legal* ``execution_status=error`` result instead of a guessed
verdict, so an unfinished rule can never be mistaken for a real ``ambiguous``.

B001 (基础规则 3.0 / 3.1): 六项要求 + 版本阈值隔离。判定顺序固定为
适用性 -> 第 5 项材料冲突 -> 第 1/2/3/4 项不满足 -> 未知 -> 全部满足，与
《规则总则》的默认优先级一致。

R014 (进阶规则 3.0): 包装“批次号”须为真实公历日期 YYYYMMDD、一个半角连字符、
3 位数字流水号。非法日期或字段结构错误判为 reject。

R013–R018 (F03 字段完整性与格式) 与 R037–R042 (F07 参数与数值关系) 只依赖
单个或两个字段的取值，共用 ``_field``（先看 B 的类型化事实，再退回证据原文的
“字段：值”）与 ``_field_block``（缺失 / 不可读 / 冲突的统一出口）。字段缺失按
reject、不可读按 ambiguous，与《规则口径补充说明》“不可读不等于缺失”一致。

R001–R012 (F01 证据完整性与 F02 商品身份) 依赖“这次到底拍到了什么”，因此除
``_field`` 外还会读任务元数据（``required_faces``、``certificate_total_pages``、
``target_field``、``declared_model``、``declared_components``、``declared_quantity``）
与逐材料上下文（``material_context`` 的 ``face_id`` / ``source_type`` /
``is_standard_front_view``），并用 ``_read_material_field`` 把一次读取限定在同一份
材料内。公开集对完全不可读的字段行只保留一个裸 ``{MASK}``（连“字段：”都丢掉），
所以 ``_split_field_segments`` 把裸掩码当作独立片段，``_field`` 在目标字段标签
缺失而存在裸掩码时判为不可读而不是缺失。

R043–R048 (F08 证明文件结构与时效) 只对 ``certificate_pages`` 材料取值：新增的
``_certificate_field`` 先按材料（= 源页）分别读取，再在材料之间合并，避免把包装
标签上的“材料编号”误当证明文件编号，也避免把证明页的编号与包装编号判成冲突。
R043 只在最小 ``page_index``（首页）上找编号；R048 只有在任务给出
``withdrawal_date`` 时才适用，并先核对“撤回日不早于签发日”，再比较审核基准日。

R049–R054 (F09 跨材料关系核验) 按侧取数：包装侧只读 ``package_photos`` /
``tag_photos``，证明侧只读 ``certificate_pages``，申报侧只读 metadata，然后显式
比较三方。规则原文把“确证不一致”列为违规，所以两方已读出不同值时优先 reject，
只有缺一方或读不清时才 ambiguous。R050（组件表）与 R052（型号—规格表）暂时没有
类型化键，先按“组件 → 型号”“型号 → 规格”的行文本解析；矩阵式组件表如果只输出
行列标签、配对被黑点遮挡，则判 ambiguous 而不是猜一个排列。B 的新矩阵输出
``component_model_pair``（每格一条 ``组件ID=型号``、斜纹格 unreadable）直接消费。

R031–R036 (F06 警示与说明内容) 从包装/说明材料的 OCR 行文本恢复整句警示，B
没有为这些句子发类型化键。文本有两个视图：compacted 去掉全部空白（“仅供练习
使用”允许字符间换行），spaced 把空白压成一个空格（“Keep dry”的英文精确比较要
保留词间空格与大小写）。作废/矛盾/缺否定词等“确证违规”优先 reject；警示区域
存在不可读行时才降为 ambiguous。

R025–R030 (F05 图形标志) 是唯一一段不看文字、直接看图判定的规则。B 的抽取只给
行文本，所以本模块用 ``team_a_graphics`` 在材料图片上做连通域分析，识别空心圆、
三角点标、圆/方图标对、彩色圆点、星形与标志高度；pipeline 在 context 里注入
``_material_root`` 让判定器能打开 ``relative_path``。A 自己量出来的标志以
``evidence_items``（自带 bbox 与 fact）随结果返回，pipeline 校验后并入官方
evidence，保证结论可回查。图画不出来、图里没有该类标志时，按“前提不成立”
给 not_applicable，而不是硬判违规。

R019–R024 (F04 标签位置与载体) 判的是“字段印在哪里”，因此只读三样东西：材料
上下文（``material_context`` 的 ``face_id`` / ``is_standard_front_view``）、材料
角色、证据框的归一化坐标（``bbox``）。R021“同一张标签”先用对象层（``object_id``
-> ``objects[].kind``）再退回 B 的 ``same_label`` 事实，两者都没有时判 ambiguous：
公开集的标签边界不在证据里，仅凭两个字段框的坐标无法区分“同一张标签”和“两张
相邻标签”。R022 的 80 mm 门槛只读申报尺寸，不从照片估计；R023 的开封切线只读
任务元数据（``opening_cut_lines`` / ``opening_edges``），切线穿过字段框判 reject，
穿过空白边缘可以接受。

R055–R060 (F10 适用条件与规则边界) 判的是“规则本身是否约束、约束到什么程度”，
所以先读任务申报（``category`` / ``power_mode`` / ``declared_quantity`` /
``production_date`` / ``declared_color_name`` / ``is_practice_box``）决定适用性，
再读证据。R055 / R056 的“充电前阅读说明”“内含物清单”和 R059 的“空心圆”都是
整行特征，只判有无，因此用 ``_feature_on`` 而不是 ``_field``（后者把两份材料的
不同措辞当成冲突）。R060 的“较小”在规则与附件里都没有定义，只有“型号在外包装”
这一条路径可以确证，附签路径一律 ambiguous；载体用 ``_carrier_value`` 读 B 的
``carrier`` 事实或 ``label_on_carrier`` 关系，读不到时也不猜。
"""

from __future__ import annotations

import datetime as _datetime
import os
import re
import unicodedata
import urllib.parse

try:  # 图形标志检测（F05）是可选的：缺 Pillow 时规则降级为证据不足。
    import team_a_graphics
except Exception:  # pragma: no cover - 只在依赖缺失的环境触发
    team_a_graphics = None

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


def _judge_r014(context, view, evidence_index, artifact):
    facts_by_name = view["facts"]
    missing_materials = view["missing_materials"]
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


def _b001_voided_objects(facts_by_name) -> set:
    """Label objects carrying a clear ``void_mark=true`` (第 5 项: 作废证据失效).

    作废只对「标注作废的那张标签」生效：同一张实拍图上并排贴着一张有效新标签和
    一张作废旧标签时，按 material 作废会把整页的证据一起作废，导致误判 reject。
    """
    voided = set()
    for fact in facts_by_name.get("void_mark") or []:
        if fact.get("status") != FACT_OBSERVED:
            continue
        if as_bool(fact.get("value")) is not True:
            continue
        object_id = fact.get("object_id")
        if isinstance(object_id, str) and object_id:
            voided.add(object_id)
    return voided


def _b001_collect(
    facts, evidence_index, role_by_material, roles, voided_materials, voided_objects=None,
):
    """Split one fact key into observed / voided values plus status flags.

    Role filtering is best-effort: a fact whose evidence carries no material
    role is still consumed, because dropping it would turn a readable value
    into a false ``absent``.

    Voiding is object-scoped whenever B tells us which label the fact belongs to
    (``object_id``); the page-level ``material`` rule is only a legacy fallback
    for outputs that predate the v1.1 objects.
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
            object_id = fact.get("object_id")
            if isinstance(object_id, str) and object_id:
                is_voided = object_id in (voided_objects or ())
            else:
                materials = _b001_incident_materials(fact, evidence_index)
                is_voided = bool(
                    materials and voided_materials and materials <= voided_materials
                )
            if is_voided:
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
            "applicability_unknown",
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
            _ITEM_UNKNOWN, "model_conflict",
            "多份包装标签上的型号不一致（{}），无法确定以哪一份为准。".format("、".join(model["values"])),
            model["refs"] + number["refs"],
        )
    if len(number["values"]) > 1:
        # 第 5 项的冲突优先；这里兜底，防止未登记的冲突形态被当成 reject。
        return _b001_result(
            _ITEM_UNKNOWN, "material_number_conflict",
            "包装标签上的材料编号不一致（{}），按材料冲突处理。".format("、".join(number["values"])),
            model["refs"] + number["refs"],
        )

    refs = model["refs"] + number["refs"]

    model_result = None
    if model["values"]:
        if not declared_model:
            model_result = _b001_result(
                _ITEM_UNKNOWN, "declared_model_unknown",
                "包装型号已读到，但申报信息没有给出申报型号，无法比对。", refs,
            )
        elif model_key(model["values"][0]) != model_key(declared_model):
            model_result = _b001_result(
                _ITEM_REJECT, "model_mismatch",
                "包装标签型号 {} 与申报型号 {} 不一致。".format(model["values"][0], declared_model),
                refs,
            )
    elif model["voided"]:
        model_result = _b001_result(
            _ITEM_REJECT, "valid_label_missing",
            "唯一可见的标签已清楚标注作废，作废标签不能单独用于满足型号与材料编号要求。", refs,
        )
    elif model["unreadable"]:
        model_result = _b001_result(
            _ITEM_UNKNOWN, "model_unreadable",
            "包装型号区域不可读，不能用申报型号补图像中不可读的事实。", refs,
        )
    elif model["absent"]:
        model_result = _b001_result(
            _ITEM_REJECT, "model_missing", "包装标签没有型号字段。", refs,
        )
    elif model["not_submitted"]:
        model_result = _b001_result(
            _ITEM_REJECT, "package_not_submitted",
            "B001 要求随商品提交包装实拍图，本单元未提交包装材料，按不符合处理。", refs,
        )
    else:
        model_result = _b001_result(
            _ITEM_UNKNOWN, "model_unknown", "包装型号没有可判读的事实，无法核验。", refs,
        )

    number_result = None
    if number["values"]:
        ok, detail = check_material_number(number["values"][0])
        if not ok:
            number_result = _b001_result(_ITEM_REJECT, "material_number_invalid", detail, refs)
    elif number["unreadable"]:
        number_result = _b001_result(
            _ITEM_UNKNOWN, "material_number_unreadable",
            "包装材料编号区域不可读，无法核验形态。", refs,
        )
    elif number["absent"]:
        number_result = _b001_result(
            _ITEM_REJECT, "material_number_missing", "包装标签没有材料编号字段。", refs,
        )
    elif number["not_submitted"]:
        number_result = _b001_result(
            _ITEM_REJECT, "package_not_submitted",
            "B001 要求随商品提交包装实拍图，本单元未提交包装材料，按不符合处理。", refs,
        )
    else:
        number_result = _b001_result(
            _ITEM_UNKNOWN, "material_number_unknown",
            "包装材料编号没有可判读的事实，无法核验。", refs,
        )

    # 总则：已经确认的不满足项优先，另一字段的「未知」不得把 reject 改成 ambiguous。
    # 例如型号被遮挡（unknown）但材料编号已确认形态非法（reject）时，结论必须是 reject。
    for result in (model_result, number_result):
        if result is not None and result["status"] == _ITEM_REJECT:
            return result
    for result in (model_result, number_result):
        if result is not None and result["status"] == _ITEM_UNKNOWN:
            return result

    return _b001_result(_ITEM_PASS, "item1_ok", "第 1 项：型号与材料编号字段齐备且形态合法。", refs)


def _b001_item2(same_label, carrier, tag_link, size_mm, threshold, version):
    """第 2 项：两字段同标签；按尺寸决定附签是否可用；附签须可见连接关系。"""
    refs = same_label["refs"] + carrier["refs"] + tag_link["refs"]

    label_values = _b001_relation_values(same_label["facts"], boolean=True)
    if label_values:
        same = True in label_values
    elif same_label["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "same_label_unknown",
            "标签边界被裁切或遮挡，无法确认型号与材料编号是否在同一张标签上。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "same_label_unknown",
            "未收到可判读的同标签关系事实，无法确认两个字段是否在同一张标签上。", refs,
        )

    if not same:
        return _b001_result(
            _ITEM_REJECT, "fields_on_separate_labels",
            "型号与材料编号不在同一张标签上，不满足第 2 项。", refs,
        )

    carriers = _b001_relation_values(carrier["facts"])
    if len(set(carriers)) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "carrier_conflict",
            "同一单元给出多个不同的标签载体（{}），无法确定实际载体。".format("、".join(sorted(set(carriers)))),
            refs,
        )
    carrier_value = carriers[0] if carriers else None

    if carrier_value == "outer_package":
        return _b001_result(
            _ITEM_PASS, "item2_ok",
            "第 2 项：两个字段在同一标签上，且标签附着于外包装。", refs,
        )
    if carrier_value != "attached_tag":
        return _b001_result(
            _ITEM_UNKNOWN, "carrier_unknown",
            "无法确认标签载体是外包装还是附签，不能判断该尺寸下附签是否可用。", refs,
        )

    if size_mm is None:
        return _b001_result(
            _ITEM_UNKNOWN, "package_size_unknown",
            "使用了附签，但申报的包装最长边未知，无法判断 {}.{} 阈值下附签是否允许。".format(
                version, threshold
            ),
            refs,
        )

    if size_mm >= threshold:
        return _b001_result(
            _ITEM_REJECT, "tag_not_allowed",
            "包装最长边 {} mm 不小于 {} 版本阈值 {} mm，标签应印制或粘贴在外包装上，不得使用附签。".format(
                _format_mm(size_mm), version, threshold
            ),
            refs,
        )

    link_values = _b001_relation_values(tag_link["facts"], boolean=True)
    if not link_values:
        if tag_link["unreadable"]:
            return _b001_result(
                _ITEM_UNKNOWN, "tag_connection_unknown",
                "附签连接处被遮挡或模糊，无法确认附签与该包装的连接关系。", refs,
            )
        return _b001_result(
            _ITEM_UNKNOWN, "tag_connection_unknown",
            "使用了附签，但没有可判读的连接关系事实，不能仅凭单独附签照片确认符合。", refs,
        )
    if False in link_values:
        return _b001_result(
            _ITEM_REJECT, "tag_connection_not_visible",
            "实拍图没有同时显示附签与该包装的连接关系，不能仅凭单独附签照片确认符合。", refs,
        )
    return _b001_result(
        _ITEM_PASS, "item2_ok",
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
            _ITEM_REJECT, "certificate_not_submitted",
            "B001 要求随包装提交一份关联证明文件，本单元未提交证明文件，按不符合处理。", refs,
        )

    if len(cert_number["values"]) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "certificate_number_conflict",
            "多份证明文件给出不同材料编号（{}），无法确定哪一份有效。".format("、".join(cert_number["values"])),
            refs,
        )
    if cert_number["values"]:
        certificate_number = cert_number["values"][0]
        if package_numbers and certificate_number not in package_numbers:
            return _b001_result(
                _ITEM_REJECT, "certificate_number_mismatch",
                "证明文件材料编号 {} 与包装标签上的 {} 不同，不是同一包装的重复标签冲突。".format(
                    certificate_number, "、".join(package_numbers)
                ),
                refs,
            )
    elif cert_number["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "certificate_number_unreadable",
            "证明文件材料编号区域不可读，无法与包装编号比对。", refs,
        )
    elif cert_number["absent"]:
        return _b001_result(
            _ITEM_REJECT, "certificate_field_missing",
            "证明文件缺少“材料编号”字段。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "certificate_number_unknown",
            "没有可判读的证明文件材料编号，无法与包装编号比对。", refs,
        )

    if len(covered["values"]) > 1:
        pass  # 覆盖型号允许列多个，逐项比对即可
    if covered["values"]:
        wildcards = [model for model in covered["values"] if _is_wildcard_model(model)]
        if wildcards:
            return _b001_result(
                _ITEM_REJECT, "covered_model_wildcard",
                "覆盖型号 {} 使用了通配符或系列简称，不接受。".format("、".join(wildcards)), refs,
            )
        if not declared_model:
            return _b001_result(
                _ITEM_UNKNOWN, "declared_model_unknown",
                "覆盖型号已读到，但申报信息没有给出申报型号，无法比对。", refs,
            )
        if not any(model_key(model) == model_key(declared_model) for model in covered["values"]):
            return _b001_result(
                _ITEM_REJECT, "covered_model_not_covered",
                "证明文件覆盖型号（{}）不含申报型号 {}。".format(
                    "、".join(covered["values"]), declared_model
                ),
                refs,
            )
    elif covered["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "covered_model_unreadable",
            "证明文件覆盖型号区域不可读，无法确认是否覆盖申报型号。", refs,
        )
    elif covered["absent"]:
        return _b001_result(
            _ITEM_REJECT, "covered_model_missing", "证明文件缺少“覆盖型号”字段。", refs,
        )
    else:
        return _b001_result(
            _ITEM_UNKNOWN, "covered_model_unknown",
            "没有可判读的覆盖型号事实，无法确认是否覆盖申报型号。", refs,
        )

    return _b001_result(_ITEM_PASS, "item3_ok", "第 3 项：证明文件字段齐备，编号一致且覆盖申报型号。", refs)


def _b001_item4(valid_from, valid_to, review_date_text):
    """第 4 项：起始日不晚于截止日；审核基准日落在有效期内（含端点）。"""
    refs = valid_from["refs"] + valid_to["refs"]

    if valid_from["unreadable"] or valid_to["unreadable"]:
        return _b001_result(
            _ITEM_UNKNOWN, "validity_unreadable",
            "证明文件的有效期日期因图像质量无法读清，按证据不足处理。", refs,
        )
    if valid_from["absent"] or valid_to["absent"]:
        return _b001_result(
            _ITEM_REJECT, "validity_field_missing",
            "证明文件缺少“有效起始日”或“有效截止日”字段。", refs,
        )
    if len(valid_from["values"]) > 1 or len(valid_to["values"]) > 1:
        return _b001_result(
            _ITEM_UNKNOWN, "validity_conflict",
            "证明文件给出多组不同的有效期，无法确定以哪一组为准。", refs,
        )
    if not valid_from["values"] or not valid_to["values"]:
        return _b001_result(
            _ITEM_UNKNOWN, "validity_unknown",
            "没有可判读的有效起始日或有效截止日，无法核验有效期。", refs,
        )

    start_ok, start = parse_calendar_date(valid_from["values"][0])
    end_ok, end = parse_calendar_date(valid_to["values"][0])
    if not start_ok or not end_ok or start is None or end is None:
        bad = valid_from["values"][0] if (not start_ok or start is None) else valid_to["values"][0]
        if start_ok and end_ok:
            return _b001_result(
                _ITEM_REJECT, "validity_invalid_date",
                "有效期日期 {} 不是合法公历日期。".format(bad), refs,
            )
        return _b001_result(
            _ITEM_REJECT, "validity_invalid_format",
            "有效期日期 {} 不是 YYYY-MM-DD 形式。".format(bad), refs,
        )

    if start > end:
        return _b001_result(
            _ITEM_REJECT, "validity_order_invalid",
            "有效起始日 {} 晚于有效截止日 {}。".format(start.isoformat(), end.isoformat()), refs,
        )

    review_ok, review = parse_calendar_date(review_date_text)
    if not review_ok or review is None:
        return _b001_result(
            _ITEM_UNKNOWN, "review_date_unknown",
            "任务没有给出可判读的审核基准日期，无法判断是否在有效期内。", refs,
        )
    if review < start or review > end:
        return _b001_result(
            _ITEM_REJECT, "validity_not_in_period",
            "审核基准日 {} 不在有效期 {} 至 {} 内（闭区间）。".format(
                review.isoformat(), start.isoformat(), end.isoformat()
            ),
            refs,
        )
    return _b001_result(
        _ITEM_PASS, "item4_ok",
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
            _ITEM_UNKNOWN, "material_number_conflict",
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
            _ITEM_UNKNOWN, "certificate_validity_conflict",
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


def _b001_thresholds(artifact, version):
    """Threshold in mm: the product config wins, then the published defaults.

    B001 的版本差异只有阈值，所以阈值必须是可配置的产物数据（``config.rules.B001``
    ），而不是写死在代码里的字典；字典只作为未配置时的公开默认值。
    """
    config = (artifact or {}).get("config")
    candidates = []
    if isinstance(config, dict):
        rules = config.get("rules")
        if isinstance(rules, dict):
            rule = rules.get("B001")
            if isinstance(rule, dict):
                candidates.append(rule.get("thresholds_mm"))
        candidates.append(config.get("thresholds_mm"))

    for table in candidates:
        if not isinstance(table, dict):
            continue
        raw = table.get(version)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return B001_THRESHOLDS_MM[version]  # judge() rejects unsupported versions


def _b001_merge_collect(collections):
    """Union of several ``_b001_collect`` results (one per label object)."""
    merged = {
        "values": [], "voided": [], "refs": [],
        "absent": False, "unreadable": False, "not_submitted": False, "unknown": False,
    }
    for collected in collections:
        merged["values"].extend(collected["values"])
        merged["voided"].extend(collected["voided"])
        merged["refs"].extend(collected["refs"])
        for flag in ("absent", "unreadable", "not_submitted", "unknown"):
            merged[flag] = merged[flag] or collected[flag]
    merged["values"] = sorted(set(merged["values"]))
    merged["voided"] = sorted(set(merged["voided"]))
    merged["refs"] = sorted(set(merged["refs"]))
    return merged


def _b001_has_signal(collected):
    """True when a collection carries any readable status, not just emptiness."""
    return bool(
        collected["values"] or collected["voided"] or collected["absent"]
        or collected["unreadable"] or collected["not_submitted"] or collected["unknown"]
    )


def _b001_label_state(view, facts_by_name, evidence_index, voided_materials, voided_objects=None):
    """Cluster package-side facts per label object and read the v1.1 relations.

    第 1/2 项判断的是「同一张标签上有型号与材料编号」，所以必须按 B 给出的
    ``object_id`` 聚合；只看 key 会把两张各写一半的标签误判成满足。

    Returns ``None`` when B's output carries no ``objects[]``, so the earlier
    fact-only contract keeps working unchanged.
    """
    objects = view.get("objects") or {}
    if not objects:
        return None

    facts_by_object = {}
    for facts in facts_by_name.values():
        for fact in facts or []:
            if not isinstance(fact, dict):
                continue
            object_id = fact.get("object_id")
            if isinstance(object_id, str) and object_id:
                facts_by_object.setdefault(object_id, []).append(fact)

    def facts_on(object_id, key):
        return [
            fact for fact in facts_by_object.get(object_id, [])
            if (fact.get("key") or fact.get("name")) == key
        ]

    def collect_on(object_id, key):
        return _b001_collect(
            facts_on(object_id, key), evidence_index, {}, None,
            voided_materials, voided_objects,
        )

    labels = []
    for object_id, kind in sorted(objects.items()):
        if kind != "label":
            continue
        label_facts = facts_by_object.get(object_id, [])
        labels.append({
            "object_id": object_id,
            "model": collect_on(object_id, "model"),
            "number": collect_on(object_id, "material_number"),
            "voided": any(
                fact.get("status") == FACT_OBSERVED and as_bool(fact.get("value")) is True
                for fact in facts_on(object_id, "void_mark")
            ),
            "refs": _evidence_refs(label_facts, evidence_index),
        })

    if not labels:
        return None

    def relations_of(kind, from_object_id=None):
        found = []
        for relation in view.get("relations") or []:
            if not isinstance(relation, dict) or relation.get("kind") != kind:
                continue
            if from_object_id is not None and relation.get("from_object_id") != from_object_id:
                continue
            if relation.get("status") != FACT_OBSERVED:
                continue
            found.append(relation)
        return found

    active = [label for label in labels if not label["voided"]]
    complete = [
        label for label in active
        if label["model"]["values"] and label["number"]["values"]
    ]

    state = {"labels": labels, "active": active, "chosen": None, "same_label": None}
    if complete:
        state["same_label"] = True
        state["chosen"] = complete[0]
    elif active and any(label["model"]["values"] for label in active) \
            and any(label["number"]["values"] for label in active):
        # 型号与材料编号分别落在不同标签上：第 2 项不满足。
        state["same_label"] = False
        state["chosen"] = active[0]
    elif active:
        state["chosen"] = active[0]
    else:
        state["chosen"] = labels[0]

    chosen = state["chosen"]
    carrier_kinds = []
    tag_object = None
    if chosen is not None:
        for relation in relations_of("label_on_carrier", chosen["object_id"]):
            target = relation.get("to_object_id")
            target_kind = objects.get(target) if isinstance(target, str) else None
            if target_kind == "tag":
                carrier_kinds.append("attached_tag")
                tag_object = target
            elif target_kind == "package":
                carrier_kinds.append("outer_package")

    state["carrier"] = None
    state["carrier_conflict"] = len(set(carrier_kinds)) > 1
    if carrier_kinds and not state["carrier_conflict"]:
        state["carrier"] = carrier_kinds[0]

    state["link"] = None
    if state["carrier"] == "attached_tag" and isinstance(tag_object, str):
        for relation in view.get("relations") or []:
            if not isinstance(relation, dict):
                continue
            if relation.get("kind") != "tag_attached_to_package":
                continue
            if relation.get("from_object_id") != tag_object:
                continue
            status = relation.get("status")
            if status == FACT_OBSERVED:
                state["link"] = True
            elif status == FACT_ABSENT:
                state["link"] = False
            break
    return state


def _b001_state_relations(state):
    """Synthesize the three relation fact sets from the v1.1 objects/relations."""
    if state is None:
        return None

    def fact(value):
        return {"key": "", "status": FACT_OBSERVED, "value": value, "evidence_refs": []}

    same = [] if state["same_label"] is None else [fact(state["same_label"])]
    carrier = []
    if state.get("carrier_conflict"):
        carrier = [fact("outer_package"), fact("attached_tag")]
    elif state.get("carrier"):
        carrier = [fact(state["carrier"])]
    link = [] if state.get("link") is None else [fact(state["link"])]
    return {"same_label": same, "carrier": carrier, "tag_link_visible": link}


def _judge_b001(context, view, evidence_index, artifact):
    """B001：适用性 -> 第 5 项冲突 -> 第 1/2/3/4 项不满足 -> 未知 -> pass."""
    version = str(context.get("rule_version") or "")
    threshold = _b001_thresholds(artifact, version)
    facts_by_name = view["facts"]
    metadata = context.get("metadata") or {}
    role_by_material = {
        material.get("material_id"): material.get("role")
        for material in context.get("materials") or []
        if isinstance(material, dict)
    }
    voided_materials = _b001_voided_materials(facts_by_name, evidence_index)
    voided_objects = _b001_voided_objects(facts_by_name)

    def collect(key, roles=None):
        return _b001_collect(
            facts_by_name.get(key) or [], evidence_index, role_by_material, roles,
            voided_materials, voided_objects,
        )

    applicability, blocked = _b001_applicability(metadata)
    if blocked is not None:
        if applicability == "not_applicable":
            return _decision("pass", "not_applicable", blocked["code"], blocked["reason"], [])
        return _decision("ambiguous", "unknown", blocked["code"], blocked["reason"], [])

    declared_model = _b001_declared_model(metadata)

    # 包装侧：v1.1 按标签对象聚合（第 1/2 项要求「同一张标签」），旧格式回落到按 key 收集。
    state = _b001_label_state(
        view, facts_by_name, evidence_index, voided_materials, voided_objects,
    )
    chosen_object = None
    if state is not None:
        # 作废标签不能参与「同一张标签」的比较：只合并有效标签；全都作废时才回看
        # 作废值，让第 1 项给出 valid_label_missing。
        usable = state["active"] or state["labels"]
        package_model = _b001_merge_collect(label["model"] for label in usable)
        package_number = _b001_merge_collect(label["number"] for label in usable)
        chosen = state.get("chosen") or {}
        if isinstance(chosen.get("object_id"), str):
            chosen_object = chosen["object_id"]
        if not _b001_has_signal(package_model):
            package_model = collect("model", _PACKAGE_ROLES)
        if not _b001_has_signal(package_number):
            package_number = collect("material_number", _PACKAGE_ROLES)
    else:
        package_model = collect("model", _PACKAGE_ROLES)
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

    state_relations = _b001_state_relations(state)
    state_refs = []
    if state is not None:
        for label in state["labels"]:
            state_refs.extend(label["refs"])

    def relation(name):
        # 取信规则（与 B 的约定，见 docs/team_a_b001.md §5.2）：
        #   1. 同一标签对象上的事实 > 全单元事实：B 的 carrier / same_label /
        #      tag_link_visible 是对某个标签的直接观测，多标签页面上另一张标签的
        #      事实不能替当前标签作答；
        #   2. B 的事实 > v1.1 relations 的端点推断：relations 只说明标签附着在
        #      什么 kind 的对象上，粒度更粗，作为事实缺失时的兜底；
        #   3. 两者都没有时才交给第 2 项判 unknown。
        all_facts = facts_by_name.get(name) or []
        scoped = [
            fact for fact in all_facts
            if chosen_object is not None and fact.get("object_id") == chosen_object
        ]
        candidates = scoped or all_facts
        observed = [
            fact for fact in candidates
            if fact.get("status") in (FACT_OBSERVED, FACT_UNREADABLE)
        ]
        if observed or state_relations is None:
            facts = candidates
            refs = _evidence_refs(facts, evidence_index)
        else:
            facts = state_relations.get(name) or []
            refs = sorted(set(state_refs))
        return {
            "facts": facts,
            "unreadable": _has_status(facts, FACT_UNREADABLE),
            "refs": refs or sorted(set(state_refs)),
        }

    results = [
        ("1", _b001_item1(package_model, package_number, declared_model)),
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
        "pass", "applicable", "requirements_met", summary,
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


# --------------------------------------------------------------------------
# F03 字段完整性与格式 / F07 参数与数值关系（R013–R018、R037–R042）
#
# 这一族没有“多材料关系”，判定只依赖一个或两个字段的取值。共用三件事：
#   1. `_field`：先看 B 的类型化事实，没有再退回 B 的证据原文逐行解析“字段：值”；
#   2. `_field_block`：字段缺失 / 不可读 / 冲突时统一按总则给 ambiguous 或 reject；
#   3. `_measure` / `_parse_range`：把带单位的数值解析成同一基准单位再比较。
# --------------------------------------------------------------------------

_FIELD_LINE = re.compile(r"^\s*(?P<label>[^：:]{1,15})\s*[:：]\s*(?P<value>.*)$")
_MASK_VALUE = ("{MASK}", "{mask}", "…", "...", "***")
_MEASURE = re.compile(r"(\d+(?:\.\d+)?)\s*([A-Za-z%]+|毫升|升|克|千克|厘米|毫米)")
_RANGE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:-|–|—|~|～|至)\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+|厘米|毫米)?"
)

_CAPACITY_UNITS = {"ml": "ml", "毫升": "ml", "l": "l", "升": "l"}
_WEIGHT_UNITS = {"g": "g", "克": "g", "kg": "kg", "千克": "kg"}
_LENGTH_UNITS = {"cm": "cm", "厘米": "cm", "mm": "mm", "毫米": "mm"}


def _metadata(context, *keys):
    """Read a declared field from metadata, including the nested common scopes."""
    metadata = context.get("metadata") or {}
    scopes = [metadata]
    for name in ("scenario", "product", "declaration"):
        nested = metadata.get(name)
        if isinstance(nested, dict):
            scopes.append(nested)
    for scope in scopes:
        for key in keys:
            if key in scope:
                value = scope[key]
                if value is None or value == "":
                    continue
                return value
    return None


def _number(value):
    """Parse a declared numeric field; bool is not a number here."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = normalize_text(value)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


_SPLIT_FIELDS = re.compile(r"[；;]")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _split_field_segments(text):
    """Split one OCR text blob into ``字段：值`` segments.

    B sometimes joins several field lines into a single ``evidence_text`` with
    ``；``.  A following piece starts a new segment when it looks like a new
    field line, is a bare ``{MASK}``, or carries CJK text (B emits label-less
    lines such as ``档案244135`` / ``运输记录116015`` / ``练习资料·…`` that
    must not be glued onto the previous field value).  A piece without CJK
    stays glued, so a value that legitimately continues across a semicolon
    (``覆盖型号：EDU-753；EDU-268``) is not truncated.
    """
    segments = []
    for part in _SPLIT_FIELDS.split(text):
        part = part.strip()
        if not part:
            continue
        # A bare ``{MASK}`` stands for a whole unreadable field line, so it is a
        # segment of its own even though it carries no ``字段：`` prefix.
        if segments and _FIELD_LINE.match(part) is None and not _is_bare_mask(part) and not _CJK.search(part):
            segments[-1] = segments[-1] + "；" + part
        else:
            segments.append(part)
    return segments


def _text_lines(evidence_index):
    """B's OCR text lines in a stable order, paired with their evidence id."""
    items = sorted(
        evidence_index.values(),
        key=lambda item: (
            str(item.get("material_id") or ""),
            item.get("page") or 0,
            str(item.get("evidence_text") or ""),
        ),
    )
    lines = []
    for item in items:
        text = item.get("evidence_text")
        if isinstance(text, str) and text.strip():
            for segment in _split_field_segments(text.strip()):
                lines.append((segment, item.get("evidence_id"), item.get("material_id")))
    return lines


def _is_unreadable(value):
    text = normalize_text(value)
    if not text:
        return True
    return any(marker in text for marker in _MASK_VALUE)


def _is_bare_mask(text):
    """A mask that replaces a whole field line, label included.

    The public set renders a completely unreadable field as ``{MASK}`` with no
    ``字段：`` prefix, so the only thing that survives is the mask itself.
    """
    stripped = (text or "").strip()
    if _FIELD_LINE.match(stripped) is not None:
        return False
    return _is_unreadable(stripped)


def _field(view, evidence_index, keys, labels):
    """Resolve one field: typed facts first, then B's evidence text.

    Returns ``{"status", "value", "values", "refs"}`` where status is one of
    observed / conflict / unreadable / absent / not_submitted / unknown.
    """
    facts = []
    for key in keys:
        facts.extend(view["facts"].get(key) or [])

    values = []
    refs = []
    statuses = set()
    for fact in facts:
        status = fact.get("status")
        statuses.add(status)
        refs.extend(fact.get("evidence_refs") or [])
        if status == FACT_OBSERVED:
            value = normalize_text(fact.get("value"))
            if value:
                values.append(value)

    refs = _evidence_refs(facts, evidence_index)
    if values:
        unique = sorted(set(values))
        if len(unique) > 1:
            return {"status": "conflict", "value": None, "values": unique, "refs": refs}
        return {"status": FACT_OBSERVED, "value": unique[0], "values": unique, "refs": refs}

    for status in (FACT_UNREADABLE, FACT_ABSENT, FACT_NOT_SUBMITTED, FACT_UNKNOWN):
        if status in statuses:
            return {"status": status, "value": None, "values": [], "refs": refs}

    # Fallback: the OCR text is evidence too, and B does not tag every field yet.
    # A bare ``{MASK}`` segment means one whole field line is unreadable; if the
    # field we are looking for never appears, the mask most likely hides it.
    bare_mask = None
    for text, evidence_id, _material in _text_lines(evidence_index):
        match = _FIELD_LINE.match(text)
        if match is None:
            if bare_mask is None and _is_unreadable(text):
                bare_mask = evidence_id
            continue
        if normalize_text(match.group("label")) not in labels:
            continue
        value = match.group("value").strip()
        if _is_unreadable(value):
            return {"status": FACT_UNREADABLE, "value": None, "values": [], "refs": [evidence_id]}
        text_value = normalize_text(value)
        return {
            "status": FACT_OBSERVED,
            "value": text_value,
            "values": [text_value],
            "refs": [evidence_id],
        }

    if bare_mask is not None:
        return {"status": FACT_UNREADABLE, "value": None, "values": [], "refs": [bare_mask]}
    return {"status": FACT_ABSENT, "value": None, "values": [], "refs": []}


def _field_block(field, stem, label_cn, *, absent_verdict="reject"):
    """Turn the non-observed statuses into a decision with a per-rule code stem."""
    refs = field["refs"]
    status = field["status"]
    if status == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", stem + "_unreadable",
            f"{label_cn}不可读，不能确认其内容，按证据不足处理。", refs,
        )
    if status == "conflict":
        return _decision(
            "ambiguous", "applicable", stem + "_conflict",
            f"多份材料给出不同的{label_cn}（{'、'.join(field['values'])}），无法确定以哪一份为准。",
            refs,
        )
    if status == FACT_NOT_SUBMITTED:
        return _decision(
            "ambiguous", "applicable", stem + "_unreadable",
            f"承载{label_cn}的材料未提交，无法核验，按证据不足处理。", refs,
        )
    if status == FACT_ABSENT:
        return _decision(
            absent_verdict, "applicable", stem + "_missing",
            f"完整清晰的检查范围内没有{label_cn}，按字段缺失处理。", refs,
        )
    return _decision(
        "ambiguous", "applicable", stem + "_unknown",
        f"{label_cn}的抽取状态未知，无法形成确定结论。", refs,
    )


def _measure(value, units):
    """'750 mL' -> ("ok", 750.0, "ml"); ("unit", n, token) for a wrong unit."""
    text = normalize_text(value)
    match = _MEASURE.search(text)
    if match is None:
        return "bad", None, None
    amount = float(match.group(1))
    token = match.group(2).lower()
    unit = units.get(token)
    if unit is None:
        return "unit", amount, token
    return "ok", amount, unit


def _parse_range(value, units):
    """'60-120 cm' -> ("ok", 60.0, 120.0, "cm"); unit errors are reported."""
    text = normalize_text(value)
    match = _RANGE.search(text)
    if match is None:
        return "bad", None, None, None
    low, high = float(match.group(1)), float(match.group(2))
    token = (match.group(3) or "").lower()
    unit = units.get(token)
    if unit is None:
        return "unit", low, high, token
    return "ok", min(low, high), max(low, high), unit


def _judge_r013(context, view, evidence_index, artifact):
    field = _field(view, evidence_index, ("material_number",), ("材料编号",))
    if field["status"] == FACT_OBSERVED:
        ok, reason = check_material_number(field["value"])
        if ok:
            return _decision("pass", "applicable", "material_number_valid", reason, field["refs"])
        return _decision("reject", "applicable", "material_number_invalid", reason, field["refs"])
    return _field_block(field, "material_number", "材料编号")


def _quantity_value(value):
    """'12 件' -> 12; anything else (一套 / 0 / 1.5 / 12) is not compliant."""
    text = normalize_text(value).replace(" ", "")
    match = re.fullmatch(r"(\d+)件", text)
    if match is None:
        return None
    number = int(match.group(1))
    return number if number > 0 else None


def _judge_r015(context, view, evidence_index, artifact):
    field = _field(view, evidence_index, ("quantity", "package_quantity"), ("件数", "数量"))
    if field["status"] == FACT_OBSERVED:
        number = _quantity_value(field["value"])
        if number is None:
            return _decision(
                "reject", "applicable", "quantity_invalid",
                f"件数“{field['value']}”不是不带小数点的正整数加“件”，不满足本条。",
                field["refs"],
            )
        return _decision(
            "pass", "applicable", "quantity_valid", f"件数为 {number} 件，格式与取值均满足本条。",
            field["refs"],
        )
    return _field_block(field, "quantity", "件数字段")


def _valid_https(value):
    text = normalize_text(value)
    if not text.lower().startswith("https://"):
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.hostname) and " " not in text


def _judge_r016(context, view, evidence_index, artifact):
    field = _field(
        view, evidence_index, ("support_address", "address_url", "support_url"),
        ("支持地址", "支持网址", "网址", "地址"),
    )
    if field["status"] == FACT_OBSERVED:
        if _valid_https(field["value"]):
            return _decision(
                "pass", "applicable", "support_address_valid",
                f"支持地址“{field['value']}”以 https:// 开头且主机名非空。", field["refs"],
            )
        return _decision(
            "reject", "applicable", "support_address_invalid",
            f"支持地址“{field['value']}”不是以 https:// 开头且带非空主机名的地址。", field["refs"],
        )
    return _field_block(field, "support_address", "支持地址")


def _judge_r017(context, view, evidence_index, artifact):
    enable = _field(view, evidence_index, ("enable_date", "enabled_date", "start_date"), ("启用日", "启用日期"))
    deadline = _field(view, evidence_index, ("deadline_date", "end_date"), ("截止日", "截止日期"))

    for field, label_cn in ((enable, "启用日"), (deadline, "截止日")):
        if field["status"] == FACT_UNREADABLE:
            return _field_block(field, "date_range", label_cn + "不可读")
    if enable["status"] != FACT_OBSERVED or deadline["status"] != FACT_OBSERVED:
        refs = enable["refs"] + deadline["refs"]
        missing = [name for name, field in (("启用日", enable), ("截止日", deadline)) if field["status"] != FACT_OBSERVED]
        return _decision(
            "reject", "applicable", "date_range_missing",
            f"标签没有同时给出启用日与截止日（缺 {'、'.join(missing)}），只给出一端不满足本条。",
            refs,
        )

    parsed = {}
    for name, field in (("启用日", enable), ("截止日", deadline)):
        ok, when = parse_calendar_date(field["value"])
        if not ok or when is None:
            return _decision(
                "reject", "applicable", "date_range_invalid",
                f"{name}“{field['value']}”不是合法公历日期。", enable["refs"] + deadline["refs"],
            )
        parsed[name] = when

    if parsed["启用日"] > parsed["截止日"]:
        return _decision(
            "reject", "applicable", "date_range_order_invalid",
            f"启用日 {parsed['启用日'].isoformat()} 晚于截止日 {parsed['截止日'].isoformat()}。",
            enable["refs"] + deadline["refs"],
        )
    return _decision(
        "pass", "applicable", "date_range_valid",
        f"启用日 {parsed['启用日'].isoformat()} 不晚于截止日 {parsed['截止日'].isoformat()}。",
        enable["refs"] + deadline["refs"],
    )


def _judge_r018(context, view, evidence_index, artifact):
    mode = normalize_text(_metadata(context, "language_mode", "package_language"))
    if not mode:
        return _decision(
            "ambiguous", "unknown", "applicability_unknown",
            "任务没有给出 language_mode，无法判断包装是否为双语版，按适用性未知处理。", [],
        )
    if mode not in ("双语", "bilingual", "中英双语"):
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            f"language_mode 为“{mode}”，包装不是双语版，本条不适用。", [],
        )

    chinese = _field(view, evidence_index, ("product_name",), ("产品名称", "品名"))
    english = _field(
        view, evidence_index, ("product_name_en", "product_name_english"),
        ("Product Name", "product name", "英文名称", "产品英文名称"),
    )
    refs = chinese["refs"] + english["refs"]
    for field, label_cn in ((chinese, "产品名称"), (english, "Product Name")):
        if field["status"] == FACT_UNREADABLE:
            return _decision(
                "ambiguous", "applicable", "bilingual_unreadable",
                f"{label_cn}不可读，不能确认双语字段是否成对，按证据不足处理。", refs,
            )
    missing = []
    if chinese["status"] != FACT_OBSERVED:
        missing.append("产品名称")
    if english["status"] != FACT_OBSERVED:
        missing.append("Product Name")
    if missing:
        return _decision(
            "reject", "applicable", "bilingual_field_missing",
            f"双语版包装缺少 {'、'.join(missing)} 字段，双字段未成对。", refs,
        )
    return _decision(
        "pass", "applicable", "bilingual_valid",
        "双语版包装同时提供“产品名称”与“Product Name”，两者均非空。", refs,
    )


def _judge_r037(context, view, evidence_index, artifact):
    declared = _number(_metadata(context, "declared_capacity_ml", "declared_capacity"))
    if declared is None:
        return _decision(
            "ambiguous", "applicable", "declared_capacity_unknown",
            "任务没有给出可用的 declared_capacity_ml，无法换算比较。", [],
        )
    field = _field(
        view, evidence_index, ("capacity", "package_capacity", "net_content"),
        ("容量", "净含量", "容量净含量"),
    )
    if field["status"] == FACT_OBSERVED:
        status, amount, unit = _measure(field["value"], _CAPACITY_UNITS)
        if status == "bad":
            return _decision(
                "reject", "applicable", "capacity_invalid",
                f"容量“{field['value']}”不是带单位的数值。", field["refs"],
            )
        if status == "unit":
            return _decision(
                "reject", "applicable", "capacity_unit_invalid",
                f"容量单位“{unit}”不在允许的 mL / L 之内。", field["refs"],
            )
        millilitres = amount * 1000 if unit == "l" else amount
        if abs(millilitres - declared) <= 1e-9 * max(1.0, declared):
            return _decision(
                "pass", "applicable", "capacity_valid",
                f"容量 {field['value']} 换算后为 {millilitres:g} mL，与申报 {declared:g} mL 一致。",
                field["refs"],
            )
        return _decision(
            "reject", "applicable", "capacity_mismatch",
            f"容量 {field['value']} 换算后为 {millilitres:g} mL，与申报 {declared:g} mL 不一致，本条不允许额外误差。",
            field["refs"],
        )
    return _field_block(field, "capacity", "容量字段")


def _judge_r038(context, view, evidence_index, artifact):
    net = _field(view, evidence_index, ("net_weight",), ("净重", "净含量重"))
    gross = _field(view, evidence_index, ("gross_weight", "total_weight"), ("总重", "毛重", "总重量"))
    refs = net["refs"] + gross["refs"]

    for field, label_cn in ((net, "净重"), (gross, "总重")):
        if field["status"] == FACT_UNREADABLE:
            return _decision(
                "ambiguous", "applicable", "weight_unreadable",
                f"{label_cn}不可读，不能完成比较，按证据不足处理。", refs,
            )
    if net["status"] != FACT_OBSERVED or gross["status"] != FACT_OBSERVED:
        missing = [name for name, field in (("净重", net), ("总重", gross)) if field["status"] != FACT_OBSERVED]
        return _decision(
            "reject", "applicable", "weight_missing",
            f"包装没有同时给出净重与总重（缺 {'、'.join(missing)}），本条不满足。", refs,
        )

    grams = {}
    for name, field in (("净重", net), ("总重", gross)):
        status, amount, unit = _measure(field["value"], _WEIGHT_UNITS)
        if status == "bad":
            return _decision("reject", "applicable", "weight_invalid", f"{name}“{field['value']}”不是带单位的数值。", refs)
        if status == "unit":
            return _decision(
                "reject", "applicable", "weight_unit_invalid",
                f"{name}单位“{unit}”不在允许的 g / kg 之内。", refs,
            )
        if amount <= 0:
            return _decision("reject", "applicable", "weight_invalid", f"{name}必须为正数，当前为 {amount:g}。", refs)
        grams[name] = amount * 1000 if unit == "kg" else amount

    if grams["净重"] > grams["总重"]:
        return _decision(
            "reject", "applicable", "net_exceeds_gross",
            f"净重 {grams['净重']:g} g 大于总重 {grams['总重']:g} g。", refs,
        )
    return _decision(
        "pass", "applicable", "weights_valid",
        f"净重 {grams['净重']:g} g 不大于总重 {grams['总重']:g} g，且两者均为正数。", refs,
    )


def _judge_r039(context, view, evidence_index, artifact):
    declared = _number(_metadata(context, "declared_height_cm", "declared_height"))
    if declared is None:
        return _decision(
            "ambiguous", "applicable", "declared_height_unknown",
            "任务没有给出可用的 declared_height_cm，无法判断区间是否包含申报值。", [],
        )
    field = _field(
        view, evidence_index,
        ("height_range", "adjustable_height", "height_adjust_range"),
        ("可调高度", "高度区间", "可调范围", "高度范围"),
    )
    if field["status"] == FACT_OBSERVED:
        status, low, high, unit = _parse_range(field["value"], _LENGTH_UNITS)
        if status == "bad":
            return _decision(
                "reject", "applicable", "height_range_invalid",
                f"可调高度“{field['value']}”不是“下限-上限 + 单位”的区间。", field["refs"],
            )
        if status == "unit":
            return _decision(
                "reject", "applicable", "height_range_unit_invalid",
                f"高度单位“{unit}”不在允许的 cm / mm 之内。", field["refs"],
            )
        low_cm, high_cm = (low / 10, high / 10) if unit == "mm" else (low, high)
        if low_cm <= declared <= high_cm:
            return _decision(
                "pass", "applicable", "height_range_valid",
                f"申报高度 {declared:g} cm 落在区间 {low_cm:g}–{high_cm:g} cm 内（端点允许等于）。",
                field["refs"],
            )
        return _decision(
            "reject", "applicable", "height_not_contained",
            f"申报高度 {declared:g} cm 不在区间 {low_cm:g}–{high_cm:g} cm 内。", field["refs"],
        )
    return _field_block(field, "height_range", "可调高度区间")


def _percent_value(value):
    """'30' / '30%' / '30 %' -> 30.0; anything else is not a percentage."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%?", normalize_text(value))
    if match is None:
        return None
    return float(match.group(1))


def _judge_r040(context, view, evidence_index, artifact):
    percentages = []
    refs = []
    unreadable = False
    for key, facts in view["facts"].items():
        if "filler" not in key.lower() and "填充" not in key:
            continue
        for fact in facts:
            refs.extend(_evidence_refs([fact], evidence_index))
            status = fact.get("status")
            if status == FACT_UNREADABLE:
                unreadable = True
            if status != FACT_OBSERVED:
                continue
            amount = _percent_value(fact.get("value"))
            if amount is not None:
                percentages.append(amount)

    if unreadable:
        return _decision(
            "ambiguous", "applicable", "filler_unreadable",
            "至少一类填充物的百分比不可读，不能确认三者之和，按证据不足处理。", refs,
        )
    if len(percentages) < 3:
        return _decision(
            "reject", "applicable", "filler_field_missing",
            f"只读到 {len(percentages)} 类填充物百分比，三类必须齐备且不得把缺失值当作零。", refs,
        )
    out_of_range = [value for value in percentages if value < 0 or value > 100]
    if out_of_range:
        return _decision(
            "reject", "applicable", "filler_out_of_range",
            f"存在不在 0–100 之间的百分比：{'、'.join(f'{value:g}' for value in out_of_range)}。", refs,
        )
    total = sum(percentages)
    if abs(total - 100) > 1e-6:
        return _decision(
            "reject", "applicable", "filler_sum_invalid",
            f"三类填充物百分比合计为 {total:g}%，不等于 100%。", refs,
        )
    return _decision(
        "pass", "applicable", "filler_valid",
        "三类填充物百分比均在 0–100 之间且合计恰好 100%。", refs,
    )


def _face_of(context, material_id):
    metadata = context.get("metadata") or {}
    context_map = metadata.get("material_context") or {}
    entry = context_map.get(material_id) if isinstance(context_map, dict) else None
    if isinstance(entry, dict):
        face = entry.get("face_id")
        if isinstance(face, str) and face:
            return face.lower()
    return None


_WEIGHT_LABELS = ("标称重量", "标称重", "重量")
_R041_FACE_CN = {"front": "正面", "back": "背面"}


def _r041_text_sides(context, evidence_index):
    """Read 标称重量 lines and assign each to the declared front/back face.

    B joins several field lines into one ``evidence_text`` with ``；``, so the
    lines are split first.  The whole-page line repeats the same weight with
    trailing sibling fields glued on (``标称重量：750g；运输记录…``), so values
    are compared by their parsed gram amount, not by the raw string.
    """
    readings = {"front": [], "back": []}
    unreadable = {"front": False, "back": False}
    for text, evidence_id, material_id in _text_lines(evidence_index):
        match = _FIELD_LINE.match(text)
        if match is None:
            continue
        if normalize_text(match.group("label")) not in _WEIGHT_LABELS:
            continue
        face = _face_of(context, material_id)
        if face not in readings:
            continue
        value = match.group("value").strip()
        if _is_unreadable(value):
            unreadable[face] = True
            continue
        status, amount, unit = _measure(value, _WEIGHT_UNITS)
        if status == "ok" and amount > 0:
            grams = amount * 1000 if unit == "kg" else amount
            readings[face].append((round(grams, 6), f"{grams:g}g", evidence_id))
        else:
            readings[face].append((None, normalize_text(value), evidence_id))

    sides = {}
    conflict = False
    for face in ("front", "back"):
        entries = readings[face]
        keys = {entry[0] for entry in entries}
        if len(keys) > 1:
            conflict = True
        elif entries:
            sides[face] = {
                "value": entries[0][1],
                "refs": sorted({entry[2] for entry in entries}),
            }
    return {"sides": sides, "unreadable": unreadable, "conflict": conflict}


def _judge_r041(context, view, evidence_index, artifact):
    typed = {
        "front": _field(view, evidence_index, ("weight_front", "front_weight"), ("正面标称重量",)),
        "back": _field(view, evidence_index, ("weight_back", "back_weight"), ("背面标称重量",)),
    }
    sides = {}
    for face, field in typed.items():
        if field["status"] == FACT_OBSERVED and field["value"]:
            sides[face] = {"value": field["value"], "refs": list(field["refs"])}

    unreadable_face = False
    if len(sides) < 2:
        # 没有类型化的正/反面事实时，按声明的 face_id 拆分 B 的证据原文。
        fallback = _r041_text_sides(context, evidence_index)
        if fallback["conflict"]:
            return _decision(
                "ambiguous", "applicable", "weight_conflict",
                "同一侧的标称重量读到了不同的值，无法确定以哪一个为准。",
                sorted({ref for entry in fallback["sides"].values() for ref in entry["refs"]}),
            )
        for face, entry in fallback["sides"].items():
            if face not in sides:
                sides[face] = entry
        unreadable_face = fallback["unreadable"]["front"] or fallback["unreadable"]["back"]

    side_refs = sorted({ref for entry in sides.values() for ref in entry["refs"]})
    if len(sides) < 2:
        if unreadable_face:
            return _decision(
                "ambiguous", "applicable", "weight_unreadable",
                "至少一侧的标称重量不可读，不能完成两侧比较，按证据不足处理。", side_refs,
            )
        return _decision(
            "ambiguous", "applicable", "weight_unknown",
            "无法确认正面与背面的标称重量各读到了哪一个，按证据不足处理。", side_refs,
        )

    grams = {}
    refs = []
    for face in ("front", "back"):
        entry = sides[face]
        label_cn = _R041_FACE_CN[face]
        refs.extend(entry["refs"])
        status, amount, unit = _measure(entry["value"], _WEIGHT_UNITS)
        if status == "bad":
            return _decision("reject", "applicable", "weight_invalid", f"{label_cn}“{entry['value']}”不是带单位的数值。", refs)
        if status == "unit":
            return _decision(
                "reject", "applicable", "weight_unit_invalid",
                f"{label_cn}单位“{unit}”不在允许的 g / kg 之内。", refs,
            )
        if amount <= 0:
            return _decision("reject", "applicable", "weight_invalid", f"{label_cn}必须大于零，当前为 {amount:g}。", refs)
        grams[face] = amount * 1000 if unit == "kg" else amount

    larger = max(grams["front"], grams["back"])
    gap = abs(grams["front"] - grams["back"])
    if gap > larger * 0.01:
        return _decision(
            "reject", "applicable", "weight_tolerance_exceeded",
            f"两面相差 {gap:g} g，超过较大值 {larger:g} g 的 1%（{larger * 0.01:g} g）。", refs,
        )
    return _decision(
        "pass", "applicable", "dual_weight_valid",
        f"两面相差 {gap:g} g，不超过较大值 {larger:g} g 的 1%，且两者均为正数。", refs,
    )


def _judge_r042(context, view, evidence_index, artifact):
    field = _field(
        view, evidence_index, ("production_date", "manufacture_date"),
        ("生产日", "生产日期", "生产于"),
    )
    review_text = normalize_text(context.get("review_date"))
    review_ok, review_when = parse_calendar_date(review_text)
    if not review_ok or review_when is None:
        return _decision(
            "ambiguous", "applicable", "review_date_unknown",
            "任务没有给出可用的审核基准日期，无法计算天数窗口。", field["refs"],
        )
    if field["status"] != FACT_OBSERVED:
        return _field_block(field, "production_date", "生产日期", absent_verdict="ambiguous")

    ok, produced = parse_calendar_date(field["value"])
    if not ok or produced is None:
        return _decision(
            "reject", "applicable", "production_date_invalid",
            f"生产日期“{field['value']}”不是合法公历日期。", field["refs"],
        )
    start = produced.toordinal()
    end = start + 30
    if review_when.toordinal() < start:
        return _decision(
            "reject", "applicable", "window_not_started",
            f"审核基准日期 {review_when.isoformat()} 早于生产日 {produced.isoformat()}。", field["refs"],
        )
    if review_when.toordinal() > end:
        return _decision(
            "reject", "applicable", "window_expired",
            f"审核基准日期 {review_when.isoformat()} 晚于生产日加 30 个自然日"
            f"（{_datetime.date.fromordinal(end).isoformat()}）。", field["refs"],
        )
    return _decision(
        "pass", "applicable", "window_valid",
        f"审核基准日期 {review_when.isoformat()} 在 {produced.isoformat()} 起 30 个自然日之内。",
        field["refs"],
    )


# --------------------------------------------------------------------------
# F01 实拍证据完整性（R001–R006） / F02 商品身份与型号（R007–R012）
# --------------------------------------------------------------------------

_F01_PACKAGE_ROLES = ("package_photos", "product_photos")
_FACE_ALIASES = {
    "front": "front", "正面": "front", "主视图": "front", "front_view": "front",
    "back": "back", "背面": "back", "反面": "back", "back_view": "back",
    "left": "left", "左侧": "left", "left_side": "left",
    "right": "right", "右侧": "right", "right_side": "right",
    "top": "top", "顶部": "top", "上侧": "top",
    "bottom": "bottom", "底部": "bottom", "下侧": "bottom",
}
_RENDER_SOURCES = {
    "render", "rendering", "design", "design_draft", "drawing",
    "渲染", "渲染图", "设计稿", "效果图",
}
_SUBSTITUTION_VERB = re.compile(r"(替代|替换|取代|升级为|更替|换成|→|->|=>)")


def _face_token(value):
    """Normalise a face id / Chinese face name; unknown tokens are returned as-is."""
    text = normalize_text(value)
    if not text:
        return None
    return _FACE_ALIASES.get(text.casefold(), text.casefold())


def _role_map(context):
    roles = {}
    for material in context.get("materials") or []:
        material_id = material.get("material_id")
        role = material.get("role") or material.get("material_role")
        if material_id and role:
            roles[material_id] = role
    return roles


def _material_context(context, material_id):
    """The declared per-material context block (face_id / source_type / ...)."""
    metadata = context.get("metadata") or {}
    mapping = metadata.get("material_context")
    if not isinstance(mapping, dict):
        return {}
    entry = mapping.get(material_id)
    return entry if isinstance(entry, dict) else {}


def _materials_with_role(context, roles):
    wanted = set(roles)
    return [
        material_id
        for material_id, role in _role_map(context).items()
        if role in wanted
    ]


def _material_refs(evidence_index, material_ids):
    """Evidence ids belonging to the given materials, sorted."""
    wanted = set(material_ids)
    return sorted(
        evidence_id
        for evidence_id, item in evidence_index.items()
        if item.get("material_id") in wanted
    )


def _fact_material_ids(fact, evidence_index):
    found = set()
    for ref in fact.get("evidence_refs") or []:
        item = evidence_index.get(ref) if isinstance(ref, str) else None
        if isinstance(item, dict) and isinstance(item.get("material_id"), str):
            found.add(item["material_id"])
    return found


def _material_texts(evidence_index, material_id):
    return [
        text for text, _evidence_id, owner in _text_lines(evidence_index)
        if owner == material_id
    ]


def _read_material_field(view, evidence_index, material_id, keys, labels):
    """Read one field from one material only: typed facts first, then its text."""
    values = []
    refs = []
    unreadable = False
    bare_mask = None
    for key in keys:
        for fact in view["facts"].get(key) or []:
            owners = _fact_material_ids(fact, evidence_index)
            if owners and material_id not in owners:
                continue
            refs.extend(_evidence_refs([fact], evidence_index))
            status = fact.get("status")
            if status == FACT_OBSERVED:
                value = normalize_text(fact.get("value"))
                if value:
                    values.append(value)
            elif status == FACT_UNREADABLE:
                unreadable = True
    for text in _material_texts(evidence_index, material_id):
        match = _FIELD_LINE.match(text)
        if match is None:
            if bare_mask is None and _is_unreadable(text):
                bare_mask = text
            continue
        if normalize_text(match.group("label")) not in labels:
            continue
        value = match.group("value").strip()
        if _is_unreadable(value):
            unreadable = True
            continue
        values.append(normalize_text(value))

    if not values and not unreadable and bare_mask is not None:
        # The field label is missing and a bare mask is present: the mask is
        # most likely hiding this very field.
        unreadable = True

    unique = sorted(set(values))
    if len(unique) > 1:
        status = "conflict"
    elif unique:
        status = FACT_OBSERVED
    elif unreadable:
        status = FACT_UNREADABLE
    else:
        status = FACT_ABSENT
    return {
        "status": status,
        "value": unique[0] if len(unique) == 1 else None,
        "values": unique,
        "refs": sorted(set(refs)),
    }


def _relation_statuses(view, kind):
    found = []
    for relation in view.get("relations") or []:
        if isinstance(relation, dict) and relation.get("kind") == kind:
            found.append(relation.get("status"))
    return found


def _judge_r001(context, view, evidence_index, artifact):
    """R001：有外包装的商品须提交可见主面四边界的主视图。"""
    package = _materials_with_role(context, _F01_PACKAGE_ROLES)
    if not package:
        return _decision(
            "reject", "applicable", "main_view_missing",
            "没有提交包装实拍图，缺少可见包装主面四个边界的主视图，不满足本条。", [],
        )

    boundary_facts = []
    for key in ("boundary_visible", "main_view_boundary", "package_boundary_visible"):
        boundary_facts.extend(view["facts"].get(key) or [])

    refs = _evidence_refs(boundary_facts, evidence_index)
    flags = set()
    for fact in boundary_facts:
        if fact.get("status") != FACT_OBSERVED:
            flags.add(None)
            continue
        flags.add(as_bool(fact.get("value")))
    if False in flags:
        return _decision(
            "reject", "applicable", "boundary_cropped",
            "主图明确裁去了包装主面的边界，不能证明主面完整可见。", refs,
        )
    if boundary_facts and flags == {True}:
        return _decision(
            "pass", "applicable", "main_view_complete",
            "已提交包装主视图，四个边界均可见。", refs,
        )

    standard = [
        material_id for material_id in package
        if as_bool(_material_context(context, material_id).get("is_standard_front_view")) is True
    ]
    if standard:
        return _decision(
            "ambiguous", "applicable", "boundary_unknown",
            "已提交标准主视图，但边界是否完整没有可判读的事实，按遮挡/裁切无法确认处理。",
            _material_refs(evidence_index, standard),
        )
    return _decision(
        "ambiguous", "applicable", "main_view_unknown",
        "无法确认是否提交了可见包装主面四个边界的主视图。",
        _material_refs(evidence_index, package),
    )


def _judge_r002(context, view, evidence_index, artifact):
    """R002：required_faces 里每个包装检查面都须有实拍图。"""
    required = _metadata(context, "required_faces", "required_views", "required_face_ids")
    if isinstance(required, str):
        required = [required]
    faces = [
        _face_token(item) for item in (required or [])
        if isinstance(item, (str, int)) and normalize_text(item)
    ]
    faces = [face for face in faces if face]
    if not faces:
        return _decision(
            "ambiguous", "unknown", "required_faces_unknown",
            "任务没有给出可用的 required_faces，无法确定需要哪些检查面。", [],
        )

    package = _materials_with_role(context, ("package_photos", "tag_photos"))
    observed = set()
    unknown = False
    for material_id in package:
        face = _face_token(_material_context(context, material_id).get("face_id"))
        if face:
            observed.add(face)
        else:
            unknown = True
    for key in ("face_id", "view_face"):
        for fact in view["facts"].get(key) or []:
            if fact.get("status") == FACT_OBSERVED:
                face = _face_token(fact.get("value"))
                if face:
                    observed.add(face)
            else:
                unknown = True

    refs = _material_refs(evidence_index, package)
    missing = [face for face in faces if face not in observed]
    if not missing:
        return _decision(
            "pass", "applicable", "faces_complete",
            "required_faces 列出的检查面（{}）都提交了实拍图。".format("、".join(faces)), refs,
        )
    if unknown:
        return _decision(
            "ambiguous", "applicable", "face_unknown",
            "有包装照片无法确认对应哪个检查面，不能断定缺少 {}。".format("、".join(missing)),
            refs,
        )
    return _decision(
        "reject", "applicable", "required_face_missing",
        "申报的检查面 {} 没有对应实拍图。".format("、".join(missing)), refs,
    )


def _judge_r003(context, view, evidence_index, artifact):
    """R003：证明文件第 1 至 N 页齐全且页码可核对。"""
    total = _number(_metadata(
        context, "certificate_total_pages", "certificate_pages_total",
        "total_pages", "document_total_pages", "page_count",
    ))
    if total is None or total < 1 or total != int(total):
        return _decision(
            "ambiguous", "unknown", "total_pages_unknown",
            "任务没有给出可用的证明文件总页数，无法核对页码是否齐全。", [],
        )
    total = int(total)

    certificates = _materials_with_role(context, _CERTIFICATE_ROLES)
    if not certificates:
        return _decision(
            "reject", "applicable", "certificate_not_submitted",
            "没有提交证明文件，无法满足第 1 至 {} 页齐全的要求。".format(total), [],
        )

    pages = set()
    unreadable = False
    for material in context.get("materials") or []:
        if (material.get("role") or material.get("material_role")) not in _CERTIFICATE_ROLES:
            continue
        page = material.get("page_index")
        if isinstance(page, int) and page > 0:
            pages.add(page)
        else:
            unreadable = True
    for key in ("page_number", "certificate_page_number"):
        for fact in view["facts"].get(key) or []:
            if fact.get("status") != FACT_OBSERVED:
                unreadable = True
                continue
            number = _number(fact.get("value"))
            if number is None or number != int(number) or number < 1:
                unreadable = True
                continue
            pages.add(int(number))

    refs = _material_refs(evidence_index, certificates)
    out_of_range = sorted(page for page in pages if page > total)
    if out_of_range:
        return _decision(
            "reject", "applicable", "page_out_of_range",
            "提交了超出台账总页数 {} 的页码 {}。".format(total, "、".join(map(str, out_of_range))),
            refs,
        )
    missing = sorted(set(range(1, total + 1)) - pages)
    if missing:
        return _decision(
            "reject", "applicable", "certificate_page_missing",
            "证明文件缺少第 {} 页（应提交第 1 至 {} 页）。".format(
                "、".join(map(str, missing)), total,
            ),
            refs,
        )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "page_unreadable",
            "有证明文件的页码不可读，无法核对是否齐全。", refs,
        )
    return _decision(
        "pass", "applicable", "pages_complete",
        "证明文件第 1 至 {} 页齐全且页码可核对。".format(total), refs,
    )


def _judge_r004(context, view, evidence_index, artifact):
    """R004：用附签承载审核字段时，须有一张图同时显示附签、连接件与包装。"""
    objects = view.get("objects") or {}
    carriers = set()
    for fact in view["facts"].get("carrier") or []:
        if fact.get("status") == FACT_OBSERVED:
            carriers.add(normalize_text(fact.get("value")))
    for relation in view.get("relations") or []:
        if relation.get("kind") != "label_on_carrier":
            continue
        target = relation.get("to_object_id")
        if objects.get(target) == "tag":
            carriers.add("attached_tag")
    uses_tag = "tag" in set(objects.values()) or "attached_tag" in carriers
    if not uses_tag:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "未使用附签承载审核字段，本条不适用。", [],
        )

    statuses = set(_relation_statuses(view, "tag_attached_to_package"))
    link = _field(
        view, evidence_index, ("tag_link_visible", "tag_attached_to_package"), (),
    )
    refs = link["refs"]
    if link["status"] == FACT_OBSERVED:
        flag = as_bool(link["value"])
        statuses.add(FACT_OBSERVED if flag is True else FACT_ABSENT if flag is False else FACT_UNKNOWN)
    if FACT_OBSERVED in statuses:
        return _decision(
            "pass", "applicable", "tag_connection_observed",
            "至少一张图同时显示了附签、连接件与包装。", refs,
        )
    if FACT_ABSENT in statuses:
        return _decision(
            "reject", "applicable", "tag_detached",
            "只提交了脱离载体的附签照片，没有可见的连接关系。", refs,
        )
    return _decision(
        "ambiguous", "applicable", "tag_connection_unknown",
        "无法确认附签与包装的连接关系，按证据不足处理。", refs,
    )


_R005_FIELD_KEYS = {
    "型号": (("model", "main_model"), ("型号", "主型号")),
    "材料编号": (("material_number",), ("材料编号",)),
    "批次号": (("batch_number",), ("批次号",)),
    "序列号": (("serial_number", "serial_no"), ("序列号",)),
}
_R005_LINKAGE = (
    (("material_number",), ("材料编号",)),
    (("batch_number",), ("批次号",)),
    (("serial_number", "serial_no"), ("序列号",)),
)


def _judge_r005(context, view, evidence_index, artifact):
    """R005：目标字段被遮挡时须补一张能确认是同一字段的无遮挡视图。"""
    target = normalize_text(_metadata(context, "target_field", "occluded_field")) or "型号"
    keys, labels = _R005_FIELD_KEYS.get(target, ((), (target,)))
    package = _materials_with_role(
        context, ("package_photos", "tag_photos", "product_photos"),
    )
    if not package:
        return _decision(
            "reject", "applicable", "package_not_submitted",
            "没有提交包装实拍图，无法核验目标字段是否被遮挡。", [],
        )

    readings = {
        material_id: _read_material_field(view, evidence_index, material_id, keys, labels)
        for material_id in package
    }
    occluded = [
        material_id for material_id, reading in readings.items()
        if reading["status"] == FACT_UNREADABLE
    ]
    if not occluded:
        return _decision(
            "pass", "applicable", "no_occlusion",
            "主视图中的{}没有被遮挡，无需补图。".format(target),
            _material_refs(evidence_index, package),
        )

    supplements = [
        material_id for material_id, reading in readings.items()
        if reading["status"] == FACT_OBSERVED and material_id not in occluded
    ]
    occluded_refs = _material_refs(evidence_index, occluded)
    if not supplements:
        return _decision(
            "reject", "applicable", "supplement_missing",
            "{}已被明确遮挡，但未提供该字段无遮挡的补充视图。".format(target),
            occluded_refs,
        )

    uncertain = False
    for material_id in occluded:
        own = set()
        own_number = set()
        for link_keys, link_labels in _R005_LINKAGE:
            reading = _read_material_field(
                view, evidence_index, material_id, link_keys, link_labels,
            )
            values = set(reading["values"])
            own |= values
            if "material_number" in link_keys:
                own_number |= values
        if not own:
            uncertain = True
            continue
        for material_id_supplement in supplements:
            other = set()
            other_number = set()
            unreadable_link = False
            for link_keys, link_labels in _R005_LINKAGE:
                reading = _read_material_field(
                    view, evidence_index, material_id_supplement, link_keys, link_labels,
                )
                values = set(reading["values"])
                other |= values
                if "material_number" in link_keys:
                    other_number |= values
                if reading["status"] == FACT_UNREADABLE:
                    unreadable_link = True
            if own & other:
                refs = sorted(set(
                    occluded_refs + _material_refs(evidence_index, [material_id_supplement])
                ))
                return _decision(
                    "pass", "applicable", "supplement_verified",
                    "补图与遮挡视图的关联字段一致（{}），可确认是同一字段的补充视图。".format(
                        "、".join(sorted(own & other))
                    ),
                    refs,
                )
            if own_number and other_number and not (own_number & other_number):
                refs = sorted(set(
                    occluded_refs + _material_refs(evidence_index, [material_id_supplement])
                ))
                return _decision(
                    "reject", "applicable", "supplement_mismatch",
                    "补图的材料编号（{}）与遮挡视图（{}）不一致，明确属于其他标签。".format(
                        "、".join(sorted(other_number)), "、".join(sorted(own_number))
                    ),
                    refs,
                )
            if unreadable_link:
                uncertain = True

    if uncertain:
        return _decision(
            "ambiguous", "applicable", "supplement_identity_unknown",
            "有补充视图，但关联字段不可读，无法确认它与遮挡视图是同一字段。",
            occluded_refs,
        )
    return _decision(
        "reject", "applicable", "supplement_mismatch",
        "补充视图的关联字段与遮挡视图不一致，属于其他标签，不能作为该字段的补证。",
        occluded_refs,
    )


def _judge_r006(context, view, evidence_index, artifact):
    """R006：批次号与序列号只能由实拍图作证，设计稿/渲染图不算。"""
    facts = []
    for key in ("batch_number", "serial_number", "serial_no"):
        facts.extend(view["facts"].get(key) or [])
    used = [fact for fact in facts if fact.get("status") == FACT_OBSERVED]
    if not used:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "本单元没有批次号或序列号需要核验，本条不适用。", [],
        )

    materials = set()
    for fact in used:
        materials |= _fact_material_ids(fact, evidence_index)
    refs = _material_refs(evidence_index, materials)
    if not materials:
        return _decision(
            "ambiguous", "applicable", "source_type_unknown",
            "无法确认批次号/序列号来自哪份材料，不能判断是否为实拍图。", [],
        )

    renders = []
    unknown = []
    for material_id in sorted(materials):
        source = normalize_text(_material_context(context, material_id).get("source_type"))
        token = source.casefold()
        if token in _RENDER_SOURCES:
            renders.append(material_id)
        elif token not in ("photo", "实拍", "实拍图", "照片"):
            unknown.append(material_id)
    if renders:
        return _decision(
            "reject", "applicable", "render_evidence_not_allowed",
            "批次号/序列号的证据来自设计稿或渲染图，规则要求必须由实拍图作证。", refs,
        )
    if unknown:
        return _decision(
            "ambiguous", "applicable", "source_type_unknown",
            "有材料的来源类型未知，无法确认批次号/序列号是否来自实拍图。", refs,
        )
    return _decision(
        "pass", "applicable", "photo_evidence",
        "批次号/序列号均由实拍图作证。", refs,
    )


def _judge_r007(context, view, evidence_index, artifact):
    """R007：包装上标为“型号”的字段须与 declared_model 一致。"""
    declared = normalize_text(_metadata(context, "declared_model"))
    if not declared:
        return _decision(
            "ambiguous", "unknown", "declared_model_unknown",
            "申报信息没有给出 declared_model，无法比对。", [],
        )
    field = _field(
        view, evidence_index, ("model", "main_model"), ("型号", "主型号"),
    )
    if field["status"] == FACT_OBSERVED:
        if model_key(field["value"]) == model_key(declared):
            return _decision(
                "pass", "applicable", "model_matches",
                "包装型号 {} 与申报型号 {} 按总则归一化后一致。".format(field["value"], declared),
                field["refs"],
            )
        return _decision(
            "reject", "applicable", "model_mismatch",
            "包装型号 {} 与申报型号 {} 不一致。".format(field["value"], declared),
            field["refs"],
        )
    return _field_block(field, "model", "包装型号")


def _component_models(value):
    """Collect the component model strings from a declared/observed component list."""
    found = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if item is None or isinstance(item, bool):
            continue
        if isinstance(item, dict):
            for key in ("model", "model_id", "component_model", "value"):
                if key in item:
                    stack.append(item[key])
            continue
        if isinstance(item, (list, tuple, set)):
            stack.extend(item)
            continue
        text = normalize_text(item)
        if not text:
            continue
        for part in re.split(r"[/、,，;；\s]+", text):
            part = part.strip()
            if part:
                found.add(part)
    return found


def _judge_r008(context, view, evidence_index, artifact):
    """R008：套装外包装列出的组件型号集合须等于申报的组件型号集合。"""
    declared = _component_models(_metadata(
        context, "declared_component_models", "declared_components", "component_models",
    ))
    if not declared:
        return _decision(
            "ambiguous", "unknown", "declared_components_unknown",
            "任务没有给出申报的组件型号集合，无法核对套装覆盖。", [],
        )

    observed = set()
    unreadable = False
    refs = []
    for key in ("component_models", "component_model", "components", "bundle_models"):
        for fact in view["facts"].get(key) or []:
            refs.extend(_evidence_refs([fact], evidence_index))
            if fact.get("status") == FACT_OBSERVED:
                observed |= _component_models(fact.get("value"))
            elif fact.get("status") == FACT_UNREADABLE:
                unreadable = True
    for text, evidence_id, _material in _text_lines(evidence_index):
        match = _FIELD_LINE.match(text)
        if match is None:
            continue
        if normalize_text(match.group("label")) not in ("组件型号", "组件", "套装组件", "组件清单"):
            continue
        refs.append(evidence_id)
        value = match.group("value").strip()
        if _is_unreadable(value):
            unreadable = True
            continue
        observed |= _component_models(value)

    if not observed:
        if unreadable:
            return _decision(
                "ambiguous", "applicable", "component_list_unknown",
                "组件型号列表不可读，无法核对套装覆盖。", sorted(set(refs)),
            )
        return _decision(
            "ambiguous", "applicable", "component_list_unknown",
            "包装上没有可判读的组件型号列表，无法核对套装覆盖。", sorted(set(refs)),
        )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "component_list_unknown",
            "组件型号列表不完整可见，无法确认覆盖是否齐全。", sorted(set(refs)),
        )

    declared_keys = {model_key(model) for model in declared}
    observed_keys = {model_key(model) for model in observed}
    missing = sorted(declared_keys - observed_keys)
    extra = sorted(observed_keys - declared_keys)
    if missing or extra:
        parts = []
        if missing:
            parts.append("缺少 " + "、".join(missing))
        if extra:
            parts.append("多出 " + "、".join(extra))
        return _decision(
            "reject", "applicable", "component_model_mismatch",
            "组件型号集合与申报不一致：{}。".format("；".join(parts)), sorted(set(refs)),
        )
    return _decision(
        "pass", "applicable", "components_match",
        "组件型号集合与申报一致（{}）。".format("、".join(sorted(declared))), sorted(set(refs)),
    )


def _judge_r009(context, view, evidence_index, artifact):
    """R009：独立销售的多件商品，每件须有可读且互不相同的序列号。"""
    quantity = _number(_metadata(
        context, "declared_quantity", "declared_item_count", "item_count",
    ))
    if quantity is None or quantity < 1 or quantity != int(quantity):
        return _decision(
            "ambiguous", "unknown", "declared_quantity_unknown",
            "任务没有给出可用的申报数量，无法核对序列号个数。", [],
        )
    quantity = int(quantity)
    if quantity <= 1:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "申报数量为 {}，不是多件独立销售商品，本条不适用。".format(quantity), [],
        )

    values = []
    refs = []
    unreadable = False
    for key in ("serial_number", "serial_no", "serial"):
        for fact in view["facts"].get(key) or []:
            refs.extend(_evidence_refs([fact], evidence_index))
            if fact.get("status") == FACT_OBSERVED:
                value = normalize_text(fact.get("value"))
                if value:
                    values.append(value)
            elif fact.get("status") == FACT_UNREADABLE:
                unreadable = True
    for text, evidence_id, _material in _text_lines(evidence_index):
        match = _FIELD_LINE.match(text)
        if match is None:
            continue
        if normalize_text(match.group("label")) not in ("序列号", "S/N", "SN", "序列号(S/N)"):
            continue
        refs.append(evidence_id)
        value = match.group("value").strip()
        if _is_unreadable(value):
            unreadable = True
            continue
        values.append(normalize_text(value))

    unique = sorted(set(values))
    if len(values) != len(unique):
        duplicates = sorted({value for value in values if values.count(value) > 1})
        return _decision(
            "reject", "applicable", "serial_number_duplicate",
            "序列号重复出现：{}。".format("、".join(duplicates)), sorted(set(refs)),
        )
    if len(unique) < quantity:
        if unreadable:
            return _decision(
                "ambiguous", "applicable", "serial_number_unreadable",
                "有序列号不可读，无法确认 {} 件商品各有可读序列号。".format(quantity),
                sorted(set(refs)),
            )
        return _decision(
            "reject", "applicable", "serial_number_missing",
            "只读到 {} 个序列号，少于申报的 {} 件。".format(len(unique), quantity),
            sorted(set(refs)),
        )
    if len(unique) > quantity:
        return _decision(
            "reject", "applicable", "serial_number_mismatch",
            "读到 {} 个不同序列号，多于申报的 {} 件。".format(len(unique), quantity),
            sorted(set(refs)),
        )
    return _decision(
        "pass", "applicable", "serial_numbers_unique",
        "{} 件商品的序列号均可读且互不相同。".format(quantity), sorted(set(refs)),
    )


def _judge_r010(context, view, evidence_index, artifact):
    """R010：declared_model 必须匹配“主型号”，不能只出现在“兼容型号”里。"""
    main = _field(
        view, evidence_index, ("model", "main_model", "primary_model"), ("主型号",),
    )
    compatible = _field(
        view, evidence_index,
        ("model_compatible", "compatible_models", "compatible_model"), ("兼容型号",),
    )
    if main["status"] in (FACT_ABSENT, FACT_UNKNOWN) and compatible["status"] in (FACT_ABSENT, FACT_UNKNOWN):
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "包装没有列出主型号与兼容型号，本条不适用。", [],
        )

    declared = normalize_text(_metadata(context, "declared_model"))
    if not declared:
        return _decision(
            "ambiguous", "unknown", "declared_model_unknown",
            "申报信息没有给出 declared_model，无法判断主型号是否匹配。", [],
        )

    refs = main["refs"] + compatible["refs"]
    if main["status"] == FACT_OBSERVED:
        if model_key(main["value"]) == model_key(declared):
            return _decision(
                "pass", "applicable", "main_model_matches",
                "申报型号 {} 与主型号 {} 一致。".format(declared, main["value"]), refs,
            )
        if compatible["status"] == FACT_OBSERVED and any(
            model_key(value) == model_key(declared) for value in compatible["values"]
        ):
            return _decision(
                "reject", "applicable", "declared_model_in_compatible",
                "申报型号 {} 只出现在兼容型号列表里，主型号是 {}，不满足“主型号须匹配”。".format(
                    declared, main["value"],
                ),
                refs,
            )
        return _decision(
            "reject", "applicable", "main_model_mismatch",
            "主型号 {} 与申报型号 {} 不一致。".format(main["value"], declared), refs,
        )

    if main["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "main_model_unreadable",
            "主型号不可读，不能用兼容型号或申报型号补图像中不可读的事实。", refs,
        )
    if main["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "main_model_conflict",
            "多份材料给出的主型号不一致（{}），无法确定以哪一份为准。".format(
                "、".join(main["values"])
            ),
            refs,
        )
    return _decision(
        "reject", "applicable", "main_model_missing",
        "包装只列出兼容型号，没有可判读的主型号字段。", refs,
    )


def _judge_r011(context, view, evidence_index, artifact):
    """R011：使用 old_model 时，证明文件须写明 old_model → declared_model 的替代关系。"""
    old = _field(
        view, evidence_index, ("old_model", "legacy_model", "old_model_number"),
        ("旧型号", "原型号"),
    )
    if old["status"] == FACT_ABSENT:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "包装没有使用 old_model，本条不适用。", [],
        )
    if old["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "old_model_unreadable",
            "旧型号不可读，无法核对替代关系。", old["refs"],
        )
    declared = normalize_text(_metadata(context, "declared_model"))
    if not declared:
        return _decision(
            "ambiguous", "unknown", "declared_model_unknown",
            "申报信息没有给出 declared_model，无法核对替代关系。", old["refs"],
        )

    certificates = _materials_with_role(context, _CERTIFICATE_ROLES)
    if not certificates:
        return _decision(
            "reject", "applicable", "certificate_not_submitted",
            "包装使用了旧型号 {}，但没有提交证明文件，无法证明替代关系。".format(
                old["value"] or "、".join(old["values"]),
            ),
            old["refs"],
        )

    old_value = old["value"] or (old["values"][0] if old["values"] else "")
    for text in _text_lines(evidence_index):
        if text[2] not in certificates:
            continue
        body = text[0]
        if model_key(old_value) not in model_key(body) or model_key(declared) not in model_key(body):
            continue
        if _SUBSTITUTION_VERB.search(body) is None:
            continue
        if model_key(body).find(model_key(old_value)) < model_key(body).find(model_key(declared)):
            return _decision(
                "pass", "applicable", "substitution_relation_found",
                "证明文件写明 {} 替代为 {}。".format(old_value, declared),
                sorted(set(old["refs"] + [text[1]])),
            )
        return _decision(
            "reject", "applicable", "substitution_direction_invalid",
            "证明文件的替代方向与旧型号到申报型号的关系相反。",
            sorted(set(old["refs"] + [text[1]])),
        )

    return _decision(
        "reject", "applicable", "no_substitution_relation",
        "证明文件没有明确写出 {} 到 {} 的一对一替代关系。".format(old_value, declared),
        sorted(set(old["refs"] + _material_refs(evidence_index, certificates))),
    )


def _judge_r012(context, view, evidence_index, artifact):
    """R012：型号含 0/1 时按字符身份匹配，不接受 O/I 替代。"""
    declared = normalize_text(_metadata(context, "declared_model"))
    if not declared:
        return _decision(
            "ambiguous", "unknown", "declared_model_unknown",
            "申报信息没有给出 declared_model，无法比对相似字符。", [],
        )
    field = _field(
        view, evidence_index, ("model", "main_model"), ("型号", "主型号"),
    )
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "model_unreadable",
            "型号区域不可读，无法区分 0/O 或 1/I，按证据不足处理。", field["refs"],
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "model_missing",
            "没有可判读的包装型号，无法核对相似字符。", field["refs"],
        )

    value = field["value"]
    digits = ("0", "1")
    if not any(char in declared for char in digits) and not any(char in value for char in digits):
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "申报型号与包装型号都不含数字 0 或 1，本条不适用。", field["refs"],
        )
    if model_key(value) == model_key(declared):
        return _decision(
            "pass", "applicable", "characters_match",
            "包装型号 {} 与申报型号 {} 按字符身份一致。".format(value, declared), field["refs"],
        )
    return _decision(
        "reject", "applicable", "similar_character_mismatch",
        "包装型号 {} 与申报型号 {} 不一致；0/1 与字母 O/I 不等价。".format(value, declared),
        field["refs"],
    )


# --------------------------------------------------------------------------
# F08 证明文件结构与时效（R043–R048）
# --------------------------------------------------------------------------

_CERTIFICATE_NUMBER_LABELS = (
    "材料编号", "材料号", "编号", "Material No", "Material No.", "Material",
)
_ISSUE_DATE_LABELS = ("签发日", "签发日期", "发证日期", "出证日期", "签发")
_DOCUMENT_VERSION_LABELS = (
    "版本", "文件版本", "证明文件版本", "版本号", "文档版本",
)
_VOID_TEXT = re.compile(r"作废|VOID|CANCELLED|撤销", re.IGNORECASE)


def _certificate_materials(context):
    """Submitted proof-document materials, lowest source page first."""
    found = []
    for item in context.get("materials") or []:
        role = item.get("role") or item.get("material_role")
        if role in _CERTIFICATE_ROLES and item.get("material_id"):
            found.append(item)
    found.sort(key=lambda item: (
        item.get("page_index") if isinstance(item.get("page_index"), int) else 10 ** 6,
        str(item.get("material_id")),
    ))
    return found


def _material_field(view, evidence_index, material_id, keys, labels):
    """Read one field inside one material; text hits keep their evidence id."""
    values = []
    refs = set()
    unreadable = False
    bare_mask = None
    for key in keys:
        for fact in view["facts"].get(key) or []:
            owners = _fact_material_ids(fact, evidence_index)
            if owners and material_id not in owners:
                continue
            refs.update(_evidence_refs([fact], evidence_index))
            status = fact.get("status")
            if status == FACT_OBSERVED:
                value = normalize_text(fact.get("value"))
                if value:
                    values.append(value)
            elif status == FACT_UNREADABLE:
                unreadable = True
    for text, evidence_id, owner in _text_lines(evidence_index):
        if owner != material_id:
            continue
        match = _FIELD_LINE.match(text)
        if match is None:
            if bare_mask is None and _is_unreadable(text):
                bare_mask = evidence_id
            continue
        if normalize_text(match.group("label")) not in labels:
            continue
        value = match.group("value").strip()
        if _is_unreadable(value):
            unreadable = True
            refs.add(evidence_id)
            continue
        values.append(normalize_text(value))
        refs.add(evidence_id)

    if not values and not unreadable and bare_mask is not None:
        # A bare mask stands for one whole unreadable field line: treat it as
        # this field when the label never shows up.
        unreadable = True
        refs.add(bare_mask)

    unique = sorted(set(values))
    if unique:
        status = FACT_OBSERVED
    elif unreadable:
        status = FACT_UNREADABLE
    else:
        status = FACT_ABSENT
    return {
        "status": status,
        "value": unique[0] if len(unique) == 1 else None,
        "values": unique,
        "refs": sorted(refs),
        "unreadable": unreadable,
    }


def _combine_fields(fields, *, multiple_ok=False):
    """Merge per-material reads; several distinct values are a conflict unless
    the rule explicitly allows a list (覆盖型号)."""
    values = []
    refs = set()
    unreadable = False
    for field in fields:
        values.extend(field["values"])
        refs.update(field["refs"])
        unreadable = unreadable or field["unreadable"]
    unique = sorted(set(values))
    if len(unique) > 1 and not multiple_ok:
        status = "conflict"
    elif unique:
        status = FACT_OBSERVED
    elif unreadable:
        status = FACT_UNREADABLE
    else:
        status = FACT_ABSENT
    return {
        "status": status,
        "value": unique[0] if len(unique) == 1 else None,
        "values": unique,
        "refs": sorted(refs),
        "unreadable": unreadable,
    }


def _certificate_field(context, view, evidence_index, keys, labels, *, multiple_ok=False):
    """Aggregate one proof-document field across every submitted certificate page."""
    materials = _certificate_materials(context)
    by_material = {
        item["material_id"]: _material_field(view, evidence_index, item["material_id"], keys, labels)
        for item in materials
    }
    combined = _combine_fields(list(by_material.values()), multiple_ok=multiple_ok)
    combined["by_material"] = by_material
    combined["materials"] = [item["material_id"] for item in materials]
    return combined


def _certificate_not_submitted(what):
    return _decision(
        "ambiguous", "applicable", "certificate_not_submitted",
        "任务没有提交证明文件，无法核验{}，按证据不足处理。".format(what), [],
    )


def _first_certificate_page(materials):
    pages = [
        item.get("page_index") for item in materials
        if isinstance(item.get("page_index"), int)
    ]
    return min(pages) if pages else None


def _judge_r043(context, view, evidence_index, artifact):
    """R043：证明文件首页须有非空“材料编号”字段。"""
    materials = _certificate_materials(context)
    if not materials:
        return _certificate_not_submitted("首页材料编号")

    field = _certificate_field(
        context, view, evidence_index,
        ("certificate_no", "material_number"), _CERTIFICATE_NUMBER_LABELS,
    )
    if field["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "certificate_number_conflict",
            "多份证明文件给出不同的材料编号（{}），无法确定哪一份有效。".format(
                "、".join(field["values"])
            ),
            field["refs"],
        )
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "certificate_number_unreadable",
            "证明文件材料编号区域不可读，不能确认首页是否存在该字段。", field["refs"],
        )
    if field["status"] == FACT_ABSENT:
        return _decision(
            "reject", "applicable", "certificate_number_missing",
            "完整清晰的检查范围内，证明文件首页没有“材料编号”字段。", field["refs"],
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "certificate_number_unknown",
            "证明文件材料编号的抽取状态未知，无法确认首页编号。", field["refs"],
        )

    first_page = _first_certificate_page(materials)
    first_values = field["values"]
    if first_page is not None:
        first_values = sorted({
            value
            for item in materials
            if item.get("page_index") == first_page
            for value in field["by_material"][item["material_id"]]["values"]
        })
    if not first_values:
        return _decision(
            "reject", "applicable", "certificate_number_not_on_first_page",
            "材料编号只出现在证明文件第 {} 页之后，首页没有该字段。".format(first_page or 1),
            field["refs"],
        )
    return _decision(
        "pass", "applicable", "certificate_number_valid",
        "证明文件首页有非空材料编号“{}”。".format(first_values[0]), field["refs"],
    )


def _judge_r044(context, view, evidence_index, artifact):
    """R044：有效期合法且有序，审核基准日落在闭区间内。"""
    if not _certificate_materials(context):
        return _certificate_not_submitted("证明文件有效期")

    valid_from = _certificate_field(
        context, view, evidence_index,
        ("valid_from", "valid_start", "effective_from"), ("有效起始日", "起始日"),
    )
    valid_to = _certificate_field(
        context, view, evidence_index,
        ("valid_to", "valid_end", "effective_to", "deadline_date"),
        ("有效截止日", "截止日"),
    )
    refs = valid_from["refs"] + valid_to["refs"]

    if valid_from["status"] == "conflict" or valid_to["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "validity_conflict",
            "证明文件给出多组不同的有效期，无法确定以哪一组为准。", refs,
        )
    if valid_from["status"] == FACT_UNREADABLE or valid_to["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "validity_unreadable",
            "证明文件的有效期日期因图像质量无法读清，按证据不足处理。", refs,
        )
    missing = [
        name for name, field in (("有效起始日", valid_from), ("有效截止日", valid_to))
        if field["status"] != FACT_OBSERVED
    ]
    if missing:
        return _decision(
            "reject", "applicable", "validity_field_missing",
            "证明文件缺少 {} 字段。".format("、".join(missing)), refs,
        )

    start_ok, start = parse_calendar_date(valid_from["values"][0])
    end_ok, end = parse_calendar_date(valid_to["values"][0])
    if not start_ok or not end_ok or start is None or end is None:
        bad = valid_from["values"][0] if (not start_ok or start is None) else valid_to["values"][0]
        if start_ok and end_ok:
            return _decision(
                "reject", "applicable", "validity_invalid_date",
                "有效期日期 {} 不是合法公历日期。".format(bad), refs,
            )
        return _decision(
            "reject", "applicable", "validity_invalid_format",
            "有效期日期 {} 不是 YYYY-MM-DD 形式。".format(bad), refs,
        )
    if start > end:
        return _decision(
            "reject", "applicable", "validity_order_invalid",
            "有效起始日 {} 晚于有效截止日 {}。".format(start.isoformat(), end.isoformat()),
            refs,
        )

    review_ok, review = parse_calendar_date(context.get("review_date"))
    if not review_ok or review is None:
        return _decision(
            "ambiguous", "applicable", "review_date_unknown",
            "任务没有给出可判读的审核基准日期，无法判断有效期是否覆盖。", refs,
        )
    if review < start or review > end:
        return _decision(
            "reject", "applicable", "validity_not_in_period",
            "审核基准日 {} 不在有效期 {} 至 {} 内（闭区间）。".format(
                review.isoformat(), start.isoformat(), end.isoformat()
            ),
            refs,
        )
    return _decision(
        "pass", "applicable", "validity_valid",
        "有效期 {} 至 {} 合法有序，包含审核基准日 {}（含端点）。".format(
            start.isoformat(), end.isoformat(), review.isoformat()
        ),
        refs,
    )


def _covered_model_tokens(values):
    tokens = []
    for value in values:
        for part in re.split(r"[、,，;；/\s]+", value):
            part = part.strip()
            if part:
                tokens.append(part)
    return tokens


def _judge_r045(context, view, evidence_index, artifact):
    """R045：覆盖型号须逐项列出完整型号并包含 declared_model。"""
    declared = normalize_text(_metadata(context, "declared_model", "model"))
    if not declared:
        return _decision(
            "ambiguous", "unknown", "declared_model_unknown",
            "申报信息没有给出 declared_model，无法核对覆盖型号。", [],
        )
    if not _certificate_materials(context):
        return _certificate_not_submitted("覆盖型号")

    field = _certificate_field(
        context, view, evidence_index,
        ("covered_models", "covered_model"), ("覆盖型号",), multiple_ok=True,
    )
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "covered_model_unreadable",
            "证明文件覆盖型号区域不可读，无法确认是否覆盖申报型号。", field["refs"],
        )
    if field["status"] == FACT_ABSENT:
        return _decision(
            "reject", "applicable", "covered_model_missing",
            "完整清晰的检查范围内，证明文件没有“覆盖型号”字段。", field["refs"],
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "covered_model_unknown",
            "覆盖型号的抽取状态未知，无法确认是否覆盖申报型号。", field["refs"],
        )

    models = _covered_model_tokens(field["values"])
    if not models:
        return _decision(
            "reject", "applicable", "covered_model_missing",
            "证明文件的“覆盖型号”字段为空。", field["refs"],
        )
    wildcards = [model for model in models if _is_wildcard_model(model) or "全部" in model]
    if wildcards:
        return _decision(
            "reject", "applicable", "covered_model_wildcard",
            "覆盖型号 {} 使用了通配符、系列名或“全部型号”写法，不满足逐项列出的要求。".format(
                "、".join(wildcards)
            ),
            field["refs"],
        )
    if not any(model_key(model) == model_key(declared) for model in models):
        return _decision(
            "reject", "applicable", "covered_model_not_covered",
            "证明文件覆盖型号（{}）不含申报型号 {}。".format("、".join(models), declared),
            field["refs"],
        )
    return _decision(
        "pass", "applicable", "covered_models_valid",
        "证明文件逐项列出覆盖型号（{}），包含申报型号 {}。".format(
            "、".join(models), declared
        ),
        field["refs"],
    )


def _judge_r046(context, view, evidence_index, artifact):
    """R046：清晰作废标记优先判 reject；模糊不可确认判 ambiguous。"""
    materials = _certificate_materials(context)
    if not materials:
        return _certificate_not_submitted("作废状态")

    wanted = {item["material_id"] for item in materials}
    refs = []
    voided = None
    unreadable = False
    for fact in view["facts"].get("void_mark") or []:
        owners = _fact_material_ids(fact, evidence_index)
        if owners and not (owners & wanted):
            continue
        refs.extend(_evidence_refs([fact], evidence_index))
        status = fact.get("status")
        if status == FACT_OBSERVED:
            if as_bool(fact.get("value")) is True:
                voided = True
            elif voided is None:
                voided = False
        elif status == FACT_UNREADABLE:
            unreadable = True
    if voided is None:
        seen_text = False
        for text, evidence_id, owner in _text_lines(evidence_index):
            if owner not in wanted:
                continue
            seen_text = True
            if _VOID_TEXT.search(text):
                voided = True
                refs.append(evidence_id)
                break
        if voided is None and seen_text:
            # The page was read and clearly carries no 作废 marker.
            voided = False

    if voided is True:
        return _decision(
            "reject", "applicable", "certificate_voided",
            "证明文件出现清晰的“作废”标记，不论有效期是否覆盖审核日均不符合。", refs,
        )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "void_mark_unreadable",
            "证明文件的作废标记不可读，无法确认其状态，按证据不足处理。", refs,
        )
    if voided is False:
        return _decision(
            "pass", "applicable", "certificate_active",
            "证明文件未出现作废标记，处于有效状态。", refs,
        )
    return _decision(
        "ambiguous", "applicable", "void_mark_unknown",
        "没有可判读的作废状态信息，无法确认证明文件是否作废。", refs,
    )


def _judge_r047(context, view, evidence_index, artifact):
    """R047：证明文件版本须与 required_document_version 完全一致。"""
    required = normalize_text(_metadata(
        context, "required_document_version", "required_version", "document_version",
    ))
    if not required:
        return _decision(
            "ambiguous", "applicable", "required_document_version_unknown",
            "任务没有给出 required_document_version，无法核对文件版本。", [],
        )
    if not _certificate_materials(context):
        return _certificate_not_submitted("文件版本")

    field = _certificate_field(
        context, view, evidence_index,
        ("document_version", "version"), _DOCUMENT_VERSION_LABELS,
    )
    if field["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "document_version_conflict",
            "证明文件给出多个不同版本（{}），无法确定以哪一份为准。".format(
                "、".join(field["values"])
            ),
            field["refs"],
        )
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "document_version_unreadable",
            "证明文件的版本字段不可读，无法与申报版本比对。", field["refs"],
        )
    if field["status"] == FACT_ABSENT:
        return _decision(
            "reject", "applicable", "document_version_missing",
            "完整清晰的检查范围内，证明文件没有“版本”字段。", field["refs"],
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "document_version_unknown",
            "证明文件版本的抽取状态未知，无法与申报版本比对。", field["refs"],
        )

    if field["value"] == required:
        return _decision(
            "pass", "applicable", "document_version_matches",
            "证明文件版本“{}”与 required_document_version 完全一致。".format(
                field["value"]
            ),
            field["refs"],
        )
    return _decision(
        "reject", "applicable", "document_version_mismatch",
        "证明文件版本“{}”与申报要求的“{}”不一致；版本高低不自动代表可替代。".format(
            field["value"], required
        ),
        field["refs"],
    )


def _judge_r048(context, view, evidence_index, artifact):
    """R048：撤回日之前按有效期判断；当天及之后 reject；撤回早于签发 ambiguous。"""
    withdrawal_text = normalize_text(_metadata(
        context, "withdrawal_date", "withdraw_date", "revocation_date",
    ))
    if not withdrawal_text:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "任务没有提供撤回日期的证明文件，本规则不施加约束。", [],
        )
    withdrawal_ok, withdrawal = parse_calendar_date(withdrawal_text)
    if not withdrawal_ok or withdrawal is None:
        return _decision(
            "ambiguous", "applicable", "withdrawal_date_invalid",
            "撤回日期“{}”不是合法公历日期，无法判断边界。".format(withdrawal_text), [],
        )
    if not _certificate_materials(context):
        return _certificate_not_submitted("撤回日期与签发日的关系")

    issue = _certificate_field(
        context, view, evidence_index,
        ("issue_date", "issued_date", "sign_date"), _ISSUE_DATE_LABELS,
    )
    if issue["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "issue_date_unreadable",
            "证明文件签发日不可读，无法判断撤回日是否早于签发日。", issue["refs"],
        )
    if issue["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "issue_date_unknown",
            "没有可判读的证明文件签发日，无法判断撤回日是否早于签发日。", issue["refs"],
        )
    issued_ok, issued = parse_calendar_date(issue["value"])
    if not issued_ok or issued is None:
        return _decision(
            "ambiguous", "applicable", "issue_date_invalid",
            "证明文件签发日“{}”不是合法公历日期。".format(issue["value"]), issue["refs"],
        )
    if withdrawal < issued:
        return _decision(
            "ambiguous", "applicable", "withdrawal_before_issue",
            "撤回日 {} 早于签发日 {}，规则定义的时间关系自相矛盾。".format(
                withdrawal.isoformat(), issued.isoformat()
            ),
            issue["refs"],
        )

    review_ok, review = parse_calendar_date(context.get("review_date"))
    if not review_ok or review is None:
        return _decision(
            "ambiguous", "applicable", "review_date_unknown",
            "任务没有给出可判读的审核基准日期，无法判断是否已到撤回日。",
            issue["refs"],
        )
    if review >= withdrawal:
        return _decision(
            "reject", "applicable", "after_withdrawal",
            "审核基准日 {} 不早于撤回日 {}，证明文件当天及之后不再有效。".format(
                review.isoformat(), withdrawal.isoformat()
            ),
            issue["refs"],
        )

    valid_from = _certificate_field(
        context, view, evidence_index,
        ("valid_from", "valid_start", "effective_from"), ("有效起始日", "起始日"),
    )
    valid_to = _certificate_field(
        context, view, evidence_index,
        ("valid_to", "valid_end", "effective_to", "deadline_date"),
        ("有效截止日", "截止日"),
    )
    refs = issue["refs"] + valid_from["refs"] + valid_to["refs"]
    if valid_from["status"] == FACT_UNREADABLE or valid_to["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "validity_unreadable",
            "撤回日之前仍需核对有效期，但有效期日期不可读，按证据不足处理。", refs,
        )
    if valid_from["status"] != FACT_OBSERVED or valid_to["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "validity_missing",
            "撤回日之前仍需核对有效期，但证明文件缺少有效起始日或有效截止日。", refs,
        )
    start_ok, start = parse_calendar_date(valid_from["values"][0])
    end_ok, end = parse_calendar_date(valid_to["values"][0])
    if not start_ok or not end_ok or start is None or end is None:
        return _decision(
            "ambiguous", "applicable", "validity_invalid_date",
            "撤回日之前仍需核对有效期，但有效期日期不是合法公历日期，无法判断。", refs,
        )
    if review < start or review > end:
        return _decision(
            "reject", "applicable", "validity_not_in_period",
            "审核基准日 {} 早于撤回日 {}，但不在有效期 {} 至 {} 内。".format(
                review.isoformat(), withdrawal.isoformat(), start.isoformat(), end.isoformat()
            ),
            refs,
        )
    return _decision(
        "pass", "applicable", "valid_before_withdrawal",
        "审核基准日 {} 早于撤回日 {}，且有效期 {} 至 {} 覆盖该日期。".format(
            review.isoformat(), withdrawal.isoformat(), start.isoformat(), end.isoformat()
        ),
        refs,
    )


# ---------------------------------------------------------------------------
# F09 跨材料关系核验（R049–R054）
#
# 这一族的输入天然跨材料：包装、证明文件、申报 metadata 各给一部分事实。
# 三个约定：
#   * 包装侧只读 package_photos / tag_photos，证明侧只读 certificate_pages，
#     申报侧只读 metadata，绝不拿一侧的值顶替另一侧；
#   * 两方已读出不同值就是“确证不满足”，优先判 reject；只有确认不了时才 ambiguous；
#   * R050 的组件表与 R052 的规格表目前没有类型化键，先按“组件 → 型号”“型号 → 规格”
#     的行文本解析（含组件表矩阵：只有行列标签、配对被黑点遮挡时判 ambiguous）。

_COMPONENT_PAIR = re.compile(
    r"^(?:组件\s*)?(?P<component>[A-Za-z][A-Za-z0-9_]{0,7})\s*"
    r"(?:→|->|=>|：|:)\s*(?P<model>.*)$"
)
_SPEC_PAIR = re.compile(
    r"^(?:型号\s*[:：]?\s*)?(?P<model>[A-Za-z][A-Za-z0-9\-]*)\s*"
    r"(?:→|->|=>|：|:)\s*"
    r"(?P<spec>\d+(?:\.\d+)?\s*(?:ml|mL|ML|l|L|g|kg|cm|mm|毫升|升|克|千克|厘米|毫米))\s*$",
    re.IGNORECASE,
)
_BATCH_RANGE = re.compile(
    r"批次(?:号)?\s*(?:区间|范围)\s*[:：]?\s*(\d+)\s*"
    r"(?:-|–|—|~|～|至)\s*(\d+)"
)
_SPEC_UNITS = {
    "ml": "ml", "毫升": "ml",
    "l": "l", "升": "l",
    "g": "g", "克": "g",
    "kg": "kg", "千克": "kg",
    "cm": "cm", "厘米": "cm",
    "mm": "mm", "毫米": "mm",
}
_APPENDIX_MODEL_LABELS = ("附图型号", "附图 型号", "证明附图型号", "附图主型号")
_APPENDIX_NUMBER_LABELS = ("附图材料编号", "附图 材料编号", "证明附图材料编号", "附图编号")
_CONTACT_LABELS = ("联系方", "联系方名称", "联系人", "公司名称", "主体名称", "供应商")
_SPEC_LABELS = ("规格", "包装规格", "产品规格", "净含量")


def _package_materials(context):
    return [
        item for item in (context.get("materials") or [])
        if isinstance(item, dict) and item.get("role") in _PACKAGE_ROLES
        and isinstance(item.get("material_id"), str)
    ]


def _first_page_materials(materials):
    if not materials:
        return []
    page = _first_certificate_page(materials)
    if page is None:
        return materials[:1]
    return [item for item in materials if item.get("page_index") == page]


def _material_field_all(context, view, evidence_index, materials, keys, labels, *,
                        multiple_ok=False):
    """同一侧多份材料的同名字段合并；by_material 保留单材料结论。"""
    per_material = [
        _material_field(view, evidence_index, item["material_id"], keys, labels)
        for item in materials
    ]
    combined = _combine_fields(per_material, multiple_ok=multiple_ok)
    combined["by_material"] = {
        item["material_id"]: result
        for item, result in zip(materials, per_material)
    }
    combined["materials"] = [item["material_id"] for item in materials]
    return combined


def _package_field(context, view, evidence_index, keys, labels, *, multiple_ok=False):
    return _material_field_all(
        context, view, evidence_index, _package_materials(context), keys, labels,
        multiple_ok=multiple_ok,
    )


def _first_page_field(context, view, evidence_index, keys, labels):
    materials = _certificate_materials(context)
    if not materials:
        return {"status": FACT_ABSENT, "value": None, "values": [], "refs": [],
                "unreadable": False, "by_material": {}, "materials": []}
    first = _first_page_materials(materials)
    return _material_field_all(context, view, evidence_index, first, keys, labels)


def _side_segments(evidence_index, materials):
    """只取这些材料上的行文本（按材料、页、文本稳定排序）。"""
    wanted = {item["material_id"] for item in materials if item.get("material_id")}
    return [
        (text, evidence_id, material_id)
        for text, evidence_id, material_id in _text_lines(evidence_index)
        if material_id in wanted
    ]


def _component_pairs(context, evidence_index):
    """从证明文件正文恢复“组件 → 型号”配对。"""
    pairs = {}
    unreadable = set()
    refs = []
    for text, evidence_id, _material_id in _side_segments(
            evidence_index, _certificate_materials(context)):
        match = _COMPONENT_PAIR.match(text.strip())
        if match is None:
            continue
        component = match.group("component").strip()
        model = match.group("model").strip()
        if not component or not model:
            continue
        if _is_unreadable(model):
            unreadable.add(component)
            refs.append(evidence_id)
            continue
        pairs[component] = model
        refs.append(evidence_id)
    return pairs, unreadable, refs


def _declared_components(context):
    raw = _metadata(context, "declared_components", "components", "component_list")
    result = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        component = normalize_text(item.get("component_id") or item.get("id") or "")
        model = normalize_text(item.get("model") or item.get("model_number") or "")
        if component:
            result.append((component, model))
    return result


def _judge_r049(context, view, evidence_index, artifact):
    """R049：包装、证明首页、商品申报的材料编号须三方一致。"""
    package = _package_field(
        context, view, evidence_index,
        ("material_number",), ("材料编号", "材料号", "编号"),
    )
    certificate = _first_page_field(
        context, view, evidence_index,
        ("certificate_no", "material_number"), _CERTIFICATE_NUMBER_LABELS,
    )
    declared = normalize_text(_metadata(
        context, "material_number", "declared_material_number", "material_no",
    ))
    refs = package["refs"] + certificate["refs"]

    observed = {}
    if package["status"] == FACT_OBSERVED:
        observed["包装"] = package["value"]
    if certificate["status"] == FACT_OBSERVED:
        observed["证明首页"] = certificate["value"]
    if declared:
        observed["商品申报"] = declared
    distinct = {model_key(value) for value in observed.values()}

    if len(distinct) > 1:
        return _decision(
            "reject", "applicable", "material_number_mismatch",
            "材料编号不一致：{}；本条要求包装、证明首页与商品申报三方一致。".format(
                "、".join("{}={}".format(side, value) for side, value in sorted(observed.items()))
            ),
            refs,
        )
    if len(observed) < 3:
        missing = [side for side in ("包装", "证明首页", "商品申报") if side not in observed]
        unknown = []
        if package["status"] == FACT_UNREADABLE or certificate["status"] == FACT_UNREADABLE:
            unknown.append("面板不可读")
        return _decision(
            "ambiguous", "applicable", "material_number_incomplete",
            "只读到 {}/3 方材料编号，缺少{}，无法确认三方一致（规则明确两方一致不算满足）。".format(
                len(observed), "、".join(missing + unknown)
            ),
            refs,
        )
    return _decision(
        "pass", "applicable", "material_number_consistent",
        "包装、证明首页与商品申报的材料编号均为“{}”。".format(declared or package["value"]),
        refs,
    )


_COMPONENT_PAIR_FACT = re.compile(
    r"^\s*(?P<component>[^=：:]+?)\s*[=：:]\s*(?P<model>.+?)\s*$"
)


def _component_pair_facts(view, evidence_index):
    """消费 B 的矩阵新格式：`component_model_pair` 事实，每格一条。

    observed 值形如 `T2=P438`（组件 ID=型号）；斜纹格 status=unreadable 且
    value=null。返回 `(pairs, hatched, refs, has_signal)`：
    `has_signal=False` 表示 B 还没发这个 key，判定器应退回行文本解析。
    """
    facts = view["facts"].get("component_model_pair", [])
    if not facts:
        return {}, [], [], False
    pairs = {}
    hatched = []
    refs = []
    for item in facts:
        for ref in item.get("evidence_refs") or []:
            if ref in evidence_index:
                refs.append(ref)
        if item.get("status") == FACT_UNREADABLE or item.get("value") is None:
            hatched.append(item)
            continue
        match = _COMPONENT_PAIR_FACT.match(normalize_text(item.get("value") or ""))
        if match is None:
            continue
        component = match.group("component").strip()
        model = match.group("model").strip()
        if not component or not model or _is_unreadable(model):
            hatched.append(item)
            continue
        pairs[component] = model
    return pairs, hatched, sorted(set(refs)), True


_ARROW_PAIR = re.compile(
    r"(?<![\w])(?P<component>[A-Za-z][A-Za-z0-9_]{0,7})\s*"
    r"(?:→|->)\s*(?P<model>.*?)(?=[；;，,]|$)"
)
_GRID_SIGNAL = re.compile(r"网格|黑点")


def _r050_certificate_refs(context, evidence_index):
    materials = {item["material_id"] for item in _certificate_materials(context)}
    return sorted(
        evidence_id for evidence_id, item in evidence_index.items()
        if item.get("material_id") in materials
    )


def _r050_raw_text(context, evidence_index):
    """证明页整页原文（未切段），供箭头配对与网格标签顺序解析。"""
    materials = {item["material_id"] for item in _certificate_materials(context)}
    texts = []
    for evidence_id, item in sorted(evidence_index.items()):
        if item.get("material_id") in materials:
            text = item.get("evidence_text") or ""
            if text:
                texts.append(text)
    return "；".join(texts)


def _r050_arrow_pairs(context, evidence_index):
    """从证明页原文恢复 `a →EDU-753` 式配对；无箭头信号返回 None。

    空型号（`b→`）记为不可读——组件在但配对读不出，判 ambiguous 而不是
    缺失；完全没有该组件的行才是缺失（reject）。
    """
    text = _r050_raw_text(context, evidence_index)
    pairs = {}
    unreadable = set()
    for match in _ARROW_PAIR.finditer(text):
        component = match.group("component")
        model = (match.group("model") or "").strip()
        if not component:
            continue
        if not model or _is_unreadable(model):
            unreadable.add(component)
            continue
        pairs[component] = model
    if not pairs and not unreadable:
        return None
    return pairs, unreadable, _r050_certificate_refs(context, evidence_index)


def _r050_images(context):
    """R050 看图：本单元所有带相对路径的材料图（证明页矩阵）。"""
    root = _f05_root(context)
    if root is None or team_a_graphics is None:
        return []
    images = []
    for material in context.get("materials") or []:
        if not isinstance(material, dict):
            continue
        relative = material.get("relative_path")
        if not isinstance(relative, str) or not relative:
            continue
        result = team_a_graphics.analyze(os.path.join(root, relative))
        if result is None:
            continue
        images.append({
            "material_id": material.get("material_id"),
            "page_index": material.get("page_index"),
            "path": os.path.join(root, relative),
            "analysis": result,
        })
    return images


def _r050_grid_decode(context, evidence_index, declared):
    """矩阵式组件表：黑点位置 × 行列标签顺序 → 配对。

    标签顺序取整页原文的出现顺序（列=型号自左向右、行=组件自上而下，
    与公开集 OCR 实测一致）；格子中心按竖线等分推导；黑点落在哪格就是
    哪条配对。斜纹格（墨迹覆盖率 >= 4%，空白格约 1.5%）记为不可读。
    返回 `(pairs, hatched_cells, refs)`；不是矩阵或几何不可用时返回 None。
    """
    text = _r050_raw_text(context, evidence_index)
    if not text or _GRID_SIGNAL.search(text) is None:
        return None

    def order_of(tokens):
        hits = []
        for token in tokens:
            index = text.find(token)
            if index >= 0:
                hits.append((index, token))
        hits.sort()
        return [token for _index, token in hits]

    models_order = order_of([model for _component, model in declared if model])
    comps_order = order_of([component for component, _model in declared if component])
    if len(models_order) < 2 or len(comps_order) < 2:
        return None
    images = _r050_images(context)
    if not images:
        return None
    analysis = images[0]["analysis"]
    vlines = [
        mark for mark in analysis.get("marks") or []
        if mark["kind"] == "glyph" and mark["box"][0] <= 2 and mark["box"][1] >= 100
    ]
    if len(vlines) < 2:
        return None
    xs = sorted(mark["bbox"][0] for mark in vlines)
    y_top = min(mark["bbox"][1] for mark in vlines)
    y_bot = max(mark["bbox"][3] for mark in vlines)
    left = xs[0]
    col_width = xs[1] - xs[0]
    if col_width <= 0:
        return None
    n_cols = len(models_order)
    n_rows = len(comps_order)
    col_centers = [left + (k + 0.5) * col_width for k in range(n_cols)]
    row_centers = [y_top + (k + 0.5) * (y_bot - y_top) / n_rows for k in range(n_rows)]
    dots = [
        mark for mark in analysis.get("marks") or []
        if mark["kind"] == "solid" and mark["area"] >= 100
    ]
    if not dots:
        return None
    pairs = {}
    used = set()
    for dot in dots:
        cx = (dot["bbox"][0] + dot["bbox"][2]) / 2.0
        cy = (dot["bbox"][1] + dot["bbox"][3]) / 2.0
        col = min(range(n_cols), key=lambda k: abs(cx - col_centers[k]))
        row = min(range(n_rows), key=lambda k: abs(cy - row_centers[k]))
        if (row, col) in used:
            return None  # 一格两点，几何不可靠，退回证据不足
        used.add((row, col))
        pairs[comps_order[row]] = models_order[col]
    hatched = []
    comp_index = {component: k for k, component in enumerate(comps_order)}
    model_index = {model: k for k, model in enumerate(models_order)}
    for component, model in declared:
        row = comp_index.get(component)
        col = model_index.get(model)
        if row is None or col is None or (row, col) in used:
            continue
        x0 = left + col * col_width
        y0 = y_top + row * (y_bot - y_top) / n_rows
        fraction = team_a_graphics.ink_fraction(
            images[0]["path"], x0, y0, x0 + col_width, y0 + (y_bot - y_top) / n_rows,
        )
        if fraction is not None and fraction >= 0.04:
            hatched.append((component, model))
    return pairs, hatched, _r050_certificate_refs(context, evidence_index)


def _judge_r050(context, view, evidence_index, artifact):
    """R050：证明组件表的 component_id 与型号配对须与申报清单逐项一致。

    三级消费：①B 的 `component_model_pair` 类型化事实（矩阵每格一条）；
    ②证明页原文的 `a →EDU-753` 箭头配对（列表式组件表，`b→` 空型号算
    不可读）；③矩阵黑点视觉解码（行=组件、列=型号，标签顺序取整页原文
    出现顺序，黑点落格即配对，斜纹格算不可读）。判定顺序按 B 的口径：
    任何已知错配 → reject；全对且无可疑格 → pass；无已知错配但存在不可
    读格（可能藏错配）→ ambiguous；申报配对所在格确认空白 → reject。
    """
    declared = _declared_components(context)
    if not declared:
        return _decision(
            "ambiguous", "applicable", "declared_components_unknown",
            "任务没有给出可判读的申报组件清单，无法逐项核对配对。", [],
        )
    pairs, hatched, refs, has_signal = _component_pair_facts(view, evidence_index)
    if not has_signal:
        arrow = _r050_arrow_pairs(context, evidence_index)
        grid = None if arrow is not None else _r050_grid_decode(context, evidence_index, declared)
        if arrow is not None:
            pairs, unreadable, refs = arrow
            if unreadable:
                hatched = [None]
        elif grid is not None:
            pairs, hatched_cells, refs = grid
            hatched = hatched_cells
        else:
            pairs, unreadable, refs = _component_pairs(context, evidence_index)
            if not pairs and not unreadable:
                return _decision(
                    "ambiguous", "applicable", "component_pairing_unknown",
                    "证明文件里只看到组件号与型号标签，没有可判读的组件—型号配对，"
                    "按证据不足处理（矩阵式组件表需要把黑点/单元格位置一并输出）。", refs,
                )
            if unreadable:
                hatched = [None]

    declared_map = {component: model for component, model in declared}
    mismatched = []
    undeclared = []
    for component, model in sorted(pairs.items()):
        if component not in declared_map:
            undeclared.append(component)
        elif model_key(declared_map[component]) != model_key(model):
            mismatched.append(
                "{}（申报 {} / 证明 {}）".format(component, declared_map[component], model)
            )
    if mismatched:
        return _decision(
            "reject", "applicable", "component_model_mismatch",
            "组件与型号配对不一致：{}；型号集合相同但对应到不同组件 ID 也不符合。".format(
                "、".join(mismatched)
            ),
            refs,
        )
    if undeclared:
        return _decision(
            "reject", "applicable", "component_undeclared",
            "证明文件多出申报清单里没有的组件：{}。".format("、".join(undeclared)), refs,
        )
    missing = [component for component in declared_map if component not in pairs]
    if missing and not hatched:
        return _decision(
            "reject", "applicable", "component_missing",
            "证明文件缺少申报组件：{}，要求逐项对应。".format("、".join(sorted(missing))), refs,
        )
    if hatched:
        if missing:
            return _decision(
                "ambiguous", "applicable", "component_model_unreadable",
                "存在斜纹（不可读）格，且申报组件 {} 没有配对记录，斜纹格可能隐藏"
                "缺失或错配的配对，无法确认逐项一致。".format("、".join(sorted(missing))),
                refs,
            )
        return _decision(
            "ambiguous", "applicable", "component_model_unreadable",
            "已读出的配对与申报一致，但矩阵存在斜纹（不可读）格，可能隐藏错配，"
            "无法确认逐项一致。", refs,
        )
    return _decision(
        "pass", "applicable", "components_match",
        "证明文件组件表与申报清单逐项一致（{} 项）。".format(len(declared_map)), refs,
    )


def _batch_int(value):
    text = normalize_text(value)
    if not text:
        return None
    text = text.lstrip("0") or "0"
    if not text.isdigit():
        return None
    return int(text)


def _judge_r051(context, view, evidence_index, artifact):
    """R051：包装数字批次号须落在证明给出的数字闭区间内。"""
    package = _package_field(
        context, view, evidence_index, ("batch_number",), ("批次号", "生产批次", "批号"),
    )
    if package["status"] != FACT_OBSERVED:
        if package["status"] == FACT_UNREADABLE:
            return _decision(
                "ambiguous", "applicable", "batch_number_unreadable",
                "包装批次号不可读，无法与证明区间比较。", package["refs"],
            )
        return _decision(
            "ambiguous", "applicable", "batch_number_unknown",
            "没有读到包装批次号，无法与证明区间比较。", package["refs"],
        )
    batch = _batch_int(package["value"])
    if batch is None:
        return _decision(
            "reject", "applicable", "batch_number_invalid",
            "包装批次号“{}”不是非负整数，本条只接受数字批次号。".format(package["value"]),
            package["refs"],
        )

    low_fact = _first_page_field(
        context, view, evidence_index, ("batch_min", "batch_number_min"), ("批次下限",),
    )
    high_fact = _first_page_field(
        context, view, evidence_index, ("batch_max", "batch_number_max"), ("批次上限",),
    )
    refs = package["refs"] + low_fact["refs"] + high_fact["refs"]
    if low_fact["status"] == FACT_OBSERVED and high_fact["status"] == FACT_OBSERVED:
        low, high = _batch_int(low_fact["value"]), _batch_int(high_fact["value"])
    else:
        low = high = None
        for text, evidence_id, _material_id in _side_segments(
                evidence_index, _certificate_materials(context)):
            match = _BATCH_RANGE.search(text)
            if match:
                low, high = int(match.group(1)), int(match.group(2))
                refs.append(evidence_id)
                break
    if low is None or high is None:
        return _decision(
            "ambiguous", "applicable", "batch_range_unknown",
            "证明文件没有给出可判读的批次号区间，无法判断包装批次号是否在区间内。", refs,
        )
    if low > high:
        return _decision(
            "reject", "applicable", "batch_range_invalid",
            "证明给出的批次区间下限 {} 大于上限 {}。".format(low, high), refs,
        )
    if not low <= batch <= high:
        return _decision(
            "reject", "applicable", "batch_out_of_range",
            "包装批次号 {} 不在证明给出的闭区间 [{}, {}] 内。".format(batch, low, high), refs,
        )
    return _decision(
        "pass", "applicable", "batch_in_range",
        "包装批次号 {} 落在证明给出的闭区间 [{}, {}] 内。".format(batch, low, high), refs,
    )


def _spec_key(value):
    text = normalize_text(value).lower().replace(" ", "")
    if not text:
        return ""
    match = re.match(r"^(\d+(?:\.\d+)?)([a-z\u4e00-\u9fff]+)$", text)
    if match is None:
        return text
    unit = _SPEC_UNITS.get(match.group(2), match.group(2))
    return match.group(1) + unit


def _certificate_spec_pairs(context, evidence_index):
    pairs = {}
    refs = []
    for text, evidence_id, _material_id in _side_segments(
            evidence_index, _certificate_materials(context)):
        match = _SPEC_PAIR.match(text.strip())
        if match is None:
            continue
        pairs[normalize_text(match.group("model"))] = match.group("spec")
        refs.append(evidence_id)
    return pairs, refs


def _judge_r052(context, view, evidence_index, artifact):
    """R052：申报型号对应的证明规格须等于包装规格，不得借用同文件另一型号的规格。"""
    declared_model = normalize_text(_metadata(context, "declared_model", "declaredModel"))
    if not declared_model:
        return _decision(
            "ambiguous", "applicable", "declared_model_unknown",
            "任务没有给出申报型号，无法定位对应的证明规格。", [],
        )
    package_spec = _package_field(
        context, view, evidence_index, ("spec", "package_spec", "net_content"), _SPEC_LABELS,
    )
    if package_spec["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "package_spec_unknown",
            "没有读到包装规格，无法与证明文件对照。", package_spec["refs"],
        )
    pairs, refs = _certificate_spec_pairs(context, evidence_index)
    refs = package_spec["refs"] + refs
    if not pairs:
        return _decision(
            "ambiguous", "applicable", "certificate_spec_table_unknown",
            "证明文件没有给出可判读的“型号—规格”对应表，无法核对申报型号的规格。", refs,
        )
    wanted = model_key(declared_model)
    declared_spec = next(
        (spec for model, spec in pairs.items() if model_key(model) == wanted), None,
    )
    if declared_spec is None:
        return _decision(
            "ambiguous", "applicable", "declared_spec_unknown",
            "证明文件的规格表里没有申报型号“{}”，无法确认其规格。".format(declared_model), refs,
        )
    package_key, declared_key = _spec_key(package_spec["value"]), _spec_key(declared_spec)
    if package_key == declared_key:
        return _decision(
            "pass", "applicable", "package_spec_matches",
            "包装规格“{}”与证明文件中申报型号的规格一致。".format(package_spec["value"]), refs,
        )
    borrowed = [
        model for model, spec in pairs.items()
        if model_key(model) != wanted and _spec_key(spec) == package_key
    ]
    if borrowed:
        return _decision(
            "reject", "applicable", "spec_borrowed_from_other_model",
            "包装规格“{}”对应的是证明文件中型号 {} 的规格，不是申报型号 {} 的规格。".format(
                package_spec["value"], "、".join(sorted(borrowed)), declared_model
            ),
            refs,
        )
    return _decision(
        "reject", "applicable", "package_spec_mismatch",
        "包装规格“{}”与证明文件申报型号规格“{}”不一致。".format(
            package_spec["value"], declared_spec
        ),
        refs,
    )


def _judge_r053(context, view, evidence_index, artifact):
    """R053：包装实拍图的主型号与材料编号须同时匹配证明附图可见字段。"""
    package_model = _package_field(
        context, view, evidence_index,
        ("model", "main_model"), ("型号", "主型号", "产品型号"),
    )
    package_number = _package_field(
        context, view, evidence_index,
        ("material_number",), ("材料编号", "材料号", "编号"),
    )
    appendix_model = _material_field_all(
        context, view, evidence_index, _certificate_materials(context),
        ("appendix_model", "reference_model"), _APPENDIX_MODEL_LABELS,
    )
    appendix_number = _material_field_all(
        context, view, evidence_index, _certificate_materials(context),
        ("appendix_material_number", "reference_material_number"), _APPENDIX_NUMBER_LABELS,
    )
    refs = package_model["refs"] + package_number["refs"] + appendix_model["refs"] + appendix_number["refs"]

    if package_model["status"] != FACT_OBSERVED or package_number["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "package_anchor_unknown",
            "包装实拍图上没有同时读到主型号与材料编号，无法与证明附图对照。", refs,
        )
    if appendix_model["status"] != FACT_OBSERVED or appendix_number["status"] != FACT_OBSERVED:
        if (appendix_model["status"] == FACT_UNREADABLE
                or appendix_number["status"] == FACT_UNREADABLE):
            code = "appendix_anchor_unreadable"
            reason = "证明附图的型号或材料编号不可读，无法完成文字锚点比对。"
        else:
            code = "appendix_anchor_missing"
            reason = "证明附图没有可判读的型号与材料编号字段，只有图案或版式不构成锚点。"
        return _decision("ambiguous", "applicable", code, reason, refs)

    model_ok = model_key(appendix_model["value"]) == model_key(package_model["value"])
    number_ok = normalize_text(appendix_number["value"]) == normalize_text(package_number["value"])
    if model_ok and number_ok:
        return _decision(
            "pass", "applicable", "appendix_anchor_matches",
            "包装主型号“{}”与材料编号“{}”均与证明附图可见字段一致。".format(
                package_model["value"], package_number["value"]
            ),
            refs,
        )
    problems = []
    if not model_ok:
        problems.append("型号（包装 {} / 附图 {}）".format(
            package_model["value"], appendix_model["value"]))
    if not number_ok:
        problems.append("材料编号（包装 {} / 附图 {}）".format(
            package_number["value"], appendix_number["value"]))
    return _decision(
        "reject", "applicable", "appendix_anchor_mismatch",
        "包装与证明附图的文字锚点不一致：{}。".format("、".join(problems)), refs,
    )


def _judge_r054(context, view, evidence_index, artifact):
    """R054：同号且均未作废的两份证明，联系方不同则 ambiguous，不自行选最新。"""
    materials = _certificate_materials(context)
    if len(materials) < 2:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "只提交了一份证明文件，本条“同号两份证明”的前提不成立，规则不施加约束。", [],
        )
    numbers = {}
    parties = {}
    voided = set()
    refs = []
    for item in materials:
        material_id = item["material_id"]
        number = _material_field(
            view, evidence_index, material_id,
            ("certificate_no", "material_number"), _CERTIFICATE_NUMBER_LABELS,
        )
        party = _material_field(view, evidence_index, material_id, ("contact_party",), _CONTACT_LABELS)
        refs.extend(number["refs"] + party["refs"])
        if number["status"] == FACT_OBSERVED:
            numbers[material_id] = number["value"]
        if party["status"] == FACT_OBSERVED:
            parties[material_id] = party["value"]
        for fact in view["facts"].get("void_mark") or []:
            if fact.get("status") != FACT_OBSERVED:
                continue
            owners = _fact_material_ids(fact, evidence_index)
            if owners and material_id not in owners:
                continue
            if as_bool(fact.get("value")) is True:
                voided.add(material_id)
    valid = [material_id for material_id in numbers if material_id not in voided]
    groups = {}
    for material_id in valid:
        groups.setdefault(normalize_text(numbers[material_id]), []).append(material_id)
    same_number = {number: ids for number, ids in groups.items() if len(ids) > 1}
    if not same_number:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "没有两份材料编号相同的有效证明文件，本条前提不成立，规则不施加约束。", refs,
        )
    for number, ids in sorted(same_number.items()):
        known = [parties[material_id] for material_id in ids if material_id in parties]
        if len({normalize_text(party) for party in known}) > 1:
            return _decision(
                "ambiguous", "applicable", "contact_party_conflict",
                "材料编号“{}”的两份证明联系方分别为 {}，无法确定以哪一份为准，"
                "也不应自行选择最新上传的文件。".format(number, "、".join(known)), refs,
            )
        if len(known) != len(ids):
            return _decision(
                "ambiguous", "applicable", "contact_party_unknown",
                "材料编号“{}”的两份证明中联系方读取不全，无法确认是否冲突。".format(number),
                refs,
            )
    return _decision(
        "pass", "applicable", "contact_party_consistent",
        "同号证明文件的联系方一致，未出现主体冲突。", refs,
    )


# ---------------------------------------------------------------------------
# F06 警示与说明内容（R031–R036）
#
# B 目前没有为这些句子发类型化 key，整族都从包装/说明材料的 OCR 行文本恢复。
# 文本有两种视图：compacted（去掉全部空白，汉字词组允许字符间换行）与
# spaced（空白压成一个空格，供“Keep dry”这种必须保留空格的英文精确匹配）。
# ---------------------------------------------------------------------------

_F06_ROLES = ("package_photos", "instruction_photos")
_F06_COMPACT = re.compile(r"\s+")
_F06_SPACED = re.compile(r"\s+")
_PRACTICE_NOTICE = "仅供练习使用"
_INDOOR_ONLY = "仅供室内使用"
_OUTDOOR_LONG = "适合室外长期放置"
_STEP_NAMES = ("连接底座", "固定主体", "检查连接")
_STEP_RE = re.compile(r"(\d+)\s*(连接底座|固定主体|检查连接)")
_DETACH_GOOD = ("使用时不可拆卸", "收纳时可拆卸")
_DETACH_BAD = ("使用时可拆卸", "收纳时不可拆卸")
_KEEP_DRY_CN = "保持干燥"
_KEEP_DRY_EN = "Keep dry"
_UPRIGHT_NOTICE = "请勿倒置"


def _f06_text(evidence_index, roles, context):
    """Read the warning-text surface of one unit.

    Returns ``(compacted, spaced, unreadable, refs)``: compacted drops all
    whitespace (so Chinese phrases may wrap lines), spaced collapses runs of
    whitespace to a single space (so ``Keep dry`` keeps its inner space).
    Lines containing a mask marker are not added to either text but set the
    ``unreadable`` flag.
    """
    material_ids = _materials_with_role(context, roles)
    refs = _material_refs(evidence_index, material_ids)
    compacted_parts = []
    spaced_parts = []
    unreadable = False
    for ref in refs:
        item = evidence_index.get(ref)
        text = item.get("evidence_text") if isinstance(item, dict) else None
        if not isinstance(text, str):
            continue
        for segment in _split_field_segments(text.strip()):
            if not segment or _is_unreadable(segment):
                unreadable = True
                continue
            segment = normalize_text(segment)
            compacted_parts.append(_F06_COMPACT.sub("", segment))
            spaced_parts.append(_F06_SPACED.sub(" ", segment).strip())
    return "".join(compacted_parts), " ".join(spaced_parts), unreadable, refs


def _judge_r031(context, view, evidence_index, artifact):
    """R031：包装须完整出现“仅供练习使用”六个汉字，缺字/同音/只写“练习用”不符合。"""
    compacted, _spaced, unreadable, refs = _f06_text(evidence_index, _F06_ROLES, context)
    if _PRACTICE_NOTICE in compacted:
        return _decision(
            "pass", "applicable", "practice_notice_complete",
            "包装完整出现“仅供练习使用”六个汉字。", refs,
        )
    incomplete = (
        "练习用" in compacted
        or "仅供练习" in compacted
        or "练习使" in compacted
        or ("练习" in compacted and "使用" in compacted)
        or ("仅供" in compacted and "使用" in compacted)
    )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "practice_notice_unreadable",
            "包装警示文字存在不可读部分，无法确认“仅供练习使用”是否完整出现。", refs,
        )
    if incomplete:
        return _decision(
            "reject", "applicable", "practice_notice_incomplete",
            "包装出现“练习用”等字样但没有完整给出“仅供练习使用”六个汉字，"
            "缺字、同音替换或缩写都不符合。", refs,
        )
    return _decision(
        "reject", "applicable", "practice_notice_missing",
        "包装没有出现“仅供练习使用”六个汉字。", refs,
    )


def _judge_r032(context, view, evidence_index, artifact):
    """R032：同一包装不得同时出现“仅供室内使用”与“适合室外长期放置”。"""
    compacted, _spaced, unreadable, refs = _f06_text(evidence_index, _F06_ROLES, context)
    indoor = _INDOOR_ONLY in compacted
    outdoor = _OUTDOOR_LONG in compacted
    if indoor and outdoor:
        return _decision(
            "reject", "applicable", "usage_statement_conflict",
            "同一包装同时明确出现“仅供室内使用”与“适合室外长期放置”，"
            "两句均明确可见即判为不符合，不以字号大小决定优先级。", refs,
        )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "usage_statement_unreadable",
            "包装警示文字存在不可读部分，无法确认限制性文案是否互相矛盾。", refs,
        )
    return _decision(
        "pass", "applicable", "usage_statements_consistent",
        "包装的限制性文案没有同时出现互相矛盾的两句。", refs,
    )


def _judge_r033(context, view, evidence_index, artifact):
    """R033：组装说明须按顺序标明 1 连接底座、2 固定主体、3 检查连接。"""
    compacted, _spaced, unreadable, refs = _f06_text(evidence_index, _F06_ROLES, context)
    matches = [(m.group(1), m.group(2)) for m in _STEP_RE.finditer(compacted)]
    names = [name for _number, name in matches]
    missing = [name for name in _STEP_NAMES if name not in names]
    if missing and unreadable:
        return _decision(
            "ambiguous", "applicable", "steps_unreadable",
            "组装说明存在不可读部分，无法确认缺少的步骤 {} 是否被遮挡。".format(
                "、".join(missing)
            ),
            refs,
        )
    if missing:
        return _decision(
            "reject", "applicable", "step_missing",
            "组装说明缺少步骤：{}。".format("、".join(missing)), refs,
        )
    numbers = [number for number, _name in matches]
    if len(set(numbers)) != len(numbers):
        return _decision(
            "reject", "applicable", "step_number_duplicated",
            "组装步骤出现重复编号，不符合“1 连接底座、2 固定主体、3 检查连接”的标明要求。",
            refs,
        )
    if any(number not in ("1", "2", "3") for number in numbers):
        return _decision(
            "reject", "applicable", "step_number_invalid",
            "组装步骤编号不是 1/2/3，不符合按顺序标明的要求。", refs,
        )
    order = []
    for _number, name in matches:
        if name not in order:
            order.append(name)
    if order != list(_STEP_NAMES):
        return _decision(
            "reject", "applicable", "step_order_reversed",
            "组装步骤次序颠倒：实际顺序为 {}。".format("、".join(order)), refs,
        )
    return _decision(
        "pass", "applicable", "steps_in_order",
        "组装说明按顺序标明“1 连接底座”“2 固定主体”“3 检查连接”。", refs,
    )


def _judge_r034(context, view, evidence_index, artifact):
    """R034：申报可在收纳状态拆卸的商品，须同时给出两种拆卸说明，不得互换。"""
    flag = _metadata(context, "declared_detachable", "detachable_in_storage",
                     "can_detach_in_storage")
    if flag is None:
        return _decision(
            "ambiguous", "applicable", "detachable_declaration_unknown",
            "申报没有给出“是否可在收纳状态拆卸”的字段，无法确认本条是否适用。", [],
        )
    if isinstance(flag, bool):
        detachable = flag
    else:
        detachable = as_bool(flag)
    if detachable is not True:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "申报明确不可在收纳状态拆卸，本条不适用，规则不施加约束。", [],
        )
    compacted, _spaced, unreadable, refs = _f06_text(evidence_index, _F06_ROLES, context)
    good1 = _DETACH_GOOD[0] in compacted
    good2 = _DETACH_GOOD[1] in compacted
    if good1 and good2:
        return _decision(
            "pass", "applicable", "detachable_notice_complete",
            "说明同时给出“使用时不可拆卸”和“收纳时可拆卸”。", refs,
        )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "detachable_notice_unreadable",
            "说明存在不可读部分，无法确认两条拆卸条件是否完整给出。", refs,
        )
    if _DETACH_BAD[0] in compacted or _DETACH_BAD[1] in compacted:
        return _decision(
            "reject", "applicable", "detachable_notice_swapped",
            "说明把两条拆卸条件互换（应为“使用时不可拆卸”和“收纳时可拆卸”）。", refs,
        )
    return _decision(
        "reject", "applicable", "detachable_notice_missing",
        "说明没有同时给出“使用时不可拆卸”和“收纳时可拆卸”。", refs,
    )


def _judge_r035(context, view, evidence_index, artifact):
    """R035：关键句须与 language_mode 一致；英文按原文精确比较大小写。"""
    mode = _metadata(context, "language_mode")
    if not isinstance(mode, str) or not mode.strip():
        return _decision(
            "ambiguous", "applicable", "language_mode_unknown",
            "任务没有给出 language_mode，无法确认需要哪种语言的关键句。", [],
        )
    mode = normalize_text(mode)
    compacted, spaced, unreadable, refs = _f06_text(evidence_index, _F06_ROLES, context)
    cn = _KEEP_DRY_CN in compacted
    en = _KEEP_DRY_EN in spaced
    if mode == "中文":
        if cn:
            return _decision("pass", "applicable", "statement_present",
                             "中文关键句“保持干燥”存在。", refs)
        if unreadable:
            return _decision("ambiguous", "applicable", "statement_unreadable",
                             "关键句区域不可读，无法确认“保持干燥”是否存在。", refs)
        return _decision("reject", "applicable", "statement_missing",
                         "language_mode 为中文但没有出现“保持干燥”。", refs)
    if mode == "英文":
        if en:
            return _decision("pass", "applicable", "statement_present",
                             "英文关键句“Keep dry”存在且大小写与原文一致。", refs)
        if unreadable:
            return _decision("ambiguous", "applicable", "statement_unreadable",
                             "关键句区域不可读，无法确认“Keep dry”是否存在。", refs)
        return _decision(
            "reject", "applicable", "statement_missing",
            "language_mode 为英文但没有按原文大小写精确出现“Keep dry”，"
            "中文或其他写法不能代替。", refs,
        )
    if mode == "双语":
        if cn and en:
            return _decision("pass", "applicable", "statement_present",
                             "“保持干燥”与“Keep dry”两句都存在。", refs)
        if unreadable:
            return _decision("ambiguous", "applicable", "statement_unreadable",
                             "关键句区域不可读，无法确认两个语言版本是否都存在。", refs)
        return _decision("reject", "applicable", "statement_missing",
                         "language_mode 为双语但“保持干燥”与“Keep dry”没有同时出现。", refs)
    return _decision(
        "ambiguous", "applicable", "language_mode_unknown",
        "language_mode 取值“{}”不是中文/英文/双语之一，无法确认需要哪种语言的关键句。".format(mode),
        [],
    )


def _judge_r036(context, view, evidence_index, artifact):
    """R036：需要“请勿倒置”的包装不得只写“请倒置”或“倒置”。"""
    compacted, _spaced, unreadable, refs = _f06_text(evidence_index, _F06_ROLES, context)
    if _UPRIGHT_NOTICE in compacted:
        return _decision(
            "pass", "applicable", "negation_preserved",
            "包装完整出现“请勿倒置”，否定词保留。", refs,
        )
    if "请倒置" in compacted or "倒置" in compacted:
        return _decision(
            "reject", "applicable", "negation_missing",
            "包装只出现“请倒置”/“倒置”，明确缺少否定词“勿”。", refs,
        )
    if unreadable:
        return _decision(
            "ambiguous", "applicable", "negation_unreadable",
            "警示文字存在不可读部分，无法确认否定词“勿”是否被遮挡。", refs,
        )
    return _decision(
        "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
        "包装没有出现任何“倒置”提示，本条“需要请勿倒置”的前提不成立，规则不施加约束。",
        refs,
    )


# ---------------------------------------------------------------------------
# F05 图形标志（R025–R030）
#
# 这些规则的判定对象是图上的几何标志，不是文字。B 的抽取只给行文本，所以本段
# 直接用 ``team_a_graphics`` 读材料图片（pipeline 在 context 里注入
# ``_material_root``）；A 自己测出来的标志以 ``evidence_items`` 形式带自己的
# bbox 回传，官方协议允许 evidence 自带 bbox 与任意 fact 文案。
# ---------------------------------------------------------------------------

_F05_MIN_MARK_BOX = {"circle": 26, "triangle": 36, "square": 22, "star": 16, "dot": 7}


def _f05_root(context):
    root = context.get("_material_root")
    return root if isinstance(root, str) and root else None


def _f05_images(context):
    """分析本单元包装侧材料，返回 ``[{material_id, page_index, analysis}]``。"""
    root = _f05_root(context)
    if root is None or team_a_graphics is None:
        return []
    images = []
    for material in context.get("materials") or []:
        if not isinstance(material, dict) or material.get("role") not in _PACKAGE_ROLES:
            continue
        relative = material.get("relative_path")
        if not isinstance(relative, str) or not relative:
            continue
        result = team_a_graphics.analyze(os.path.join(root, relative))
        if result is None:
            continue
        images.append({
            "material_id": material.get("material_id"),
            "page_index": material.get("page_index"),
            "analysis": result,
        })
    return images


def _f05_region(image):
    """承载标志的标签区：除整页外框之外最大的方形框。"""
    analysis = image["analysis"]
    width = analysis["width"]
    squares = [
        mark
        for mark in team_a_graphics.marks_of(analysis, "square_ring")
        if min(mark["box"]) >= 40
    ]
    squares.sort(key=lambda mark: mark["box"][0] * mark["box"][1], reverse=True)
    for square in squares:
        if square["box"][0] < width * 0.95:
            return square
    return squares[0] if squares else None


def _f05_marks(image, kind, min_box=0, region=None):
    marks = team_a_graphics.marks_of(image["analysis"], kind, min_box)
    if region is None:
        return marks
    rx0, ry0, rx1, ry1 = region["pixels"]
    inside = []
    for mark in marks:
        # A mark must sit *inside* the label region, not merely have its centre
        # there: the page border is a big square ring whose centre happens to
        # fall inside every label frame. Compare pixel boxes.
        mx0, my0, mx1, my1 = mark["pixels"]
        if mx0 < rx0 or my0 < ry0 or mx1 > rx1 or my1 > ry1:
            continue
        inside.append(mark)
    return inside


def _f05_item(image, fact, mark=None):
    item = {"material_id": image["material_id"], "page_index": image["page_index"], "fact": fact}
    if mark is not None:
        item["bbox"] = mark["bbox"]
    return item


def _f05_box_text(mark):
    x0, y0, x1, y1 = mark["bbox"]
    return "bbox=[%.3f,%.3f,%.3f,%.3f]" % (x0, y0, x1, y1)


def _f05_hole_marks(image, ring):
    """Ring 内部包围区里的其它符号（R025/R026 用它判“圆内有字/点”。"""
    found = []
    for mark in image["analysis"]["marks"]:
        if mark is ring:
            continue
        x, y = team_a_graphics.center(mark)
        if team_a_graphics.hole_contains(ring, x, y):
            found.append(mark)
    return found


def _f05_largest(marks):
    if not marks:
        return None
    return max(marks, key=lambda mark: mark["box"][0] * mark["box"][1])


def _f05_declared_mark(context):
    value = _metadata(context, "declared_mark_type", "mark_type")
    return normalize_text(str(value)) if value is not None else ""


def _judge_r025(context, view, evidence_index, artifact):
    images = _f05_images(context)
    if not images:
        return _decision(
            "ambiguous", "applicable", "graphics_evidence_unavailable",
            "没有读到可分析的包装图片，无法核验圆标。", [],
        )
    circles, solids, vague = [], [], []
    for image in images:
        region = _f05_region(image)
        if region is None:
            continue
        circles.extend(_f05_marks(image, "circle_ring", _F05_MIN_MARK_BOX["circle"], region))
        solids.extend(_f05_marks(image, "solid", 18, region))
        vague.extend(_f05_marks(image, "ring", _F05_MIN_MARK_BOX["circle"], region))
    if circles:
        circle = _f05_largest(circles)
        image = next(item for item in images if circle in item["analysis"]["marks"])
        inner = _f05_hole_marks(image, circle)
        if inner:
            return _decision(
                "reject", "applicable", "hollow_circle_contains_text",
                "圆标内部还有其它可见内容，不符合“闭合空心圆、圆内不得有文字”。",
                [], evidence_items=[_f05_item(image, "圆标：圆内有内容 " + _f05_box_text(circle), circle)],
            )
        return _decision(
            "pass", "applicable", "hollow_circle_complete",
            "包装展示了闭合空心圆，圆内没有文字。",
            [], evidence_items=[_f05_item(image, "圆标：闭合空心圆 " + _f05_box_text(circle), circle)],
        )
    if solids:
        solid = _f05_largest(solids)
        image = next(item for item in images if solid in item["analysis"]["marks"])
        return _decision(
            "reject", "applicable", "solid_circle",
            "包装上的圆标是实心圆，不是闭合空心圆。",
            [], evidence_items=[_f05_item(image, "圆标：实心圆 " + _f05_box_text(solid), solid)],
        )
    if vague:
        mark = _f05_largest(vague)
        return _decision(
            "ambiguous", "applicable", "circle_shape_uncertain",
            "检测到近似圆形轮廓，但无法确认是否闭合空心圆。",
            [], evidence_items=[_f05_item(images[0], "圆标：轮廓不确定 " + _f05_box_text(mark), mark)],
        )
    return _decision(
        "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
        "包装上没有出现圆标，本条“申报使用圆标”的前提不成立，规则不施加约束。", [],
    )


def _judge_r026(context, view, evidence_index, artifact):
    images = _f05_images(context)
    if not images:
        return _decision(
            "ambiguous", "applicable", "graphics_evidence_unavailable",
            "没有读到可分析的包装图片，无法核验三角点标。", [],
        )
    triangles, dots = [], []
    for image in images:
        region = _f05_region(image)
        if region is None:
            continue
        triangles.extend(_f05_marks(image, "triangle_ring", _F05_MIN_MARK_BOX["triangle"], region))
        dots.extend(_f05_marks(image, "solid", _F05_MIN_MARK_BOX["dot"], region))
    if not triangles:
        if dots:
            return _decision(
                "ambiguous", "applicable", "triangle_uncertain",
                "检测到点状符号但没有闭合三角形边框，无法确认三角点标结构。", [],
            )
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "包装上没有出现三角点标，规则不施加约束。", [],
        )
    triangle = _f05_largest(triangles)
    image = next(item for item in images if triangle in item["analysis"]["marks"])
    inner = [mark for mark in _f05_hole_marks(image, triangle) if mark["kind"] == "solid"]
    if len(inner) == 1:
        return _decision(
            "pass", "applicable", "triangle_dot_complete",
            "三角点标由闭合三角形边框和框内一个实心点组成。",
            [], evidence_items=[_f05_item(image, "三角点标：闭合三角+框内 1 点 " + _f05_box_text(triangle), triangle)],
        )
    if len(inner) > 1:
        return _decision(
            "reject", "applicable", "multiple_dots",
            "三角点标框内有 %d 个点，规则要求框内恰好一个实心点。" % len(inner),
            [], evidence_items=[_f05_item(image, "三角点标：框内 %d 点" % len(inner), triangle)],
        )
    outside = [mark for mark in dots if mark not in inner]
    if outside:
        dot = _f05_largest(outside)
        return _decision(
            "reject", "applicable", "dot_outside_triangle",
            "实心点不在三角形边框内。",
            [], evidence_items=[_f05_item(image, "三角点标：点在框外 " + _f05_box_text(dot), dot)],
        )
    return _decision(
        "reject", "applicable", "dot_missing",
        "三角形边框内没有实心点，三角点标结构不完整。",
        [], evidence_items=[_f05_item(image, "三角点标：框内无点 " + _f05_box_text(triangle), triangle)],
    )


def _judge_r027(context, view, evidence_index, artifact):
    images = _f05_images(context)
    if not images:
        return _decision(
            "ambiguous", "applicable", "graphics_evidence_unavailable",
            "没有读到可分析的包装图片，无法核验成对图标次序。", [],
        )
    circles, squares = [], []
    for image in images:
        region = _f05_region(image)
        if region is None:
            continue
        circles.extend(_f05_marks(image, "circle_ring", _F05_MIN_MARK_BOX["circle"], region))
        squares.extend(
            mark
            for mark in _f05_marks(image, "square_ring", _F05_MIN_MARK_BOX["square"], region)
            if mark is not region
        )
    if not circles and not squares:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "包装上没有出现圆标或方标，规则不施加约束。", [],
        )
    if not circles or not squares:
        present = "圆标" if circles else "方标"
        return _decision(
            "reject", "applicable", "paired_marks_missing",
            "包装正视图只有%s，规则要求圆标与方标同时出现。" % present, [],
        )
    circle = _f05_largest(circles)
    square = _f05_largest(squares)
    image = next(item for item in images if circle in item["analysis"]["marks"])
    circle_x, circle_y = team_a_graphics.center(circle)
    square_x, square_y = team_a_graphics.center(square)
    items = [
        _f05_item(image, "圆标 " + _f05_box_text(circle), circle),
        _f05_item(image, "方标 " + _f05_box_text(square), square),
    ]
    if circle_x < square_x:
        return _decision(
            "pass", "applicable", "circle_left_of_square",
            "圆标与方标同时出现，圆标中心位于方标中心左侧。", [], evidence_items=items,
        )
    return _decision(
        "reject", "applicable", "circle_not_left_of_square",
        "圆标中心没有位于方标中心左侧（上下排列或左右次序相反）。", [], evidence_items=items,
    )


def _judge_r028(context, view, evidence_index, artifact):
    declared = _metadata(context, "declared_color_version", "declared_color_name", "color_version")
    expected = None
    if declared is not None:
        text = normalize_text(str(declared)).lower()
        if "蓝" in text or "blue" in text:
            expected = "blue"
        elif "黄" in text or "yellow" in text:
            expected = "yellow"
    if expected is None:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "任务没有声明蓝版或黄版，规则不施加约束。", [],
        )
    images = _f05_images(context)
    if not images:
        return _decision(
            "ambiguous", "applicable", "graphics_evidence_unavailable",
            "没有读到可分析的包装图片，无法核验颜色编码。", [],
        )
    if str(_metadata(context, "image_color_mode") or "").lower() == "grayscale":
        return _decision(
            "ambiguous", "applicable", "color_undetermined",
            "任务标注为黑白照片，无法判断圆点颜色。", [],
        )
    dots, colors = [], []
    for image in images:
        region = _f05_region(image)
        if region is None:
            continue
        for mark in _f05_marks(image, "solid", 8, region):
            color = team_a_graphics.color_name(team_a_graphics.mean_color(image["analysis"], mark))
            if color in ("blue", "yellow", "other"):
                dots.append((image, mark, color))
                colors.append(color)
    if not dots:
        return _decision(
            "reject", "applicable", "color_dot_missing",
            "标识区没有找到彩色圆点，无法满足“%s须包含%s色圆点”。"
            % ("蓝版" if expected == "blue" else "黄版", "蓝" if expected == "blue" else "黄"),
            [],
        )
    matches = [entry for entry in dots if entry[2] == expected]
    if matches:
        image, mark, _ = matches[0]
        return _decision(
            "pass", "applicable", "color_dot_matches",
            "标识区包含与声明版本一致的%s色圆点。" % ("蓝" if expected == "blue" else "黄"),
            [], evidence_items=[_f05_item(image, "颜色编码：%s 色圆点" % expected, mark)],
        )
    if all(color == "gray" for color in colors) or not colors:
        return _decision(
            "ambiguous", "applicable", "color_undetermined",
            "圆点在图片中是灰阶，无法判断实际颜色。", [],
        )
    image, mark, color = dots[0]
    return _decision(
        "reject", "applicable", "color_dot_mismatch",
        "圆点颜色为%s，与声明的%s版不一致。" % (color, "蓝" if expected == "blue" else "黄"),
        [], evidence_items=[_f05_item(image, "颜色编码：%s 色圆点" % color, mark)],
    )


def _judge_r029(context, view, evidence_index, artifact):
    images = _f05_images(context)
    if not images:
        return _decision(
            "ambiguous", "applicable", "graphics_evidence_unavailable",
            "没有读到可分析的包装图片，无法核验图标数量。", [],
        )
    stars = []
    for image in images:
        region = _f05_region(image)
        if region is None:
            continue
        stars.extend(
            mark
            for mark in _f05_marks(image, "star", _F05_MIN_MARK_BOX["star"], region)
            if mark["area"] >= 120
        )
    if len(stars) == 3:
        image = next(item for item in images if stars[0] in item["analysis"]["marks"])
        return _decision(
            "pass", "applicable", "three_stars",
            "包装正面恰好出现三个实心星形标志。",
            [], evidence_items=[_f05_item(image, "图标数量：3 个实心星形", stars[0])],
        )
    if stars:
        return _decision(
            "reject", "applicable", "star_count_mismatch",
            "包装正面检测到 %d 个实心星形标志，规则要求恰好三个。" % len(stars), [],
        )
    return _decision(
        "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
        "包装上没有出现星形标志，规则不施加约束。", [],
    )


def _judge_r030(context, view, evidence_index, artifact):
    views = _metadata(context, "is_standard_front_view")
    images = _f05_images(context)
    if not images:
        return _decision(
            "ambiguous", "applicable", "graphics_evidence_unavailable",
            "没有读到可分析的包装图片，无法测量标志相对高度。", [],
        )
    marker = None
    image = None
    for candidate in images:
        region = _f05_region(candidate)
        if region is None:
            continue
        pool = (
            _f05_marks(candidate, "triangle_ring", 30, region)
            + _f05_marks(candidate, "circle_ring", 26, region)
            + [mark for mark in _f05_marks(candidate, "star", 16, region) if mark["area"] >= 120]
        )
        if pool:
            marker = _f05_largest(pool)
            image = candidate
            break
    if marker is None:
        return _decision(
            "ambiguous", "applicable", "marker_measurement_unavailable",
            "没有找到可用作“练习标志”的图形，无法测量相对高度。", [],
        )
    if views is False:
        return _decision(
            "ambiguous", "applicable", "non_standard_view",
            "任务标注该图不是标准正视图，无法判定比例。", [],
        )
    text_height = None
    for evidence in (view or {}).get("evidence_for_height") or []:
        text_height = evidence
        break
    if text_height is None:
        text_height = _f05_text_height(view, evidence_index, image["material_id"])
    if not text_height:
        return _decision(
            "ambiguous", "applicable", "text_height_unknown",
            "缺少同组型号文字的可用高度，无法计算 1.5 倍比例。", [],
        )
    marker_height = marker["bbox"][3] - marker["bbox"][1]
    ratio = marker_height / text_height if text_height else 0.0
    item = _f05_item(image, "标志高度 %.3f / 文字高度 %.3f" % (marker_height, text_height), marker)
    if ratio >= 1.5 - 1e-6:
        return _decision(
            "pass", "applicable", "mark_height_ok",
            "标志高度为文字字符高度的 %.2f 倍，不小于 1.5 倍。" % ratio, [],
            evidence_items=[item],
        )
    return _decision(
        "reject", "applicable", "mark_too_small",
        "标志高度只有文字字符高度的 %.2f 倍，小于 1.5 倍。" % ratio, [],
        evidence_items=[item],
    )


def _f05_text_height(view, evidence_index, material_id):
    """型号文字行的高度（归一化），来自 B 的 evidence bbox。"""
    best = None
    for evidence_id, evidence in (evidence_index or {}).items():
        if not isinstance(evidence, dict):
            continue
        if evidence.get("material_id") != material_id:
            continue
        bbox = evidence.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        text = evidence.get("evidence_text") or ""
        if "型号" not in text:
            continue
        try:
            height = float(bbox[3]) - float(bbox[1])
        except (TypeError, ValueError):
            continue
        if height > 0 and (best is None or height > best):
            best = height
    return best



# ---------------------------------------------------------------------------
# F04 标签位置与载体（R019–R024）
#
# 这一族判的是“字段印在哪里”：材料属于哪个检查面（material_context.face_id）、
# 属于哪类材料（role）、字段框的归一化坐标（evidence.bbox），以及任务标明的
# 开封切线（metadata.opening_cut_lines / opening_edges）。
# 三个约定：
#   * 位置类结论只从证据里已有的坐标与材料上下文推导，不从图片内容猜比例；
#   * 任务没给的前提分别处理：正面视图未提交、尺寸缺失、切线缺失、练习场景缺失
#     按 ambiguous 或 not_applicable 处理，规则原文写明的那一种照原文；
#   * “同一张标签”先用对象层（facts[].object_id -> objects[].kind），没有对象层
#     再退回 B 的 same_label 关系事实，两者都没有才 ambiguous。
# ---------------------------------------------------------------------------

_MAIN_MODEL_LABELS = ("型号", "主型号", "产品型号", "Model")
_SERIAL_LABELS = ("序列号", "序列码", "序列编号", "SN", "S/N", "Serial")
_PRACTICE_MARK_WORDS = ("练习", "PRACTICE", "Practice")
_FACE_CN = {
    "front": "正面",
    "back": "背面",
    "left": "左侧",
    "right": "右侧",
    "side": "侧面",
    "top": "顶面",
    "bottom": "底面",
}
_CARRIER_TAG_WORDS = ("附签", "吊牌", "挂签", "挂牌", "attached_tag", "tag")
_CARRIER_OUTER_WORDS = ("外包装", "外箱", "包装盒", "包装袋", "outer_package", "outer", "package")


def _refs_materials(evidence_index, refs):
    """Evidence refs -> the materials they came from, in first-seen order."""
    found = []
    for ref in refs:
        item = evidence_index.get(ref)
        if isinstance(item, dict):
            material_id = item.get("material_id")
            if isinstance(material_id, str) and material_id and material_id not in found:
                found.append(material_id)
    return found


def _material_roles_of(context, material_ids):
    role_map = _role_map(context)
    return {role_map[material_id] for material_id in material_ids if material_id in role_map}


def _bbox_tuple(value):
    """Normalized ``[x0, y0, x1, y1]`` -> ``(x0, y0, x1, y1)`` with sorted corners."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _bbox_of(evidence_index, evidence_id):
    item = evidence_index.get(evidence_id)
    if not isinstance(item, dict):
        return None
    return _bbox_tuple(item.get("bbox"))


def _field_boxes(view, evidence_index, keys, labels):
    """Read a field and pair every observed value with the bboxes behind it."""
    field = _field(view, evidence_index, keys, labels)
    boxes = []
    for ref in field["refs"]:
        box = _bbox_of(evidence_index, ref)
        if box is not None:
            boxes.append((box, ref))
    return field, boxes


def _segment_hits_rect(rect, start, end):
    """Liang–Barsky：线段与轴对齐矩形是否相交（含端点落在矩形内）。"""
    x0, y0, x1, y1 = rect
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    low, high = 0.0, 1.0
    for edge, offset in (
        (-dx, start[0] - x0),
        (dx, x1 - start[0]),
        (-dy, start[1] - y0),
        (dy, y1 - start[1]),
    ):
        if edge == 0:
            if offset < 0:
                return False
            continue
        ratio = offset / edge
        if edge < 0:
            low = max(low, ratio)
        else:
            high = min(high, ratio)
        if low > high:
            return False
    return True


def _point_tuple(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        return (float(value[0]), float(value[1]))
    except (TypeError, ValueError):
        return None


def _cut_lines(context):
    """Task-declared opening cut lines: ``[(material_id, start, end)]``."""
    raw = _metadata(context, "opening_cut_lines", "opening_edges", "cut_lines")
    lines = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        points = item.get("endpoints") or item.get("points")
        start = end = None
        if isinstance(points, (list, tuple)) and len(points) == 2:
            start, end = points[0], points[1]
        else:
            start = item.get("start") or item.get("from") or item.get("p1")
            end = item.get("end") or item.get("to") or item.get("p2")
        first, second = _point_tuple(start), _point_tuple(end)
        if first is None or second is None:
            continue
        material_id = item.get("material_id")
        lines.append((material_id if isinstance(material_id, str) else None, first, second))
    return lines


def _carrier_value(view):
    """B 的载体结论：``attached_tag`` / ``outer_package`` / ``conflict`` / ``None``."""
    values = set()
    for fact in view["facts"].get("carrier") or []:
        if fact.get("status") != FACT_OBSERVED:
            continue
        text = normalize_text(fact.get("value")).lower()
        if not text:
            continue
        if any(word in text for word in _CARRIER_TAG_WORDS):
            values.add("attached_tag")
        elif any(word in text for word in _CARRIER_OUTER_WORDS):
            values.add("outer_package")
    if values:
        return values.pop() if len(values) == 1 else "conflict"
    objects = view["objects"] or {}
    for relation in view["relations"] or []:
        if relation.get("kind") != "label_on_carrier":
            continue
        if relation.get("status") != "observed":
            continue
        kind = objects.get(relation.get("to_object_id"))
        if kind == "tag":
            values.add("attached_tag")
        elif kind == "package":
            values.add("outer_package")
    if not values:
        return None
    return values.pop() if len(values) == 1 else "conflict"


def _same_label_signal(view):
    """对象层 / same_label 事实给出的“同标签”结论：True / False / None。"""
    flags = []
    for fact in view["facts"].get("same_label") or []:
        if fact.get("status") != FACT_OBSERVED:
            continue
        flag = as_bool(fact.get("value"))
        if flag is not None:
            flags.append(flag)
    if flags:
        return all(flags)

    objects = view["objects"] or {}
    labels = {object_id for object_id, kind in objects.items() if kind in ("label", "tag")}
    if not labels:
        return None
    model_objects = set()
    number_objects = set()
    for fact in view["facts"].get("model") or []:
        if fact.get("status") == FACT_OBSERVED and fact.get("object_id") in labels:
            model_objects.add(fact["object_id"])
    for fact in view["facts"].get("material_number") or []:
        if fact.get("status") == FACT_OBSERVED and fact.get("object_id") in labels:
            number_objects.add(fact["object_id"])
    if model_objects and number_objects:
        return bool(model_objects & number_objects)
    return None


def _front_materials(context):
    """Materials whose declared face is the front view (any role)."""
    return [
        item["material_id"]
        for item in (context.get("materials") or [])
        if isinstance(item, dict) and isinstance(item.get("material_id"), str)
        and _face_of(context, item["material_id"]) == "front"
    ]


def _judge_r019(context, view, evidence_index, artifact):
    """R019：主型号标签须位于任务指定的包装正面。"""
    field = _field(view, evidence_index, ("model", "main_model"), _MAIN_MODEL_LABELS)
    refs = field["refs"]
    package_front = [
        item["material_id"]
        for item in _package_materials(context)
        if _face_of(context, item["material_id"]) == "front"
    ]
    if not package_front:
        return _decision(
            "ambiguous", "applicable", "front_view_missing",
            "没有提交包装正面视图，无法确认主型号标签的位置；规则明确正面视图未提交按证据不足处理。",
            refs,
        )
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "model_unreadable",
            "主型号不可读，无法确认它印在包装的哪一面。", refs,
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "model_unknown",
            "没有读到主型号，无法确认主型号标签的位置。", refs,
        )
    faces = {
        _face_of(context, material_id)
        for material_id in _refs_materials(evidence_index, refs)
    } - {None, ""}
    if not faces:
        return _decision(
            "ambiguous", "applicable", "face_unknown",
            "读到主型号，但所在材料没有标注检查面，无法确认是否位于包装正面。", refs,
        )
    if "front" in faces:
        return _decision(
            "pass", "applicable", "model_on_front",
            "主型号标签位于包装正面（{}）。".format("、".join(sorted(_FACE_CN.get(face, face) for face in faces))),
            refs,
        )
    return _decision(
        "reject", "applicable", "model_not_on_front",
        "主型号只出现在{}，不在任务指定的包装正面。".format(
            "、".join(sorted(_FACE_CN.get(face, face) for face in faces))
        ),
        refs,
    )


def _judge_r020(context, view, evidence_index, artifact):
    """R020：序列号须直接标记或固定在商品本体上。"""
    field = _field(view, evidence_index, ("serial_number", "serial_no", "serial"), _SERIAL_LABELS)
    refs = field["refs"]
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "serial_number_unreadable",
            "序列号不可读，无法确认它是否标在商品本体上。", refs,
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "serial_number_unknown",
            "没有读到序列号，无法确认它是否标在商品本体上。", refs,
        )
    roles = _material_roles_of(context, _refs_materials(evidence_index, refs))
    if "product_photos" in roles:
        return _decision(
            "pass", "applicable", "serial_on_product",
            "序列号出现在商品本体材料上，符合“直接标记或固定在商品本体”。", refs,
        )
    removable = roles & {"package_photos", "tag_photos", "instruction_photos"}
    if removable:
        return _decision(
            "reject", "applicable", "serial_on_packaging",
            "序列号只出现在{}上，这些材料都可与商品本体分离，不满足规则。".format(
                "、".join(sorted(removable))
            ),
            refs,
        )
    return _decision(
        "ambiguous", "applicable", "serial_material_unknown",
        "读到序列号，但无法确认它属于商品本体还是可分离的包装/说明纸。", refs,
    )


def _r021_label_borders(context, view, evidence_index, model, number):
    """视觉判定两个字段是否落在同一张闭合矩形边框的标签里。

    True = 同一标签边框；False = 各自独立边框；None = 无法用视觉判定（无图/无 bbox/无框）。
    """
    if team_a_graphics is None or _f05_root(context) is None:
        return None
    model_boxes = [
        box for box in (_bbox_of(evidence_index, ref) for ref in model["refs"])
        if box is not None
    ]
    number_boxes = [
        box for box in (_bbox_of(evidence_index, ref) for ref in number["refs"])
        if box is not None
    ]
    if not model_boxes or not number_boxes:
        return None
    model_box = (
        min(box[0] for box in model_boxes), min(box[1] for box in model_boxes),
        max(box[2] for box in model_boxes), max(box[3] for box in model_boxes),
    )
    number_box = (
        min(box[0] for box in number_boxes), min(box[1] for box in number_boxes),
        max(box[2] for box in number_boxes), max(box[3] for box in number_boxes),
    )

    def _inside(field_box, rect):
        fx0, fy0, fx1, fy1 = field_box
        rx0, ry0, rx1, ry1 = rect
        tolerance = 0.01
        return (
            fx0 >= rx0 - tolerance and fy0 >= ry0 - tolerance
            and fx1 <= rx1 + tolerance and fy1 <= ry1 + tolerance
        )

    for image in _f05_images(context):
        analysis = image["analysis"]
        width, height = analysis["width"], analysis["height"]
        rects = []
        for mark in team_a_graphics.marks_of(analysis, "square_ring"):
            if min(mark["box"]) < 20:
                continue
            # 整页外框（宽或高接近整页）不是字段标签框。
            if mark["box"][0] >= width * 0.9 or mark["box"][1] >= height * 0.9:
                continue
            rects.append(mark["bbox"])
        model_rects = [rect for rect in rects if _inside(model_box, rect)]
        number_rects = [rect for rect in rects if _inside(number_box, rect)]
        if not model_rects or not number_rects:
            continue
        if any(rect in number_rects for rect in model_rects):
            return True
        return False
    return None


def _judge_r021(context, view, evidence_index, artifact):
    """R021：“型号”和“材料编号”须位于同一张具有可辨认边界的标签中。"""
    model = _field(view, evidence_index, ("model", "main_model"), _MAIN_MODEL_LABELS)
    number = _field(view, evidence_index, ("material_number",), ("材料编号", "材料号", "编号"))
    refs = model["refs"] + number["refs"]
    if FACT_UNREADABLE in (model["status"], number["status"]):
        return _decision(
            "ambiguous", "applicable", "label_field_unreadable",
            "标签上的型号或材料编号不可读，无法确认两个字段是否在同一张标签。", refs,
        )
    if model["status"] != FACT_OBSERVED and number["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "label_fields_unknown",
            "没有同时读到型号与材料编号，无法确认它们是否在同一张标签。", refs,
        )
    if model["status"] != FACT_OBSERVED:
        if _same_label_signal(view) is True:
            return _decision(
                "reject", "applicable", "model_missing",
                "标签完整可读但缺少型号：标签须同时承载两个字段。", refs,
            )
        return _decision(
            "ambiguous", "applicable", "same_label_unknown",
            "没有读到型号，且无法确认标签结构，无法判断两个字段是否在同一张标签。", refs,
        )
    if number["status"] != FACT_OBSERVED:
        return _decision(
            "reject", "applicable", "material_number_missing",
            "读到型号但没有材料编号：完整标签缺少材料编号，不满足“两个字段在同一标签”。", refs,
        )
    borders = _r021_label_borders(context, view, evidence_index, model, number)
    if borders is True:
        return _decision(
            "pass", "applicable", "same_label_confirmed",
            "型号与材料编号位于同一张具有可辨认边界的标签中（视觉核验边框）。", refs,
        )
    if borders is False:
        return _decision(
            "reject", "applicable", "fields_on_separate_labels",
            "型号与材料编号各自有独立边界，分属不同标签。", refs,
        )
    signal = _same_label_signal(view)
    if signal is True:
        return _decision(
            "pass", "applicable", "same_label_confirmed",
            "型号与材料编号位于同一张具有可辨认边界的标签中。", refs,
        )
    if signal is False:
        return _decision(
            "reject", "applicable", "fields_on_separate_labels",
            "型号与材料编号分属不同标签，即使同框也不满足“同一张标签”。", refs,
        )
    return _decision(
        "ambiguous", "applicable", "same_label_unknown",
        "读到两个字段，但无法确认它们是否在同一张具有可辨认边界的标签中。", refs,
    )


def _judge_r022(context, view, evidence_index, artifact):
    """R022：包装最长边 < 80 mm 时材料编号可在附签，否则须在外包装。"""
    number = _field(view, evidence_index, ("material_number",), ("材料编号", "材料号", "编号"))
    refs = number["refs"]
    size = _number(_metadata(context, "package_longest_edge_mm"))
    if size is None:
        return _decision(
            "ambiguous", "applicable", "package_size_unknown",
            "任务没有给出 package_longest_edge_mm；规则要求尺寸缺失判 ambiguous，不从照片估计。",
            refs,
        )
    if number["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "material_number_unreadable",
            "材料编号不可读，无法确认它印在附签还是外包装上。", refs,
        )
    if number["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "material_number_unknown",
            "没有读到材料编号，无法确认它的载体。", refs,
        )
    if size < 80:
        return _decision(
            "pass", "applicable", "tag_allowed",
            "包装最长边 {:.0f} mm 小于 80 mm，材料编号可以位于固定附签。".format(size), refs,
        )
    carrier = _carrier_value(view)
    if carrier == "outer_package":
        return _decision(
            "pass", "applicable", "outer_package_ok",
            "包装最长边 {:.0f} mm 不小于 80 mm，材料编号位于外包装。".format(size), refs,
        )
    if carrier == "attached_tag":
        return _decision(
            "reject", "applicable", "tag_not_allowed",
            "包装最长边 {:.0f} mm 不小于 80 mm，材料编号不得只出现在附签上。".format(size), refs,
        )
    return _decision(
        "ambiguous", "applicable", "carrier_unknown",
        "包装最长边 {:.0f} mm 不小于 80 mm，但无法确认材料编号在外包装还是附签上。".format(size),
        refs,
    )


def _judge_r023(context, view, evidence_index, artifact):
    """R023：承载型号与材料编号的标签不得被任务标明的开封切线穿过。"""
    model, model_boxes = _field_boxes(
        view, evidence_index, ("model", "main_model"), _MAIN_MODEL_LABELS,
    )
    number, number_boxes = _field_boxes(
        view, evidence_index, ("material_number",), ("材料编号", "材料号", "编号"),
    )
    refs = model["refs"] + number["refs"]
    if FACT_UNREADABLE in (model["status"], number["status"]):
        return _decision(
            "ambiguous", "applicable", "field_unreadable",
            "型号或材料编号不可读，无法确认字段框是否被切线穿过。", refs,
        )
    if model["status"] != FACT_OBSERVED or number["status"] != FACT_OBSERVED:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "标签没有同时承载型号与材料编号，本条前提不成立，规则不施加约束。", refs,
        )
    boxes = model_boxes + number_boxes
    if not boxes:
        return _decision(
            "ambiguous", "applicable", "field_bbox_unknown",
            "读到两个字段，但证据没有给出字段框坐标，无法判断是否被切线穿过。", refs,
        )
    lines = _cut_lines(context)
    if not lines:
        return _decision(
            "pass", "applicable", "no_cut_line",
            "任务没有标明开封切线，没有字段被切线穿过。", refs,
        )
    hits = []
    for box, ref in boxes:
        material_id = (evidence_index.get(ref) or {}).get("material_id")
        for line_material, start, end in lines:
            if line_material and material_id and line_material != material_id:
                continue
            if _segment_hits_rect(box, start, end):
                hits.append(ref)
                break
    if hits:
        return _decision(
            "reject", "applicable", "label_crosses_cut_line",
            "标签上的型号或材料编号被任务标明的开封切线穿过，不满足“两字段都不得被切线穿过”。",
            refs,
        )
    return _decision(
        "pass", "applicable", "label_clear_of_cut_line",
        "任务标明的开封切线没有穿过型号或材料编号字段框。", refs,
    )


def _judge_r024(context, view, evidence_index, artifact):
    """R024：练习标志中心点须位于展示面上半区（中线允许）。"""
    practice = as_bool(_metadata(context, "is_practice_box"))
    if practice is None:
        return _decision(
            "ambiguous", "applicable", "practice_scenario_unknown",
            "任务没有给出是否为练习盒，无法判断练习标志的位置要求是否适用。", [],
        )
    if practice is False:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "商品不是练习盒，练习标志的位置要求不成立，规则不施加约束。", [],
        )
    front = set(_front_materials(context))
    if not front:
        return _decision(
            "ambiguous", "applicable", "front_view_missing",
            "没有提交正面视图，无法判断练习标志在展示面中的位置。", [],
        )
    marks = []
    for text, evidence_id, material_id in _text_lines(evidence_index):
        if material_id not in front:
            continue
        if not any(word in text for word in _PRACTICE_MARK_WORDS):
            continue
        box = _bbox_of(evidence_index, evidence_id)
        if box is not None:
            marks.append((box, evidence_id))
    if not marks:
        return _decision(
            "ambiguous", "applicable", "practice_mark_unknown",
            "没有读到带坐标的练习标志，无法判断它是否位于展示面上半区。", [],
        )
    for _box, evidence_id in marks:
        material_id = (evidence_index.get(evidence_id) or {}).get("material_id")
        standard = _material_context(context, material_id).get("is_standard_front_view")
        if standard is not True:
            return _decision(
                "ambiguous", "applicable", "non_standard_view",
                "练习标志所在的视图不是任务标注的标准正视图，不足以判定比例。", [evidence_id],
            )
    box, evidence_id = min(marks, key=lambda item: (item[0][1] + item[0][3]) / 2)
    center = (box[1] + box[3]) / 2
    if center <= 0.5 + 1e-9:
        return _decision(
            "pass", "applicable", "mark_in_upper_half",
            "练习标志中心点纵向位置 {:.3f}，位于展示面上半区（中线为 0.5）。".format(center),
            [evidence_id],
        )
    return _decision(
        "reject", "applicable", "mark_in_lower_half",
        "练习标志中心点纵向位置 {:.3f}，落在展示面下半区。".format(center), [evidence_id],
    )


# --------------------------------------------------------------------------
# F10: 适用条件与规则边界（R055 – R060）
# --------------------------------------------------------------------------

_CHARGING_NOTICE_WORDS = (
    "充电前阅读说明", "充电前请阅读", "充电前阅读", "充电说明", "充电注意事项",
)
_CONTENTS_WORDS = (
    "内含物", "包装内含物", "包装清单", "随附物品", "包装内容",
)
_HOLLOW_CIRCLE_WORDS = ("空心圆", "空心圆圈", "空心标记")
_NEGATIVE_WORDS = ("无", "没有", "不含", "否", "不", "缺少", "false", "no")
_BLUE_WORDS = ("蓝", "blue")
_MODEL_PREFIX_EPOCH = _datetime.date(2026, 1, 1)


def _mentions(text, words):
    return any(word in text for word in words)


def _materials_with_any_role(context, roles):
    return [
        item for item in (context.get("materials") or [])
        if isinstance(item, dict) and item.get("role") in roles
        and isinstance(item.get("material_id"), str)
    ]


def _feature_on(context, view, evidence_index, roles, keys, words, *, negative_words=()):
    """「整行特征」是否出现在这些角色、这些材料上。

    R055 的“充电前阅读说明”、R056 的“内含物清单”、R059 的“空心圆”都只需要判断
    “有没有”，因此两份材料写了不同措辞不算冲突。返回 ``(status, refs)``，status
    取 observed / absent / unreadable 三者之一。
    """
    materials = {
        item["material_id"] for item in _materials_with_any_role(context, roles)
    }
    readable, negative, unreadable = [], [], []

    for key in keys:
        for fact in view["facts"].get(key) or []:
            owners = _fact_material_ids(fact, evidence_index)
            if owners and not (owners & materials):
                continue
            refs = _evidence_refs([fact], evidence_index)
            status = fact.get("status")
            if status == FACT_UNREADABLE:
                unreadable.extend(refs)
                continue
            if status != FACT_OBSERVED:
                continue
            value = normalize_text(fact.get("value"))
            if _is_unreadable(value):
                unreadable.extend(refs)
                continue
            if as_bool(fact.get("value")) is False:
                negative.extend(refs)
                continue
            readable.extend(refs)

    for line, evidence_id, owner in _text_lines(evidence_index):
        if owner not in materials:
            continue
        match = _FIELD_LINE.match(line)
        if match is None:
            if _is_unreadable(line):
                unreadable.append(evidence_id)
                continue
            if _mentions(normalize_text(line), words):
                readable.append(evidence_id)
            continue
        label = normalize_text(match.group("label"))
        value = match.group("value").strip()
        plain = normalize_text(value)
        if not _mentions(label, words) and not _mentions(plain, words):
            continue
        if _is_unreadable(value) or not plain:
            unreadable.append(evidence_id)
            continue
        if negative_words and _mentions(plain, negative_words):
            negative.append(evidence_id)
            continue
        readable.append(evidence_id)

    if readable:
        return FACT_OBSERVED, sorted(set(readable))
    if negative:
        return FACT_ABSENT, sorted(set(negative))
    if unreadable:
        return FACT_UNREADABLE, sorted(set(unreadable))
    return FACT_ABSENT, []


def _tag_link_signal(view, evidence_index):
    """附签与包装的连接关系：observed / absent / unknown。"""
    statuses = set(_relation_statuses(view, "tag_attached_to_package"))
    field = _field(
        view, evidence_index, ("tag_link_visible", "tag_attached_to_package"), (),
    )
    statuses.update(fact.get("status") for fact in view["facts"].get("tag_link_visible") or [])
    if field["status"] == FACT_OBSERVED:
        flag = as_bool(field["value"])
        if flag is True:
            statuses.add(FACT_OBSERVED)
        elif flag is False:
            statuses.add(FACT_ABSENT)
        else:
            statuses.add(FACT_UNKNOWN)
    if FACT_OBSERVED in statuses:
        return FACT_OBSERVED
    if FACT_ABSENT in statuses:
        return FACT_ABSENT
    return FACT_UNKNOWN


def _judge_r055(context, view, evidence_index, artifact):
    """R055：只有“桌面灯 + 可充电”才要求包装带“充电前阅读说明”。"""
    category = normalize_text(_metadata(context, "category", "product_category"))
    power_mode = normalize_text(_metadata(context, "power_mode", "power_supply", "power_type"))
    if not category or not power_mode:
        missing = [
            name for name, value in (("category", category), ("power_mode", power_mode))
            if not value
        ]
        return _decision(
            "ambiguous", "applicable", "applicability_unknown",
            "申报缺少{}，无法确认本条是否适用于本商品，按证据不足处理。".format(
                "、".join(missing)
            ),
            [],
        )
    if "桌面灯" not in category or "可充电" not in power_mode:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "申报类别为“{}”、供电方式为“{}”，本条只约束“桌面灯且可充电”的商品，"
            "对本商品不施加约束。".format(category, power_mode),
            [],
        )

    status, refs = _feature_on(
        context, view, evidence_index, ("package_photos",),
        ("charging_notice", "charging_notice_text", "text_block"),
        _CHARGING_NOTICE_WORDS,
    )
    if status == FACT_OBSERVED:
        return _decision(
            "pass", "applicable", "charging_notice_present",
            "商品为桌面灯且可充电，包装上已印制“充电前阅读说明”，满足本条。", refs,
        )
    if status == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "charging_notice_unreadable",
            "包装实拍图中有不可读区域，无法确认是否包含“充电前阅读说明”，按证据不足处理。",
            refs,
        )
    return _decision(
        "reject", "applicable", "charging_notice_missing",
        "商品为桌面灯且可充电，但完整清晰的包装图内没有“充电前阅读说明”，不满足本条。",
        refs,
    )


def _judge_r056(context, view, evidence_index, artifact):
    """R056：申报数量大于 1 时包装须有“内含物”清单。"""
    raw = _metadata(context, "declared_quantity", "quantity", "pack_quantity")
    quantity = _number(raw)
    if quantity is None:
        return _decision(
            "ambiguous", "applicable", "declared_quantity_unknown",
            "申报数量缺失或无法解析（{}），不能判断是否触发多件装要求，按证据不足处理。".format(
                normalize_text(raw) or "空"
            ),
            [],
        )
    if quantity <= 0 or quantity != int(quantity):
        return _decision(
            "ambiguous", "applicable", "declared_quantity_invalid",
            "申报数量“{}”不是正整数，不能判断是否触发多件装要求，按证据不足处理。".format(
                normalize_text(raw)
            ),
            [],
        )
    if int(quantity) == 1:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "申报数量为 1 件，本条只约束多件装，对单件商品不施加约束。", [],
        )

    status, refs = _feature_on(
        context, view, evidence_index, ("package_photos",),
        ("contents_list", "package_contents", "text_block"), _CONTENTS_WORDS,
    )
    if status == FACT_OBSERVED:
        return _decision(
            "pass", "applicable", "contents_list_present",
            "申报数量为 {} 件，包装上已列明内含物清单，满足本条。".format(int(quantity)), refs,
        )
    if status == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "contents_list_unreadable",
            "包装实拍图中有不可读区域，无法确认是否列明内含物清单，按证据不足处理。", refs,
        )
    return _decision(
        "reject", "applicable", "contents_list_missing",
        "申报数量为 {} 件，但完整清晰的包装图内没有内含物清单，不满足本条。".format(
            int(quantity)
        ),
        refs,
    )


def _judge_r057(context, view, evidence_index, artifact):
    """R057：材料编号“包装可见”或“固定附签可见且连接明确”，任一方案完整即可。"""
    label_keys = ("material_number", "material_no")
    label_labels = ("材料编号", "材料号", "编号")
    package_number = _material_field_all(
        context, view, evidence_index,
        _materials_with_any_role(context, ("package_photos",)),
        label_keys, label_labels,
    )
    tag_number = _material_field_all(
        context, view, evidence_index,
        _materials_with_any_role(context, ("tag_photos",)),
        label_keys, label_labels,
    )
    package_refs = package_number["refs"]
    tag_refs = tag_number["refs"]

    if package_number["status"] == FACT_OBSERVED:
        return _decision(
            "pass", "applicable", "number_on_package",
            "材料编号 {} 直接可见于包装，方案一完整满足。".format(package_number["value"]),
            package_refs,
        )

    link = _tag_link_signal(view, evidence_index)
    if tag_number["status"] == FACT_OBSERVED:
        if link == FACT_OBSERVED:
            return _decision(
                "pass", "applicable", "number_on_attached_tag",
                "材料编号 {} 可见于固定附签，且附签与包装的连接关系同时可见，"
                "方案二完整满足。".format(tag_number["value"]),
                tag_refs,
            )
        if link == FACT_ABSENT:
            return _decision(
                "reject", "applicable", "tag_detached",
                "材料编号只出现在附签上，但附签与包装的连接关系不可见，"
                "两个方案都没有完整满足（规则不允许拼接不完整方案）。",
                tag_refs,
            )
        return _decision(
            "ambiguous", "applicable", "tag_connection_unknown",
            "材料编号只出现在附签上，但无法确认附签与包装的连接关系，按证据不足处理。",
            tag_refs,
        )

    if package_number["status"] == "conflict" or tag_number["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "material_number_conflict",
            "多份材料给出不同的材料编号（{}），无法确定以哪一份为准。".format(
                "、".join(sorted(set(package_number["values"] + tag_number["values"])))
            ),
            package_refs + tag_refs,
        )
    if FACT_UNREADABLE in (package_number["status"], tag_number["status"]):
        return _decision(
            "ambiguous", "applicable", "material_number_unreadable",
            "材料编号在包装与附签上都不可读，两个方案都无法确认，按证据不足处理。",
            package_refs + tag_refs,
        )
    return _decision(
        "reject", "applicable", "material_number_missing",
        "完整清晰的包装与附签图内都没有材料编号，两个方案都没有满足。",
        package_refs + tag_refs,
    )


def _judge_r058(context, view, evidence_index, artifact):
    """R058：生产日期决定型号前缀（2026-01-01 前 OLD-，当天及之后 NEW-）。"""
    declared = _metadata(context, "production_date", "manufacture_date", "production_day")
    field = _field(
        view, evidence_index, ("production_date", "manufacture_date"),
        ("生产日", "生产日期"),
    )
    refs = field["refs"]

    when = None
    if normalize_text(declared):
        ok, parsed = parse_calendar_date(declared)
        if not ok or parsed is None:
            return _decision(
                "ambiguous", "applicable", "production_date_invalid",
                "任务给出的生产日期“{}”不是合法公历日期，无法判断型号前缀要求，"
                "按证据不足处理。".format(normalize_text(declared)),
                refs,
            )
        when = parsed
    elif field["status"] == FACT_OBSERVED:
        ok, parsed = parse_calendar_date(field["value"])
        if not ok or parsed is None:
            return _decision(
                "ambiguous", "applicable", "production_date_invalid",
                "证据中的生产日期“{}”不是合法公历日期，无法判断型号前缀要求，"
                "按证据不足处理。".format(field["value"]),
                refs,
            )
        when = parsed
    elif field["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "production_date_conflict",
            "多份材料给出不同的生产日期（{}），无法确定以哪一份为准。".format(
                "、".join(field["values"])
            ),
            refs,
        )
    elif field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "production_date_unreadable",
            "生产日期不可读，无法判断型号前缀要求，按证据不足处理。", refs,
        )
    else:
        return _decision(
            "ambiguous", "applicable", "production_date_unknown",
            "没有生产日期，无法判断型号前缀要求，按证据不足处理。", refs,
        )

    model_field = _field(view, evidence_index, ("model", "main_model"), _MAIN_MODEL_LABELS)
    model_refs = model_field["refs"]
    if model_field["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "model_conflict",
            "多份材料给出不同的型号（{}），无法核对前缀。".format(
                "、".join(model_field["values"])
            ),
            model_refs,
        )
    if model_field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "model_unreadable",
            "型号不可读，无法核对型号前缀，按证据不足处理。", model_refs,
        )
    if model_field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "model_unknown",
            "没有读到型号，无法核对型号前缀，按证据不足处理。", model_refs,
        )

    expected = "OLD-" if when < _MODEL_PREFIX_EPOCH else "NEW-"
    value = model_field["value"]
    if value.startswith(expected):
        return _decision(
            "pass", "applicable", "model_prefix_valid",
            "生产日期为 {}，型号“{}”以要求的“{}”开头，满足本条。".format(
                when.isoformat(), value, expected
            ),
            model_refs,
        )
    return _decision(
        "reject", "applicable", "model_prefix_mismatch",
        "生产日期为 {}，型号须以“{}”开头（前缀按原文大小写精确比较），"
        "实际型号为“{}”。".format(when.isoformat(), expected, value),
        model_refs,
    )


def _judge_r059(context, view, evidence_index, artifact):
    """R059：本条对“蓝色练习盒”的规定自相矛盾，只能判 ambiguous。"""
    practice = _metadata(context, "is_practice_box", "practice_box")
    flag = as_bool(practice)
    if practice is None or flag is None:
        return _decision(
            "ambiguous", "applicable", "practice_scenario_unknown",
            "没有练习盒场景标记，无法确认本条的约束范围，按证据不足处理。", [],
        )
    if flag is False:
        return _decision(
            "pass", "not_applicable", REASON_RULE_NOT_APPLICABLE,
            "任务未标记练习盒场景，本条只约束练习盒，对本商品不施加约束。", [],
        )

    color = normalize_text(_metadata(
        context, "declared_color_name", "color", "declared_color", "color_name",
        "declared_color_version",
    ))
    color_refs = []
    if not color:
        color_field = _field(
            view, evidence_index, ("color", "declared_color"), ("颜色", "颜色名称"),
        )
        color_refs = color_field["refs"]
        if color_field["status"] == FACT_OBSERVED:
            color = normalize_text(color_field["value"])
    if not color:
        return _decision(
            "ambiguous", "applicable", "color_unknown",
            "无法确认练习盒的颜色，而“是否蓝色”直接决定正面该不该出现空心圆，"
            "按证据不足处理。",
            color_refs,
        )
    if _mentions(color.casefold(), _BLUE_WORDS):
        return _decision(
            "ambiguous", "applicable", "conflicting_requirements",
            "申报颜色为“{}”：本条同一条款既要求练习盒正面展示空心圆，又要求蓝色练习盒"
            "正面不得出现空心圆，两项要求同级且未指定例外或优先级，结论自相矛盾，"
            "按 ambiguous 处理。".format(color),
            color_refs,
        )

    status, refs = _feature_on(
        context, view, evidence_index,
        ("product_photos", "package_photos", "tag_photos"),
        ("hollow_circle", "hollow_circle_mark"), _HOLLOW_CIRCLE_WORDS,
        negative_words=_NEGATIVE_WORDS,
    )
    if status == FACT_OBSERVED:
        return _decision(
            "pass", "applicable", "hollow_circle_present",
            "申报颜色为“{}”、非蓝色，正面展示可见空心圆，满足本条。".format(color), refs,
        )
    if status == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "hollow_circle_unreadable",
            "正面视图中有不可读区域，无法确认空心圆是否存在，按证据不足处理。", refs,
        )
    return _decision(
        "reject", "applicable", "hollow_circle_missing",
        "申报颜色为“{}”、非蓝色，但完整清晰的正面视图内没有空心圆，不满足本条。".format(
            color
        ),
        refs,
    )


def _judge_r060(context, view, evidence_index, artifact):
    """R060：“较小练习盒”没有定义，因此只能接受“型号在外包装”这一条路径。"""
    package = _materials_with_any_role(context, _F01_PACKAGE_ROLES + ("tag_photos",))
    if not package:
        return _decision(
            "ambiguous", "applicable", "package_not_submitted",
            "任务没有提交包装或附签实拍图，无法核验型号的印制位置，按证据不足处理。", [],
        )

    field = _field(view, evidence_index, ("model", "main_model"), _MAIN_MODEL_LABELS)
    refs = field["refs"]
    if field["status"] == "conflict":
        return _decision(
            "ambiguous", "applicable", "model_conflict",
            "多份材料给出不同的型号（{}），无法确认型号印制位置。".format(
                "、".join(field["values"])
            ),
            refs,
        )
    if field["status"] == FACT_UNREADABLE:
        return _decision(
            "ambiguous", "applicable", "model_unreadable",
            "包装路径上的型号不可读，无法确认型号位于哪个允许位置，按证据不足处理。",
            refs,
        )
    if field["status"] == FACT_ABSENT:
        return _decision(
            "reject", "applicable", "model_missing",
            "完整清晰的包装与附签图内都没有型号，外包装与附签两个允许位置都未满足。",
            refs,
        )
    if field["status"] != FACT_OBSERVED:
        return _decision(
            "ambiguous", "applicable", "model_unknown",
            "型号的抽取状态未知，无法确认型号印制位置，按证据不足处理。", refs,
        )

    carrier = _carrier_value(view)
    if carrier == "outer_package":
        return _decision(
            "pass", "applicable", "model_on_package",
            "型号“{}”印在外包装上，不依赖“较小”的定义即可满足本条。".format(
                field["value"]
            ),
            refs,
        )
    if carrier == "attached_tag":
        return _decision(
            "ambiguous", "applicable", "smaller_threshold_undefined",
            "型号“{}”只出现在附签上：只有“较小练习盒”才允许放在附签，"
            "而本条与任务附件都没有定义“较小”的尺寸范围或判别方法，"
            "不能替规则猜一个阈值，按 ambiguous 处理。".format(field["value"]),
            refs,
        )
    return _decision(
        "ambiguous", "applicable", "carrier_unknown",
        "读到型号“{}”，但无法确认它印在外包装还是附签上，"
        "而两个允许位置对应不同结论，按证据不足处理。".format(field["value"]),
        refs,
    )


HANDLERS = {
    "R001": _judge_r001,
    "R002": _judge_r002,
    "R003": _judge_r003,
    "R004": _judge_r004,
    "R005": _judge_r005,
    "R006": _judge_r006,
    "R007": _judge_r007,
    "R008": _judge_r008,
    "R009": _judge_r009,
    "R010": _judge_r010,
    "R011": _judge_r011,
    "R012": _judge_r012,
    "R013": _judge_r013,
    "R014": _judge_r014,
    "R015": _judge_r015,
    "R016": _judge_r016,
    "R017": _judge_r017,
    "R018": _judge_r018,
    "R019": _judge_r019,
    "R020": _judge_r020,
    "R021": _judge_r021,
    "R022": _judge_r022,
    "R023": _judge_r023,
    "R024": _judge_r024,
    "R037": _judge_r037,
    "R038": _judge_r038,
    "R039": _judge_r039,
    "R040": _judge_r040,
    "R041": _judge_r041,
    "R042": _judge_r042,
    "R043": _judge_r043,
    "R044": _judge_r044,
    "R045": _judge_r045,
    "R046": _judge_r046,
    "R047": _judge_r047,
    "R048": _judge_r048,
    "R049": _judge_r049,
    "R050": _judge_r050,
    "R051": _judge_r051,
    "R052": _judge_r052,
    "R053": _judge_r053,
    "R054": _judge_r054,
    "R025": _judge_r025,
    "R026": _judge_r026,
    "R027": _judge_r027,
    "R028": _judge_r028,
    "R029": _judge_r029,
    "R030": _judge_r030,
    "R031": _judge_r031,
    "R032": _judge_r032,
    "R033": _judge_r033,
    "R034": _judge_r034,
    "R035": _judge_r035,
    "R036": _judge_r036,
    "R055": _judge_r055,
    "R056": _judge_r056,
    "R057": _judge_r057,
    "R058": _judge_r058,
    "R059": _judge_r059,
    "R060": _judge_r060,
    "B001": _judge_b001,
}

# 版本隔离：handler 只对自己实现的版本负责；其余版本显式报错而不是静默套用阈值。
VERSION_SUPPORT = {
    "B001": ("3.0", "3.1"),
    "R001": ("3.0",),
    "R002": ("3.0",),
    "R003": ("3.0",),
    "R004": ("3.0",),
    "R005": ("3.0",),
    "R006": ("3.0",),
    "R007": ("3.0",),
    "R008": ("3.0",),
    "R009": ("3.0",),
    "R010": ("3.0",),
    "R011": ("3.0",),
    "R012": ("3.0",),
    "R013": ("3.0",),
    "R015": ("3.0",),
    "R016": ("3.0",),
    "R017": ("3.0",),
    "R018": ("3.0",),
    "R019": ("3.0",),
    "R020": ("3.0",),
    "R021": ("3.0",),
    "R022": ("3.0",),
    "R023": ("3.0",),
    "R024": ("3.0",),
    "R025": ("3.0",),
    "R026": ("3.0",),
    "R027": ("3.0",),
    "R028": ("3.0",),
    "R029": ("3.0",),
    "R030": ("3.0",),
    "R037": ("3.0",),
    "R038": ("3.0",),
    "R039": ("3.0",),
    "R040": ("3.0",),
    "R041": ("3.0",),
    "R042": ("3.0",),
    "R043": ("3.0",),
    "R044": ("3.0",),
    "R045": ("3.0",),
    "R046": ("3.0",),
    "R047": ("3.0",),
    "R048": ("3.0",),
    "R049": ("3.0",),
    "R050": ("3.0",),
    "R051": ("3.0",),
    "R052": ("3.0",),
    "R053": ("3.0",),
    "R054": ("3.0",),
    "R031": ("3.0",),
    "R032": ("3.0",),
    "R033": ("3.0",),
    "R034": ("3.0",),
    "R035": ("3.0",),
    "R036": ("3.0",),
    "R055": ("3.0",),
    "R056": ("3.0",),
    "R057": ("3.0",),
    "R058": ("3.0",),
    "R059": ("3.0",),
    "R060": ("3.0",),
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


def _objects_by_id(b_result):
    """``object_id -> kind`` for the v1.1 object layer (label / tag / package / certificate)."""
    objects = {}
    for obj in b_result.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        object_id = obj.get("object_id")
        kind = obj.get("kind")
        if isinstance(object_id, str) and object_id and isinstance(kind, str) and kind:
            objects[object_id] = kind
    return objects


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


def _has_dangling_refs(b_result, evidence_index):
    """True when some fact points at an evidence id that the unit does not carry."""
    for fact in b_result.get("facts") or []:
        if not isinstance(fact, dict):
            continue
        for ref in fact.get("evidence_refs") or []:
            evidence_id = _reference_id(ref)
            if isinstance(evidence_id, str) and evidence_id not in evidence_index:
                return True
    return False


def _decision(
    verdict,
    applicability,
    reason_code,
    reason,
    evidence_refs,
    items=None,
    evidence_items=None,
):
    decision = {
        "verdict": verdict,
        "applicability": applicability,
        "reason_code": reason_code,
        "reason": reason,
        "evidence_refs": list(evidence_refs),
    }
    if items is not None:
        decision["items"] = list(items)
    if evidence_items is not None:
        # A-side evidence the judge measured itself (F05 graphics). The pipeline
        # validates these and appends them to the official evidence list, so the
        # bbox A used to reach the verdict stays auditable.
        decision["evidence_items"] = list(evidence_items)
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
    if "evidence_items" in decision:
        result["evidence_items"] = decision["evidence_items"]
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

    # 与 src/pipeline.py:67-87 的 _evidence_index 对齐：证据 id 为空、非字符串或
    # 重复时 fail-loud（error + invalid_evidence_id），而不是用 dict 覆盖静默丢掉
    # 除最后一条之外的所有证据行——静默覆盖会让判定在一份残缺的证据上得出看似
    # 合法的结论。
    evidence_index = {}
    for item in b_result.get("evidence") or []:
        if not isinstance(item, dict):
            continue
        evidence_id = item.get("evidence_id")
        if (
            not isinstance(evidence_id, str)
            or not evidence_id.strip()
            or evidence_id in evidence_index
        ):
            return _error_result(
                unit_id, "invalid_evidence_id",
                f"证据 id 为空、非字符串或重复：{evidence_id!r}。",
            )
        evidence_index[evidence_id] = item
    view = {
        "facts": _facts_by_name(b_result),
        "objects": _objects_by_id(b_result),
        "relations": [
            relation for relation in b_result.get("relations") or []
            if isinstance(relation, dict) and relation.get("kind")
        ],
        "missing_materials": b_result.get("missing_materials") or [],
    }
    decision = handler(context, view, evidence_index, artifact)

    # 协议要求：applicability=applicable 且 completed 时证据不得为空。规则本身
    # 可能只看到“字段缺失”，但单元确实提交了材料，此时回落到第一条证据，
    # 让评审能看到判断发生在哪份材料上，而不是给一个无出处的结论。
    # 例外：事实指向了不存在的证据时不做替代——那是 B 的输出错误，宁可留空。
    if (
        not decision.get("evidence_refs")
        and evidence_index
        and decision["applicability"] == "applicable"
        and not _has_dangling_refs(b_result, evidence_index)
    ):
        first_id = min(
            evidence_index,
            key=lambda evidence_id: _evidence_sort_key(evidence_index[evidence_id], evidence_id),
        )
        decision["evidence_refs"] = [first_id]

    return _ar_result(unit_id, rule_id, decision)
