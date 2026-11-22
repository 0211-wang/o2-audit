# -*- coding: utf-8 -*-
"""Extended OCR field extraction — implements A's interface decisions.

Reference: docs/team_a_r014.md §8 (interface decisions, 2026-11-16).

Contract rules implemented here:
- §8.1  Relations are NOT a separate structure: every relation is folded into
        ``facts`` as a boolean fact with ``"true"`` / ``"false"`` string values.
- §8.1  Only the registered key vocabulary is used (model, material_number,
        valid_from, ...). No ``date`` key (§8.6), no per-rule keys, no
        comparison conclusions (number_match etc. — A computes those).
- §8.5  ``value`` is always a string or ``null``; "unknown" is never a value —
        it is expressed through ``status`` (unknown / unreadable) + null value.
- §8.5  Multiple facts with the same key are allowed (set semantics, no order).
- §8.9  Date keywords are matched longest-first, only the exact wording from
        the rules (no synonyms); dates are normalized by separators only
        (2024年2月29日 / 2024/2/29 → 2024-02-29), never completed or guessed.
- §8.4  Every fact carries evidence_refs pointing to evidence emitted in this
        unit; unreadable facts keep evidence for the unreadable region.

Known heuristic limitation (documented, not hidden): same_label / carrier /
tag_link_visible are keyword+geometry heuristics over OCR lines. The official
口径 (规则口径补充说明) requires per-label independence ("同一图片可能包含多张
独立标签"); the bbox-distance heuristic approximates "same label boundary" but
cannot fully separate multiple labels in one image yet.
"""

from __future__ import annotations

import re
from typing import Optional

from .types import (
    FACT_STATUS_OBSERVED,
    FACT_STATUS_UNREADABLE,
    FACT_STATUS_UNKNOWN,
)

_OBSERVED = FACT_STATUS_OBSERVED
_UNREADABLE = FACT_STATUS_UNREADABLE
_UNKNOWN = FACT_STATUS_UNKNOWN

# ---------------------------------------------------------------------------
# Field patterns — 兼容型号 / 旧型号 MUST be tested before 型号 (substring).
# ---------------------------------------------------------------------------

