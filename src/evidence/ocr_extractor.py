"""Read R014 package photos through the C adapter and extract batch numbers."""

import re
from collections.abc import Callable
from functools import lru_cache
from numbers import Real

from .image_utils import get_image_size, pixel_bbox_to_normalized
from .ocr_fields import apply_fields
from .types import (
    EXECUTION_COMPLETED,
    EXECUTION_ERROR,
    FACT_STATUS_NOT_SUBMITTED,
    FACT_STATUS_OBSERVED,
    FACT_STATUS_UNREADABLE,
)


_BATCH_LINE = re.compile(
    r"^\s*(?:批\s*次\s*号|batch(?:\s+(?:number\b|no\b\.?))?\b)"
    r"\s*[:：]?\s*(?P<value>.*)$",
    re.IGNORECASE,
)
_UNREADABLE = "未从该包装照片中读出批次号。"


@lru_cache(maxsize=1)
def _get_ocr():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def _result(unit_id: str, status: str = EXECUTION_COMPLETED) -> dict:
    return {
        "schema_version": "team-0.2",
        "unit_id": unit_id,
        "execution_status": status,
        "facts": [],
        "evidence": [],
        "missing_materials": [],
        "conflicts": [],
        "warnings": [],
    }


def _error(unit_id: str, code: str, message: str) -> dict:
    return {
        **_result(unit_id, EXECUTION_ERROR),
        "error_code": code,
        "error_message": message,
    }


def _bounding_box(polygon, width: int, height: int) -> list[float] | None:
    if not isinstance(polygon, (list, tuple)) or len(polygon) != 4:
        return None
    if any(
        not isinstance(point, (list, tuple)) or len(point) != 2
        or not all(isinstance(coord, Real) and not isinstance(coord, bool) for coord in point)
        for point in polygon
    ):
        return None
    if any(not (0 <= x <= width and 0 <= y <= height) for x, y in polygon):
        return None
    xs, ys = zip(*polygon)
    bbox = pixel_bbox_to_normalized([min(xs), min(ys), max(xs), max(ys)], width, height)
    if bbox[0] < bbox[2] and bbox[1] < bbox[3]:
        return bbox
    return None


def _observations(lines, width: int, height: int) -> list[tuple]:
    if lines is None:
        return []
    if not isinstance(lines, (list, tuple)):
        raise ValueError("OCR lines must be a sequence")

    observations = []
    for line in lines:
        if not isinstance(line, (list, tuple)) or len(line) != 3 or not isinstance(line[1], str):
            raise ValueError("Invalid OCR line")
        polygon, text, score = line
        match = _BATCH_LINE.match(text)
        if match is None:
            continue
        value = match["value"] or None
        confidence = None
        if isinstance(score, Real) and not isinstance(score, bool) and 0 <= score <= 1:
            confidence = float(score)
        observations.append((value, text if value is not None else _UNREADABLE,
                             _bounding_box(polygon, width, height), confidence))
    return observations


def _line_observations(lines, width: int, height: int) -> list[tuple]:
    """Every OCR line (not only batch-number lines) as (text, bbox, confidence)."""
    if lines is None:
        return []
    if not isinstance(lines, (list, tuple)):
        raise ValueError("OCR lines must be a sequence")

    observations = []
    for line in lines:
        if not isinstance(line, (list, tuple)) or len(line) != 3 or not isinstance(line[1], str):
            raise ValueError("Invalid OCR line")
        polygon, text, score = line
        confidence = None
        if isinstance(score, Real) and not isinstance(score, bool) and 0 <= score <= 1:
            confidence = float(score)
        observations.append((text, _bounding_box(polygon, width, height), confidence))
    return observations


