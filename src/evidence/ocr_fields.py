# -*- coding: utf-8 -*-
"""Extended OCR field extraction — implements A's interface decisions.

Reference: docs/team_a_r014.md §8 (interface decisions, 2026-11-16).

Contract rules implemented here:
- §8.1  Relational verdicts (same_label / carrier / tag_link_visible) are
        folded into ``facts`` as boolean facts with ``"true"`` / ``"false"``
        string values; C's ``relations[]`` layer additionally carries the
        structural relations (label_on_carrier, tag_attached_to_package —
        the latter's status follows the connection verdict: observed when
        the connection is visible, unknown when it cannot be confirmed).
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

Label independence (official 口径 "同一图片可能包含多张独立标签") is
implemented via spatial clustering: OCR lines of one photo are grouped into
label clusters (``_cluster_observations``); every cluster becomes its own
``label`` object with dedicated evidence, and every fact read from a line
carries that cluster's ``object_id``. same_label is a per-cluster verdict:
"true" when model+material_number share a cluster, "false" when they only
appear in different clusters.
"""

from __future__ import annotations

import re
from typing import Optional

from .types import (
    FACT_STATUS_ABSENT,
    FACT_STATUS_OBSERVED,
    FACT_STATUS_UNREADABLE,
    FACT_STATUS_UNKNOWN,
)

_OBSERVED = FACT_STATUS_OBSERVED
_ABSENT = FACT_STATUS_ABSENT
_UNREADABLE = FACT_STATUS_UNREADABLE
_UNKNOWN = FACT_STATUS_UNKNOWN

# ---------------------------------------------------------------------------
# Field patterns — 兼容型号 / 旧型号 MUST be tested before 型号 (substring).
# The value group must not start with a colon: ``\S+`` alone lets the regex
# backtrack into "：" itself when no value follows the keyword
# ("型号：" alone would yield value="：" instead of no match).
# ---------------------------------------------------------------------------

_VALUE = r"(?P<value>[^\s:：]\S*)"

_COMPAT_MODEL = re.compile(r"兼容型号\s*[:：]?\s*" + _VALUE)
_OLD_MODEL = re.compile(r"(?:旧型号|原型号)\s*[:：]?\s*" + _VALUE)
_COVERED_MODEL = re.compile(r"覆盖型号\s*[:：]?\s*" + _VALUE)
_MODEL = re.compile(r"(?:型号|Model|MODEL)\s*[:：]?\s*" + _VALUE)
_MATERIAL_NUMBER = re.compile(
    r"(?:材料编号|材料号|Material\s*No\.?|Material)\s*[:：]?\s*" + _VALUE,
    re.IGNORECASE,
)

# Field-name heads: the keyword is on the line but the value regex fails
# (e.g. "型号：" with the value occluded or cut off). C's B001 口径: this is
# ``unreadable`` + the occluded line's bbox — NOT ``absent`` (which is only
# for a fully readable photo where the field name is nowhere to be seen).
_FIELD_PATTERNS = (
    ("model_compatible", _COMPAT_MODEL),
    ("old_model", _OLD_MODEL),
    ("covered_models", _COVERED_MODEL),
    ("model", _MODEL),
)
_FIELD_HEADS = (
    ("model_compatible", re.compile(r"兼容型号")),
    ("old_model", re.compile(r"(?:旧型号|原型号)")),
    ("covered_models", re.compile(r"覆盖型号")),
    ("model", re.compile(r"(?:型号|Model|MODEL)")),
)
_MATERIAL_HEAD = re.compile(r"(?:材料编号|材料号|Material\s*No\.?|Material)", re.IGNORECASE)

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

# Geometric override for the carrier verdict: when the photo only carries an
# outer-package keyword (e.g. a bare "外包装" corner label on an otherwise
# empty package frame) while every field line sits outside that keyword's
# neighbourhood, the label is on a separate tag, not on the package surface
# (C's M3 公开集 90mm 附签 3.1 case: no 附签/吊牌 text anywhere, but the
# fields sit in an independent frame on the right of the package frame).
_CARRIER_REGION_MARGIN = 0.15  # normalized slack around the keyword line

_MAX_DATE_GAP = 24  # characters allowed between keyword and its date value


def _is_field_line(text: str) -> bool:
    return any(p.search(text) for _, p in _FIELD_PATTERNS) or _MATERIAL_NUMBER.search(text)