_COMPAT_MODEL = re.compile(r"兼容型号\s*[:：]?\s*(?P<value>\S+)")
_OLD_MODEL = re.compile(r"(?:旧型号|原型号)\s*[:：]?\s*(?P<value>\S+)")
_MODEL = re.compile(r"(?:型号|Model|MODEL)\s*[:：]?\s*(?P<value>\S+)")
_MATERIAL_NUMBER = re.compile(
    r"(?:材料编号|材料号|Material\s*No\.?|Material)\s*[:：]?\s*(?P<value>\S+)",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Date keywords — longest-first matching (§8.9). 生产日期 before 生产日.
# ---------------------------------------------------------------------------

_DATE_KEYWORDS = (
    ("valid_from", "有效起始日"),
    ("valid_to", "有效截止日"),
    ("production_date", "生产日期"),
    ("deadline_date", "截止日"),
    ("enable_date", "启用日"),
    ("production_date", "生产日"),
)

_DATE_VALUE = re.compile(
    r"(?P<y>\d{4})\s*[-/年.]\s*(?P<m>\d{1,2})\s*[-/月.]\s*(?P<d>\d{1,2})\s*日?"
    r"|(?P<compact>(?<!\d)\d{8}(?!\d))"
)

_VOID_PATTERN = re.compile(r"作废|VOID|CANCELLED", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Carrier / link heuristics
# ---------------------------------------------------------------------------

_CARRIER_STRONG_TAG = ("吊牌", "附签", "挂签", "挂牌")
_CARRIER_WEAK_TAG = ("标签", "贴纸", "标贴")
_CARRIER_OUTER = ("外包装", "外箱", "纸箱", "包装盒", "包装袋", "彩盒")
_LINK_KW = ("连接线", "连接件", "绳", "钉", "扣", "胶", "绑", "系", "固定", "连接")

_MAX_DATE_GAP = 24  # characters allowed between keyword and its date value


def _normalize_date(value: str) -> str:
    """Separator-only normalization (§8.9): no completion, no guessing."""
    year, month, day = value[:4], value[4:6], value[6:8]
    return f"{year}-{int(month):02d}-{int(day):02d}"


def _iter_dates(text: str):
    """Yield (key, value_or_None) for every date keyword in the line.

    Keywords are matched longest-first at equal positions (生产日期 beats
    生产日); scanning resumes after each consumed value so one line can carry
    several dated fields (e.g. 有效起始日 + 有效截止日).
    """
    pos = 0
    while pos < len(text):
        best = None  # (index, keyword, key)
        for key, kw in _DATE_KEYWORDS:
            idx = text.find(kw, pos)
            if idx == -1:
                continue
            if best is None or idx < best[0] or (idx == best[0] and len(kw) > len(best[1])):
                best = (idx, kw, key)
        if best is None:
            return
        idx, kw, key = best
        window = text[idx + len(kw): idx + len(kw) + _MAX_DATE_GAP]
        match = _DATE_VALUE.search(window)
        if match is None:
            yield key, None, text[idx: idx + len(kw) + _MAX_DATE_GAP].strip()
            pos = idx + len(kw)
            continue
        raw = match.group("compact")
        if raw is not None:
            value = _normalize_date(raw)
        else:
            value = "{y}-{m:02d}-{d:02d}".format(
                y=match.group("y"), m=int(match.group("m")), d=int(match.group("d"))
            )
        yield key, value, window[: match.end()].strip()
        pos = idx + len(kw) + match.end()


def _same_label_value(model_bbox, material_bbox) -> str:
    """Geometry heuristic: two fields share one label boundary (§8.8)."""
    if model_bbox is None or material_bbox is None:
        return "false"
    ix = max(0.0, min(model_bbox[2], material_bbox[2]) - max(model_bbox[0], material_bbox[0]))
    iy = max(0.0, min(model_bbox[3], material_bbox[3]) - max(model_bbox[1], material_bbox[1]))
    if ix > 0 and iy > 0:
        return "true"
    mcx = (model_bbox[0] + model_bbox[2]) / 2
    mcy = (model_bbox[1] + model_bbox[3]) / 2
    pcx = (material_bbox[0] + material_bbox[2]) / 2
    pcy = (material_bbox[1] + material_bbox[3]) / 2
    if ((mcx - pcx) ** 2 + (mcy - pcy) ** 2) ** 0.5 < 0.15:
        return "true"
    return "false"


def _carrier_value(observations) -> tuple[Optional[str], Optional[int]]:
    """(value, line_index) — None value means 'cannot tell' (status unknown)."""
    strong = weak = outer = None
    for index, (text, _, _) in enumerate(observations):
        if strong is None and any(kw in text for kw in _CARRIER_STRONG_TAG):
            strong = index
        if weak is None and any(kw in text for kw in _CARRIER_WEAK_TAG):
            weak = index
        if outer is None and any(kw in text for kw in _CARRIER_OUTER):
            outer = index
    if outer is not None:
        return "outer_package", outer
    if strong is not None:
        return "attached_tag", strong
    if weak is not None:
        return "attached_tag", weak
    return None, None


def apply_fields(result: dict, photo: dict, observations: list[tuple]) -> None:
    """Append extended facts + evidence for one photo into ``result``.

    ``observations`` is the list of (text, normalized bbox, confidence) for
    every OCR line of this photo (not only batch-number lines).
    """
    facts = result["facts"]
    evidence = result["evidence"]
    material_id = photo["material_id"]
    page = photo["page_index"]

    counter = len(evidence)

    def make_evidence(text: str, bbox, confidence, location: str) -> str:
        nonlocal counter
        counter += 1
        evidence_id = f"field_{counter}"
        evidence.append({
            "evidence_id": evidence_id,
            "source": "package_image",
            "material_id": material_id,
            "page": page,
            "bbox": bbox,
            "location": location,
            "evidence_text": text,
            "confidence": confidence,
        })
        return evidence_id

    texts = [text for text, _, _ in observations if text.strip()]
    image_eid = make_evidence(
        "；".join(texts) if texts else "整张照片未识别到文字。",
        None,
        None,
        "整张包装照片",
    )

    field_hits: dict[str, list] = {}

    # ---- field facts: model family + material_number (multiple per line ok)
    for text, bbox, confidence in observations:
        if _COMPAT_MODEL.search(text):
            key, pattern = "model_compatible", _COMPAT_MODEL
        elif _OLD_MODEL.search(text):
            key, pattern = "old_model", _OLD_MODEL
        elif _MODEL.search(text):
            key, pattern = "model", _MODEL
        else:
            key, pattern = None, None
        if key is not None:
            value = pattern.search(text).group("value")
            eid = make_evidence(text, bbox, confidence, "包装照片字段行")
            facts.append({"key": key, "status": _OBSERVED, "value": value, "evidence_refs": [eid]})
            field_hits.setdefault(key, []).append((bbox, eid))
        material = _MATERIAL_NUMBER.search(text)
        if material is not None:
            eid = make_evidence(text, bbox, confidence, "包装照片字段行")
            facts.append({
                "key": "material_number",
                "status": _OBSERVED,
                "value": material.group("value"),
                "evidence_refs": [eid],
            })
            field_hits.setdefault("material_number", []).append((bbox, eid))

    # ---- date facts: longest-first prefixes, split keys (§8.6/§8.9)
    for text, _, _ in observations:
        for key, value, source in _iter_dates(text):
            if value is None:
                eid = make_evidence(source, None, None, "日期字段行（值不可读）")
                facts.append({"key": key, "status": _UNREADABLE, "value": None, "evidence_refs": [eid]})
            else:
                eid = make_evidence(source, None, None, "日期字段行")
                facts.append({"key": key, "status": _OBSERVED, "value": value, "evidence_refs": [eid]})

    # ---- void_mark: never filtered out (§8.2), independent fact
    void_hit = None
    for index, (text, bbox, confidence) in enumerate(observations):
        if _VOID_PATTERN.search(text):
            void_hit = index
            break
    if not texts:
        facts.append({"key": "void_mark", "status": _UNREADABLE, "value": None, "evidence_refs": [image_eid]})
    elif void_hit is not None:
        text, bbox, confidence = observations[void_hit]
        eid = make_evidence(text, bbox, confidence, "作废标记行")
        facts.append({"key": "void_mark", "status": _OBSERVED, "value": "true", "evidence_refs": [eid]})
    else:
        facts.append({"key": "void_mark", "status": _OBSERVED, "value": "false", "evidence_refs": [image_eid]})

    # ---- relation facts folded into facts (§8.1), never a relations dict
    carrier_value, carrier_index = _carrier_value(observations)
    if carrier_value is None:
        facts.append({"key": "carrier", "status": _UNKNOWN, "value": None, "evidence_refs": [image_eid]})
    else:
        text, bbox, confidence = observations[carrier_index]
        eid = make_evidence(text, bbox, confidence, "载体关键词行")
        facts.append({"key": "carrier", "status": _OBSERVED, "value": carrier_value, "evidence_refs": [eid]})

    model_hits = field_hits.get("model", [])
    material_hits = field_hits.get("material_number", [])
    if model_hits and material_hits:
        (model_bbox, model_eid), (material_bbox, material_eid) = model_hits[0], material_hits[0]
        if model_bbox is not None and material_bbox is not None:
            facts.append({
                "key": "same_label",
                "status": _OBSERVED,
                "value": _same_label_value(model_bbox, material_bbox),
                "evidence_refs": [model_eid, material_eid],
            })
        else:
            facts.append({
                "key": "same_label",
                "status": _UNREADABLE,
                "value": None,
                "evidence_refs": [model_eid, material_eid],
            })
    elif model_hits or material_hits:
        present = model_hits[0][1] if model_hits else material_hits[0][1]
        facts.append({"key": "same_label", "status": _UNREADABLE, "value": None, "evidence_refs": [present]})

    if carrier_value == "attached_tag":
        link_hit = None
        for index, (text, _, _) in enumerate(observations):
            if any(kw in text for kw in _LINK_KW):
                link_hit = index
                break
        if link_hit is not None:
            text, bbox, confidence = observations[link_hit]
            eid = make_evidence(text, bbox, confidence, "连接件可见行")
            facts.append({"key": "tag_link_visible", "status": _OBSERVED, "value": "true", "evidence_refs": [eid]})
        else:
            facts.append({"key": "tag_link_visible", "status": _OBSERVED, "value": "false", "evidence_refs": [image_eid]})
