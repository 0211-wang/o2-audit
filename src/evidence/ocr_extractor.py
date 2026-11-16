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