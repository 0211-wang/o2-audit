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
- ``bbox``: the matched line's normalized bbox; for unreadable targets the
  whole page [0, 0, 1, 1] is the honest "cannot localize" region
  (bbox_ok requires x1<x2 and y1<y2).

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
    except (KeyError, TypeError):
        return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}
    except Exception:
        # annotator-level failures are traced by the pipeline; an unreadable
        # target is the honest answer for a material we cannot even open
        return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}
    if not isinstance(image_bytes, bytes):
        return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}

    size = get_image_size(image_bytes)
    if size is None:
        # undecodable / PDF page: the target line genuinely cannot be read
        return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}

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
                "value": unicodedata.normalize("NFKC", text).strip(),
                "status": status,
                "bbox": bbox if bbox is not None else _WHOLE_PAGE,
            }
    return {"value": None, "status": "unreadable", "bbox": _WHOLE_PAGE}
