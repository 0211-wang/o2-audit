
# -*- coding: utf-8 -*-
"""阶段4：扩展 facts 抽取 + evidence 输出（按 team-0.2 合约）"""

from __future__ import annotations

import re
from typing import Optional

from rapidocr_onnxruntime import RapidOCR

# ============ 正则 ============

_BATCH_NUMBER_STRICT = re.compile(r"\d{8}-\d{3}")
_BATCH_NUMBER_LOOSE = re.compile(r"\d{6,8}-\d{2,4}")

_MODEL_PATTERNS = [
    re.compile(r"(?:型号|Model|MODEL)[:：\s]*([A-Za-z0-9\-]+)"),
    re.compile(r"\b([A-Z]{1,3}\d{3,6}[A-Z]{0,2})\b"),
]

_MATERIAL_NUMBER_PATTERNS = [
    re.compile(r"(?:材料编号|Material)[:：\s]*([A-Za-z0-9\-]+)"),
    re.compile(r"\b(MAT[-_]?\d{4,8})\b"),
]

_DATE_PATTERNS = [
    re.compile(r"\b(\d{4}[-/]\d{2}[-/]\d{2})\b"),
    re.compile(r"\b(\d{8})\b"),
]

_VOID_MARKERS = ["作废", "VOID", "void", "作废标记", "CANCELLED"]

# ============ 抽取器 ============

class OCRExtractor:
    def __init__(self, provider="rapidocr", model_size="small"):
        self._provider = provider
        self._model_size = model_size
        self._ocr = None

    def _get_ocr(self):
        if self._ocr is None:
            self._ocr = RapidOCR()
        return self._ocr

    def _run_ocr(self, image_path: str) -> list[str]:
        ocr = self._get_ocr()
        result, _ = ocr(image_path)
        if not result:
            return []
        return [line[1] for line in result if len(line) > 1 and line[1]]

    # ---- 各字段抽取 ----

    def _extract_batch_number(self, texts: list[str]) -> Optional[dict]:
        for text in texts:
            if _BATCH_NUMBER_STRICT.fullmatch(text.strip()):
                return {"key": "batch_number", "value": text.strip(), "status": "observed"}
        for text in texts:
            if _BATCH_NUMBER_LOOSE.search(text.strip()):
                raw = _BATCH_NUMBER_LOOSE.search(text.strip()).group()
                return {"key": "batch_number", "value": raw, "status": "observed"}
        return None

    def _extract_model(self, texts: list[str]) -> Optional[dict]:
        for text in texts:
            for pattern in _MODEL_PATTERNS:
                m = pattern.search(text)
                if m:
                    return {"key": "model", "value": m.group(1), "status": "observed"}
        return None

    def _extract_material_number(self, texts: list[str]) -> Optional[dict]:
        for text in texts:
            for pattern in _MATERIAL_NUMBER_PATTERNS:
                m = pattern.search(text)
                if m:
                    return {"key": "material_number", "value": m.group(1), "status": "observed"}
        return None

    def _extract_date(self, texts: list[str]) -> Optional[dict]:
        for text in texts:
            for pattern in _DATE_PATTERNS:
                m = pattern.search(text)
                if m:
                    return {"key": "date", "value": m.group(1), "status": "observed"}
        return None

    def _extract_void_mark(self, texts: list[str]) -> dict:
        """作废标记：找到→true，没找到→false"""
        for text in texts:
            for marker in _VOID_MARKERS:
                if marker in text:
                    return {"key": "void_mark", "value": "true", "status": "observed"}
        return {"key": "void_mark", "value": "false", "status": "observed"}

    # ---- 主入口 ----

    def extract(
        self,
        image_path: str,
        evidence_id: str = "ev_001",
        material_id: str = "mat_001",
        page: int = 1,
        unit_id: str = "",
    ) -> dict:
        """
        返回 team-0.2 合约格式
        """
        try:
            texts = self._run_ocr(image_path)
        except Exception as e:
            return {
                "schema_version": "team-0.2",
                "unit_id": unit_id,
                "execution_status": "error",
                "facts": [{
                    "key": "batch_number",
                    "value": None,
                    "status": "error",
                    "evidence_refs": [evidence_id],
                }],
                "evidence": [],
                "missing_materials": [],
                "conflicts": [],
                "warnings": [],
                "error_code": None,
                "error_message": str(e),
            }

        # evidence_text 取前5行拼接，保证非空
        evidence_text = " ".join(texts[:5]).strip()
        if not evidence_text:
            evidence_text = " "

        evidence = [{
            "evidence_id": evidence_id,
            "material_id": material_id,
            "source": "label",
            "page": page,
            "bbox": None,
            "location": "",
            "evidence_text": evidence_text,
            "confidence": None,
        }]

        if not texts:
            return {
                "schema_version": "team-0.2",
                "unit_id": unit_id,
                "execution_status": "completed",
                "facts": [{
                    "key": "batch_number",
                    "value": None,
                    "status": "unreadable",
                    "evidence_refs": [evidence_id],
                }],
                "evidence": evidence,
                "missing_materials": [],
                "conflicts": [],
                "warnings": [],
                "error_code": None,
                "error_message": None,
            }

        # ---- 正常抽取 ----
        facts = []
        refs = [evidence_id]

        # batch_number
        bn = self._extract_batch_number(texts)
        if bn:
            bn["evidence_refs"] = refs
            facts.append(bn)
        else:
            facts.append({"key": "batch_number", "value": None, "status": "absent", "evidence_refs": refs})

        # model
        model = self._extract_model(texts)
        if model:
            model["evidence_refs"] = refs
            facts.append(model)
        else:
            facts.append({"key": "model", "value": None, "status": "absent", "evidence_refs": refs})

        # material_number
        mat = self._extract_material_number(texts)
        if mat:
            mat["evidence_refs"] = refs
            facts.append(mat)
        else:
            facts.append({"key": "material_number", "value": None, "status": "absent", "evidence_refs": refs})

        # date
        dt = self._extract_date(texts)
        if dt:
            dt["evidence_refs"] = refs
            facts.append(dt)
        else:
            facts.append({"key": "date", "value": None, "status": "absent", "evidence_refs": refs})

        # void_mark
        vm = self._extract_void_mark(texts)
        vm["evidence_refs"] = refs
        facts.append(vm)

        return {
            "schema_version": "team-0.2",
            "unit_id": unit_id,
            "execution_status": "completed",
            "facts": facts,
            "evidence": evidence,
            "missing_materials": [],
            "conflicts": [],
            "warnings": [],
            "error_code": None,
            "error_message": None,
        }


# ---- 兼容旧接口：顶层 extract() 函数 ----

_extractor_singleton = None

def extract(image_path: str, evidence_id: str = "ev_001") -> dict:
    """兼容旧版 import：ocr_extractor.extract(image_path)"""
    global _extractor_singleton
    if _extractor_singleton is None:
        _extractor_singleton = OCRExtractor()
    return _extractor_singleton.extract(image_path, evidence_id=evidence_id)
=======
"""Read R014 package photos through the C adapter and extract batch numbers."""

import re
from collections.abc import Callable
from functools import lru_cache
from numbers import Real

from .image_utils import get_image_size, pixel_bbox_to_normalized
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


def extract(
    context: dict,
    read_material: Callable[[str], bytes],
    *,
    ocr: Callable[[bytes], tuple] | None = None,
) -> dict:
    """Return OCR observations for the current audit unit, without deciding the rule."""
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
    return result