def _fields_near(observations, anchor_box) -> bool:
    """True when at least one locatable field line falls within the carrier
    keyword's neighbourhood (label printed on that surface). Without any
    locatable field line the geometric test is inconclusive → keep the
    keyword verdict (True)."""
    if anchor_box is None:
        return True
    ax1, ay1, ax2, ay2 = anchor_box
    seen = False
    for text, bbox, _ in observations:
        if bbox is None or not _is_field_line(text):
            continue
        seen = True
        if (bbox[0] <= ax2 + _CARRIER_REGION_MARGIN and bbox[2] >= ax1 - _CARRIER_REGION_MARGIN
                and bbox[1] <= ay2 + _CARRIER_REGION_MARGIN and bbox[3] >= ay1 - _CARRIER_REGION_MARGIN):
            return True
    return not seen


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
        # evidence text keeps the keyword prefix ("有效起始日：2025-01-01")
        yield key, value, text[idx: idx + len(kw) + match.end()].strip()
        pos = idx + len(kw) + match.end()


_CLUSTER_GAP = 0.15  # normalized gap below which two lines share one label


def _union_bbox(boxes):
    return [
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    ]


def _cluster_observations(observations) -> list[list[int]]:
    """Group OCR lines into spatial clusters, one per independent label.

    The official 口径 requires per-label independence ("同一图片可能包含
    多张独立标签"). Lines are clustered greedily: a line joins the first
    cluster whose union box is within ``_CLUSTER_GAP`` on both axes (a
    negative gap means the boxes overlap). Lines without a usable bbox stay
    cluster-less. Returns one list of line indices per cluster.
    """
    clusters: list[list[int]] = []
    unions: list[list[float]] = []
    for index, (_, bbox, _) in enumerate(observations):
        if bbox is None:
            continue
        target = None
        for number, union in enumerate(unions):
            gap_x = max(union[0] - bbox[2], bbox[0] - union[2])
            gap_y = max(union[1] - bbox[3], bbox[1] - union[3])
            if gap_x <= _CLUSTER_GAP and gap_y <= _CLUSTER_GAP:
                target = number
                break
        if target is None:
            clusters.append([index])
            unions.append([bbox[0], bbox[1], bbox[2], bbox[3]])
        else:
            clusters[target].append(index)
            unions[target] = _union_bbox([unions[target], bbox])
    return clusters


def _carrier_value(observations, role: str) -> tuple[Optional[str], Optional[int]]:
    """(value, line_index) — None value means 'cannot tell' (status unknown).

    Priority (C's B001 口径, cf. tests/test_output_mapping.py):
    1. ``tag_photos`` role: the photo is a shot of the hanging tag itself
       (attached_tag) — role geometry wins over any wording;
    2. a strong tag keyword (吊牌/附签/挂签/挂牌) anywhere in the OCR: the
       photo visibly shows an attached tag — direct evidence beats the
       "外包装" wording that may simply name the packaging (错例 1: 90mm
       附签图里出现"外包装"字样不得把载体带偏成 outer_package);
    3. field geometry (any role): an "外包装" keyword whose neighbourhood
       contains no field line while all fields sit elsewhere — the label is
       on an independent tag, connected to the package (M3 公开集 90mm
       附签 3.1);
    4. ``package_photos`` role: the shot is the package surface
       (outer_package);
    5. for materials without a known role: outer keywords then weak tag
       keywords, else unknown (a VLM pass can later replace this fallback).
    """
    if role == "tag_photos":
        return "attached_tag", None
    strong = weak = outer = None
    for index, (text, _, _) in enumerate(observations):
        if strong is None and any(kw in text for kw in _CARRIER_STRONG_TAG):
            strong = index
        if weak is None and any(kw in text for kw in _CARRIER_WEAK_TAG):
            weak = index
        if outer is None and any(kw in text for kw in _CARRIER_OUTER):
            outer = index
    if strong is not None:
        return "attached_tag", strong
    if outer is not None and not _fields_near(observations, observations[outer][1]):
        # 外包装 keyword present, but every locatable field line sits outside
        # the keyword's neighbourhood — the label is on an independent tag
        # (M3 公开集 90mm 附签 3.1: bare 外包装 corner text on an empty
        # package frame + a separate label frame; role alone must not force
        # outer_package — same principle as 错例 1, geometric evidence beats
        # wording).
        return "attached_tag", outer
    if role == "package_photos":
        return "outer_package", None
    if outer is not None:
        return "outer_package", outer
    if weak is not None:
        return "attached_tag", weak
    return None, None


