# -*- coding: utf-8 -*-
"""Annotation adapter for the ``annotate`` command (config key ``annotator``).

Contract (``src.annotation._extract_target``): the adapter is called as
``annotate(context, target, read_material)`` and must return exactly
``{"value", "status", "bbox"}`` — nothing more, nothing less. The whole-unit
audit (label) is computed separately by the extractor + judge; this adapter
only answers the per-target extraction request.

Official targets (02_协议与评分/标注任务与样例.md) are full-field-line
requests, e.g. "提取指定材料中的型号完整文本行，包含字段名。不可读时
value=null，框选该行或其遮挡区域。". Conventions honoured here:

- ``target`` text is parsed for the registered field vocabulary (材料编号 /
  型号 family); the matching OCR line is returned verbatim (field name
  included), NFKC-normalized and stripped.
- ``status``: "value" when a matching line was read; "invalid_value" when the
  编号 value is readable but violates the explicit format convention
  (QLAB- + exactly 6 digits, per 标注任务与样例.md: the full field line and
  the line bbox are still returned); "unreadable" (value JSON null) when the
  field is absent, the material cannot be decoded, or the request names no
  known field. We never fabricate an answer.
- ``bbox``: the matched line's normalized bbox. For occluded targets (field
  head readable, value covered) the bbox localizes the head line plus its
  occluded region — adjacent blank OCR blocks merged verbatim when detected,
  else a deterministic geometric estimate; for targets with no readable
  field at all the whole page [0, 0, 1, 1] is the honest "cannot localize"
  region (bbox_ok requires x1<x2 and y1<y2). Read/decode failures raise:
  协议「不得伪造 unreadable 代替执行故障」.

Wire it in through config.json before ``build``:
``"annotator": "src.evidence.annotate_extractor:annotate"``
"""

import re
import unicodedata

from .image_utils import get_image_size
from .ocr_extractor import _get_ocr, _line_observations
from .ocr_fields import (
    _COMPAT_MODEL,
    _COVERED_MODEL,
    _FIELD_HEADS,
    _MATERIAL_HEAD,
    _MATERIAL_NUMBER,
    _MODEL,
    _OLD_MODEL,
)

_WHOLE_PAGE = [0.0, 0.0, 1.0, 1.0]

# Explicit format convention for the 编号 (B001 第 1 项 / R013): uppercase
# QLAB- prefix followed by exactly 6 decimal digits. Facts keep reporting the
# raw value with status "observed" (A judges the format on its side); the
# annotation adapter alone translates a readable-but-illegal number into
# "invalid_value" (标注任务与样例.md §7).
_LEGAL_MATERIAL_NUMBER = re.compile(r"QLAB-\d{6}")

# Field-head vocabulary (keyword without a readable value — e.g. "型号：" with
# the value occluded). Same names as the full-value patterns.
_HEAD_BY_NAME = dict(_FIELD_HEADS) | {"material_number": _MATERIAL_HEAD}

# Occluded-region geometry (M3 public-annotation-2): when only the field head
# is readable, the occlusion starts right of the head text. If OCR detected
# adjacent blank blocks they are merged verbatim; otherwise the occluded area
# is estimated from the head line itself: extend right by two line heights,
# pad y by a quarter height each side — the honest "cannot read the value but
# the field is here" region (value stays null, 协议：不猜测被遮挡的内容).
_OCCLUSION_RIGHT_XH = 2.0
_OCCLUSION_Y_PAD = 0.25


def _blankish(text: str) -> bool:
    """A detection without CJK/latin/digit content — frame or occlusion block."""
    return not re.search(r"[\u4e00-\u9fff0-9A-Za-z]", text or "")


# OCR sometimes inserts a spurious space before the field colon ("型号 :X" for
# a label printed as "型号：X" — see M3 public-annotation-1). The scorer's
# NFKC+strip keeps internal spaces exact, so the artifact must be cleaned at
# the source; the surrounding facts keep the raw text (A's model comparison
# already ignores spaces per 规则总则).
_SPURIOUS_SPACE = re.compile(r"\s+([:：])")


def _clean_value(text: str) -> str:
    return unicodedata.normalize("NFKC", _SPURIOUS_SPACE.sub(r"\1", text)).strip()