def _extended_extras(result: dict, context: dict, read_material, ocr) -> dict | None:
    """OCR the non-package materials (certificate pages, tag photos) and fold
    their facts/objects/relations into ``result``. Returns an error result if a
    material cannot be processed, else ``None``."""
    for material in context["materials"]:
        if material.get("role") == "package_photos":
            continue  # already handled by the main loop above
        try:
            image_bytes = read_material(material["material_id"])
        except Exception:
            return _error(result["unit_id"], "material_read_failed", "无法读取已提交的证明文件或附签材料。")
        if not isinstance(image_bytes, bytes):
            return _error(result["unit_id"], "material_read_failed", "材料读取器未返回图像字节。")
        size = get_image_size(image_bytes)
        if size is None:
            return _error(result["unit_id"], "corrupt_image", "证明文件或附签材料无法完整解码为 PNG 或 JPEG。")
        try:
            if ocr is None:
                ocr = _get_ocr()
        except ImportError:
            return _error(result["unit_id"], "ocr_not_configured", "当前环境未安装或无法导入识别器。")
        except Exception:
            return _error(result["unit_id"], "ocr_failed", "无法初始化识别器。")
        try:
            lines, _ = ocr(image_bytes)
            observations = _line_observations(lines, *size)
        except Exception:
            return _error(result["unit_id"], "ocr_failed", "识别失败或返回了无效结果。")
        apply_fields(result, material, observations)
    return None


def extract(
    context: dict,
    read_material: Callable[[str], bytes],
    *,
    ocr: Callable[[bytes], tuple] | None = None,
    extended: bool = False,
) -> dict:
    """Return OCR observations for the current audit unit, without deciding the rule.

    With ``extended=False`` (default) the result stays byte-identical to the
    R014-only contract. With ``extended=True`` the registered field and
    relation vocabulary from ``ocr_fields.py`` is folded into ``facts`` as
    well (A's interface decision §8.1), plus the object/relation structures
    required by C's B001 contract (``src.pipeline._check_b001_extract``):
    certificate pages and tag photos are OCR'd too, every extended fact
    carries an ``object_id``. Enable it through the pipeline config via
    ``src.evidence.ocr_full:extract``.
    """
    unit_id = context["audit_unit_id"]
    photos = [material for material in context["materials"] if material["role"] == "package_photos"]
    result = _result(unit_id)
    if not photos:
        result["missing_materials"].append("package_photos")
        result["facts"].append({
            "key": "batch_number",
            "status": FACT_STATUS_NOT_SUBMITTED,
            "value": None,
            "evidence_refs": [],
        })
        if extended:
            error = _extended_extras(result, context, read_material, ocr)
            if error is not None:
                return error
        return result

    first_observed = None
    for photo in photos:
        material_id = photo["material_id"]
        try:
            image_bytes = read_material(material_id)
        except Exception:
            return _error(unit_id, "material_read_failed", "无法读取已提交的包装照片。")
        if not isinstance(image_bytes, bytes):
            return _error(unit_id, "material_read_failed", "材料读取器未返回图像字节。")
        size = get_image_size(image_bytes)
        if size is None:
            return _error(unit_id, "corrupt_image", "包装照片无法完整解码为 PNG 或 JPEG。")

        try:
            if ocr is None:
                ocr = _get_ocr()
        except ImportError:
            return _error(unit_id, "ocr_not_configured", "当前环境未安装或无法导入批次号识别器。")
        except Exception:
            return _error(unit_id, "ocr_failed", "无法初始化批次号识别器。")
        try:
            lines, _ = ocr(image_bytes)
            observations = _observations(lines, *size)
        except Exception:
            return _error(unit_id, "ocr_failed", "批次号识别失败或返回了无效结果。")

        for value, text, bbox, confidence in observations or [(None, _UNREADABLE, None, None)]:
            evidence_id = f"batch_number_{len(result['evidence']) + 1}"
            result["evidence"].append({
                "evidence_id": evidence_id,
                "source": "package_image",
                "material_id": material_id,
                "page": photo["page_index"],
                "bbox": bbox,
                "location": "包装照片批次号行" if bbox is not None else "包装照片",
                "evidence_text": text,
                "confidence": confidence,
            })
            result["facts"].append({
                "key": "batch_number",
                "status": FACT_STATUS_UNREADABLE if value is None else FACT_STATUS_OBSERVED,
                "value": value,
                "evidence_refs": [evidence_id],
            })
            if value is None:
                continue
            if first_observed is None:
                first_observed = (value, evidence_id)
            elif value != first_observed[0]:
                result["conflicts"].append({
                    "field": "batch_number",
                    "left": first_observed[0],
                    "right": value,
                    "reason": "识别出的批次号原文不同。",
                    "evidence_refs": [first_observed[1], evidence_id],
                })
        if extended:
            apply_fields(result, photo, _line_observations(lines, *size))
    if extended:
        error = _extended_extras(result, context, read_material, ocr)
        if error is not None:
            return error
    return result
