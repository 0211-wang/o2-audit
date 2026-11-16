"""A-side rule judge for the O2 audit pipeline (team-0.2 contract).

The pipeline calls ``judge(context, b_result, artifact)`` and expects an AResult
dict. ``artifact["rule"]`` carries the frozen rule text and version, and
``artifact["config"]`` carries the run configuration; both are already verified
against the artifact manifest before this module runs.

Only R014 is implemented in this commit. Every other rule returns a *legal*
``execution_status=error`` result instead of a guessed verdict, so an unfinished
rule can never be mistaken for a real ``ambiguous``.

R014 (进阶规则 3.0): 包装“批次号”须为真实公历日期 YYYYMMDD、一个半角连字符、
3 位数字流水号。非法日期或字段结构错误判为 reject。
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


HANDLERS = {
    "R014": _judge_r014,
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

    def sort_key(ref):
        item = evidence_index[ref]
        return (
            str(item.get("material_id") or ""),
            item.get("page") or 0,
            str(item.get("evidence_text") or ""),
            str(item.get("bbox")),
            ref,
        )

    return sorted(refs, key=sort_key)


def _decision(verdict, applicability, reason_code, reason, evidence_refs):
    return {
        "verdict": verdict,
        "applicability": applicability,
        "reason_code": reason_code,
        "reason": reason,
        "evidence_refs": list(evidence_refs),
    }


def _ar_result(unit_id, rule_id, decision):
    return {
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