def _occluded_bbox(head_bbox, observations):
    """Union the head line with adjacent blank blocks to its right; fall back
    to a deterministic geometric estimate of the occluded region."""
    merged = list(head_bbox)
    blanks = sorted(
        (bbox for text, bbox, _ in observations
         if bbox is not None and _blankish(text)),
        key=lambda b: b[0],
    )
    absorbed = False
    for box in blanks:
        y_overlap = min(merged[3], box[3]) - max(merged[1], box[1])
        if y_overlap <= 0:
            continue
        gap = box[0] - merged[2]
        if -0.01 <= gap <= 0.05:
            merged = [
                min(merged[0], box[0]), min(merged[1], box[1]),
                max(merged[2], box[2]), max(merged[3], box[3]),
            ]
            absorbed = True
    if not absorbed:
        height = max(head_bbox[3] - head_bbox[1], 1e-6)
        pad = height * _OCCLUSION_Y_PAD
        merged = [
            head_bbox[0],
            max(0.0, head_bbox[1] - pad),
            min(1.0, head_bbox[2] + _OCCLUSION_RIGHT_XH * height),
            min(1.0, head_bbox[3] + pad),
        ]
    return merged


def _wanted_fields(instruction: str) -> list[tuple[str, re.Pattern]]:
    """Ordered (name, pattern) list derived from the target instruction.

    Longest vocabulary first, so 兼容型号 / 覆盖型号 win over the bare 型号
    (mirrors the substring precedence used by ``ocr_fields.apply_fields``).
    """
    fields: list[tuple[str, re.Pattern]] = []
    if re.search(r"材料编号|材料号|material", instruction, re.IGNORECASE):
        fields.append(("material_number", _MATERIAL_NUMBER))
    if "兼容型号" in instruction:
        fields.append(("model_compatible", _COMPAT_MODEL))
    elif re.search(r"旧型号|原型号", instruction):
        fields.append(("old_model", _OLD_MODEL))
    elif "覆盖型号" in instruction:
        fields.append(("covered_models", _COVERED_MODEL))
    elif re.search(r"型号|model", instruction, re.IGNORECASE):
        fields.append(("model", _MODEL))
    return fields


def _readable(text: str) -> bool:
    return bool(text and text.strip())


def annotate(context: dict, target: dict, read_material, *, ocr=None) -> dict:
    """Answer one annotation target with the OCR line that carries the field."""
    instruction = target.get("target") if isinstance(target, dict) else ""
    instruction = instruction if isinstance(instruction, str) else ""

    try:
        image_bytes = read_material(target["material_id"])
    except KeyError as exc:
        # missing material_id is a target-contract defect, not an unreadable
        # target (协议：不得伪造 unreadable 代替执行故障)
        raise RuntimeError(f"annotation target has no resolvable material_id: {exc}") from exc
    except Exception as exc:
        # read failures are execution faults: the pipeline records them in the
        # trace; faking "unreadable" would misreport them as target answers
        raise RuntimeError(f"material read failed: {exc}") from exc
    if not isinstance(image_bytes, bytes):
        raise RuntimeError("read_material returned a non-bytes payload")

    size = get_image_size(image_bytes)
    if size is None:
        # undecodable / PDF page: an execution fault — never fake unreadable
        raise RuntimeError("material image cannot be decoded")

    if ocr is None:
        ocr = _get_ocr()  # ImportError propagates: never fake an answer
    lines, _ = ocr(image_bytes)
    observations = _line_observations(lines, *size)

    wanted = _wanted_fields(instruction)
    if not wanted:
        # instruction names no registered field: never guess an answer
        return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}
    for name, pattern in wanted:
        for text, bbox, confidence in observations:
            if pattern.search(text) is None:
                continue
            if not _readable(text):
                continue
            status = "value"
            if name == "material_number":
                # 可读但编号违反明确格式约定 → invalid_value；完整字段行
                # 和行框照常返回（协议：只看本目标字段自身的违规）。
                raw = pattern.search(text).group("value")
                normalized = unicodedata.normalize("NFKC", raw).strip()
                if _LEGAL_MATERIAL_NUMBER.fullmatch(normalized) is None:
                    status = "invalid_value"
            return {
                "value": _clean_value(text),
                "status": status,
                "bbox": bbox if bbox is not None else _WHOLE_PAGE,
            }

    # ---- head-only fallback: the field keyword IS readable but its value is
    # occluded/missing (e.g. "型号：" with the value covered). The target is
    # present, so status stays "unreadable" with value=null — but the bbox
    # localizes the field head plus its occluded region (标注任务与样例.md:
    # "框选该行或其遮挡区域"), not the whole page.
    for name, _ in wanted:
        head = _HEAD_BY_NAME.get(name)
        if head is None:
            continue
        for text, bbox, confidence in observations:
            if bbox is None or head.search(text) is None:
                continue
            return {
                "value": None,
                "status": "unreadable",
                "bbox": _occluded_bbox(bbox, observations),
            }
    return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}