def apply_fields(result: dict, photo: dict, observations: list[tuple]) -> None:
    """Append extended facts + evidence for one photo into ``result``.

    ``observations`` is the list of (text, normalized bbox, confidence) for
    every OCR line of this photo (not only batch-number lines).

    Role awareness (C's B001 contract, src/pipeline.py ``_check_b001_extract``):
    - package/tag photos are split into spatial label clusters; every cluster
      becomes its own ``label`` object with dedicated evidence, bound to the
      carrier object through a ``label_on_carrier`` relation;
    - certificate_pages yield a ``certificate`` object and the certificate
      vocabulary (certificate_no, covered_models, valid_from/valid_to);
    - every extended fact carries ``object_id`` referencing an emitted object,
      so facts stay attributable to the specific label they were read from.
    """
    facts = result["facts"]
    evidence = result["evidence"]
    material_id = photo["material_id"]
    page = photo["page_index"]
    role = photo.get("role") or "package_photos"
    objects = result.setdefault("objects", [])
    relations = result.setdefault("relations", [])

    if role == "certificate_pages":
        source = "certificate"
        field_location = "证明文件字段行"
    else:
        source = "package_image"
        field_location = "包装照片字段行"

    counter = len(evidence)

    def make_evidence(text: str, bbox, confidence, location: str) -> str:
        nonlocal counter
        counter += 1
        evidence_id = f"field_{counter}"
        evidence.append({
            "evidence_id": evidence_id,
            "source": source,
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
        "证明文件全页" if role == "certificate_pages" else "整张包装照片",
    )

    # ---- label clustering: every spatially separated label gets its own
    # object and its own evidence row (同图两张标签需要各自的对象和证据).
    clusters = _cluster_observations(observations)
    cluster_of_line: dict[int, str] = {}
    cluster_evidence: dict[str, str] = {}
    if role != "certificate_pages":
        for number, members in enumerate(clusters):
            label_id = f"{material_id}_label{number + 1}"
            for line_index in members:
                cluster_of_line[line_index] = label_id
            union = _union_bbox([observations[i][1] for i in members])
            cluster_text = "；".join(
                observations[i][0] for i in members if observations[i][0].strip()
            )
            eid = make_evidence(
                cluster_text or "标签区域未识别到文字。",
                union,
                None,
                f"标签区域{number + 1}",
            )
            cluster_evidence[label_id] = eid

    # ---- carrier verdict first: the object kind follows it (an attached tag
    # photo carries a ``tag`` object; anything else a ``package`` object).
    carrier_value, carrier_index = _carrier_value(observations, role)

    # ---- objects (C's B001 contract)
    if role == "certificate_pages":
        object_id = f"{material_id}_certificate"
        objects.append({
            "object_id": object_id,
            "kind": "certificate",
            "evidence_refs": [image_eid],
        })
    else:
        carrier_kind = "tag" if carrier_value == "attached_tag" else "package"
        carrier_id = f"{material_id}_{carrier_kind}"
        if clusters:
            for number, members in enumerate(clusters):
                label_id = f"{material_id}_label{number + 1}"
                objects.append({
                    "object_id": label_id,
                    "kind": "label",
                    "evidence_refs": [cluster_evidence[label_id]],
                })
                relations.append({
                    "kind": "label_on_carrier",
                    "from_object_id": label_id,
                    "to_object_id": carrier_id,
                    "status": "observed",
                    "evidence_refs": [cluster_evidence[label_id]],
                })
        else:
            object_id = f"{material_id}_label"
            objects.append({
                "object_id": object_id,
                "kind": "label",
                "evidence_refs": [image_eid],
            })
            relations.append({
                "kind": "label_on_carrier",
                "from_object_id": object_id,
                "to_object_id": carrier_id,
                "status": "observed",
                "evidence_refs": [image_eid],
            })
        objects.append({
            "object_id": carrier_id,
            "kind": carrier_kind,
            "evidence_refs": [image_eid],
        })
    # Default owner for facts whose OCR line carries no usable bbox: the
    # first label cluster for package photos, otherwise the emitted object.
    if role != "certificate_pages" and clusters:
        fallback_object = f"{material_id}_label1"
    else:
        fallback_object = object_id

    field_hits: dict[str, list] = {}
    unreadable_keys: set[str] = set()

    # ---- field facts: model family + material/certificate number (multiple per line ok)
    # A full match (keyword + value) yields ``observed``; a head-only match
    # (keyword present, value occluded/missing) yields ``unreadable`` with the
    # occluded line's bbox — C's B001 口径 "遮挡 ≠ 缺失".
    for line_index, (text, bbox, confidence) in enumerate(observations):
        owner = cluster_of_line.get(line_index, fallback_object)
        key = None
        match = None
        for candidate, pattern in _FIELD_PATTERNS:
            match = pattern.search(text)
            if match is not None:
                key = candidate
                break
        if key is None:
            for candidate, head in _FIELD_HEADS:
                if head.search(text):
                    key = candidate
                    break
        if key is not None:
            eid = make_evidence(text, bbox, confidence, field_location)
            if match is not None:
                facts.append({
                    "key": key, "status": _OBSERVED, "value": match.group("value"),
                    "object_id": owner, "evidence_refs": [eid],
                })
                field_hits.setdefault(key, []).append((bbox, eid, owner))
            else:
                facts.append({
                    "key": key, "status": _UNREADABLE, "value": None,
                    "object_id": owner, "evidence_refs": [eid],
                })
                unreadable_keys.add(key)
        if role == "certificate_pages":
            number_key = "certificate_no"
        else:
            number_key = "material_number"
        material = _MATERIAL_NUMBER.search(text)
        if material is not None:
            eid = make_evidence(text, bbox, confidence, field_location)
            facts.append({
                "key": number_key,
                "status": _OBSERVED,
                "value": material.group("value"),
                "object_id": owner,
                "evidence_refs": [eid],
            })
            field_hits.setdefault(number_key, []).append((bbox, eid, owner))
        elif _MATERIAL_HEAD.search(text):
            # 材料编号字段名在但值不可读（如"材料编号："被裁切）→ unreadable
            eid = make_evidence(text, bbox, confidence, field_location)
            facts.append({
                "key": number_key, "status": _UNREADABLE, "value": None,
                "object_id": owner, "evidence_refs": [eid],
            })
            unreadable_keys.add(number_key)

    # ---- date facts: longest-first prefixes, split keys (§8.6/§8.9)
    date_keys_seen: set[str] = set()
    for line_index, (text, bbox, _) in enumerate(observations):
        owner = cluster_of_line.get(line_index, fallback_object)
        for key, value, source_text in _iter_dates(text):
            date_keys_seen.add(key)
            # evidence keeps the keyword prefix and the line's bbox so the
            # date region stays locatable (IoU-checkable downstream)
            if value is None:
                eid = make_evidence(source_text, bbox, None, "日期字段行（值不可读）")
                facts.append({
                    "key": key, "status": _UNREADABLE, "value": None,
                    "object_id": owner, "evidence_refs": [eid],
                })
            else:
                eid = make_evidence(source_text, bbox, None, "日期字段行")
                facts.append({
                    "key": key, "status": _OBSERVED, "value": value,
                    "object_id": owner, "evidence_refs": [eid],
                })

    # ---- absent: the photo was read completely and clearly, yet the field
    # is not there (A's §3: "该面没有该字段" → absent; ≠ unreadable — a field
    # whose name is present but value occluded already emitted ``unreadable``
    # above and must NOT also be declared absent).
    if texts:
        if role == "certificate_pages":
            required_keys = ("certificate_no", "covered_models", "valid_from", "valid_to")
        else:
            required_keys = ("model", "material_number")
        for key in required_keys:
            if key in field_hits or key in unreadable_keys or key in date_keys_seen:
                continue
            facts.append({
                "key": key, "status": _ABSENT, "value": None,
                "object_id": fallback_object, "evidence_refs": [image_eid],
            })

    # ---- void_mark: never filtered out (§8.2), independent fact
    void_hit = None
    for index, (text, bbox, confidence) in enumerate(observations):
        if _VOID_PATTERN.search(text):
            void_hit = index
            break
    if void_hit is not None:
        text, bbox, confidence = observations[void_hit]
        eid = make_evidence(text, bbox, confidence, "作废标记行")
        facts.append({
            "key": "void_mark", "status": _OBSERVED, "value": "true",
            "object_id": cluster_of_line.get(void_hit, fallback_object),
            "evidence_refs": [eid],
        })
    elif not texts:
        facts.append({
            "key": "void_mark", "status": _UNREADABLE, "value": None,
            "object_id": fallback_object, "evidence_refs": [image_eid],
        })
    else:
        # no void keyword anywhere: report false per independent label
        owners = sorted(set(cluster_of_line.values())) or [fallback_object]
        for owner in owners:
            facts.append({
                "key": "void_mark", "status": _OBSERVED, "value": "false",
                "object_id": owner, "evidence_refs": [image_eid],
            })

    if role == "certificate_pages":
        return

    # ---- relation facts folded into facts (§8.1); the C-side relations[]
    # entries (label_on_carrier above, tag_attached_to_package below) mirror
    # them so C's pipeline contract keeps a well-formed relation layer.
    if carrier_value is None:
        facts.append({
            "key": "carrier", "status": _UNKNOWN, "value": None,
            "object_id": carrier_id, "evidence_refs": [image_eid],
        })
    elif carrier_index is None:
        # role-driven verdict: the whole photo is the geometric evidence
        facts.append({
            "key": "carrier", "status": _OBSERVED, "value": carrier_value,
            "object_id": carrier_id, "evidence_refs": [image_eid],
        })
    else:
        text, bbox, confidence = observations[carrier_index]
        eid = make_evidence(text, bbox, confidence, "载体关键词行")
        facts.append({
            "key": "carrier", "status": _OBSERVED, "value": carrier_value,
            "object_id": carrier_id, "evidence_refs": [eid],
        })

    # same_label is judged per label cluster (§169 of team_a_r014.md allows
    # one fact per label group): a cluster carrying both the model and the
    # material number yields "true"; when the two fields only ever appear in
    # different clusters the result is "false" (同图两张标签各自独立).
    model_hits = field_hits.get("model", [])
    material_hits = field_hits.get("material_number", [])
    if model_hits and material_hits:
        model_clusters = {hit[2] for hit in model_hits}
        material_clusters = {hit[2] for hit in material_hits}
        shared = model_clusters & material_clusters
        if shared:
            for owner in sorted(shared, key=str):
                refs = [
                    eid for _, eid, hit_owner in model_hits + material_hits
                    if hit_owner == owner
                ]
                facts.append({
                    "key": "same_label", "status": _OBSERVED, "value": "true",
                    "object_id": owner, "evidence_refs": refs,
                })
        else:
            owner = sorted(model_clusters | material_clusters, key=str)[0]
            facts.append({
                "key": "same_label", "status": _OBSERVED, "value": "false",
                "object_id": owner,
                "evidence_refs": [hit[1] for hit in model_hits + material_hits],
            })
    elif model_hits or material_hits:
        present = model_hits[0] if model_hits else material_hits[0]
        facts.append({
            "key": "same_label", "status": _UNREADABLE, "value": None,
            "object_id": present[2], "evidence_refs": [present[1]],
        })

    if carrier_value == "attached_tag":
        link_hit = None
        for index, (text, _, _) in enumerate(observations):
            if any(kw in text for kw in _LINK_KW):
                link_hit = index
                break
        outer_line = next(
            (i for i, (text, _, _) in enumerate(observations)
             if any(kw in text for kw in _CARRIER_OUTER)),
            None,
        )
        if link_hit is not None:
            text, bbox, confidence = observations[link_hit]
            eid = make_evidence(text, bbox, confidence, "连接件可见行")
            link_status, link_eid = "observed", eid
            facts.append({
                "key": "tag_link_visible", "status": _OBSERVED, "value": "true",
                "object_id": carrier_id, "evidence_refs": [eid],
            })
        elif (
            outer_line is not None
            and not _fields_near(observations, observations[outer_line][1])
        ):
            # 附签与包装同框（M3 公开集 pass 例）：字段几何已证明标签不在
            # 外包装上（carrier 因此翻成 attached_tag），而同一张照片又拍
            # 到外包装框——包装与附签同框，连接关系直接可见，无需"连接"字样。
            text, bbox, confidence = observations[outer_line]
            eid = make_evidence(text, bbox, confidence, "附签与包装同框行")
            link_status, link_eid = "observed", eid
            facts.append({
                "key": "tag_link_visible", "status": _OBSERVED, "value": "true",
                "object_id": carrier_id, "evidence_refs": [eid],
            })
        else:
            # C's B001 口径: 仅"未识别到连接关键词"不能证明连接不存在——
            # OCR 判定不了拍摄范围是否完整清晰，所以发 unknown（value=null）
            # 而不是 false。A 的判定器对无可判读连接事实走
            # b001_tag_link_unknown（ambiguous），只有显式 false 才 reject。
            link_status, link_eid = "unknown", image_eid
            facts.append({
                "key": "tag_link_visible", "status": _UNKNOWN, "value": None,
                "object_id": carrier_id, "evidence_refs": [image_eid],
            })
        # tag_attached_to_package follows the connection status (official
        # synthetic cases: visible connection → observed, occluded → unknown).
        # The relation needs a package object to point at; units without a
        # package photo emit no relation rather than a dangling endpoint.
        package_object = next(
            (obj for obj in objects if obj.get("kind") == "package"), None
        )
        if package_object is not None and package_object["object_id"] != carrier_id:
            relations.append({
                "kind": "tag_attached_to_package",
                "from_object_id": carrier_id,
                "to_object_id": package_object["object_id"],
                "status": link_status,
                "evidence_refs": [link_eid],
            })
