
# -*- coding: utf-8 -*-
"""阶段4+5：扩展 facts 抽取 + evidence 输出（按 team-0.2 合约）"""

from __future__ import annotations

import os
import re
import tempfile
from typing import Optional

from rapidocr_onnxruntime import RapidOCR
from PIL import Image as PILImage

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

_DATE_KW_PATTERNS = [
    ("valid_from",      [re.compile(r"有效起始日")]),
    ("valid_to",        [re.compile(r"有效截止日")]),
    ("deadline_date",   [re.compile(r"截止日")]),
    ("enable_date",     [re.compile(r"启用日")]),
    ("production_date", [re.compile(r"生产日期"), re.compile(r"生产日")]),
]

_DATE_VALUE_PATTERN = re.compile(r"(\d{4})\s*[-/年.\s]\s*(\d{1,2})\s*[-/月.\s]\s*(\d{1,2})\s*日?")
_DATE_VALUE_COMPACT = re.compile(r"(?<!\d)(\d{8})(?!\d)")

_VOID_MARKERS = ["作废", "VOID", "void", "作废标记", "CANCELLED"]

# ============ P1: 关系判定关键词 ============

_CARRIER_OUTER_KW = ["包装", "外箱", "外包装", "盒", "袋", "箱"]
_CARRIER_TAG_KW = ["标签", "吊牌", "附签", "贴纸", "标贴"]
_LINK_KW = ["绳", "线", "钉", "扣", "胶", "绑", "系", "固定", "连接"]

# ============ 工具函数 ============

def _get_image_size(image_path: str) -> Optional[tuple[int, int]]:
    try:
        with PILImage.open(image_path) as img:
            return img.size
    except Exception:
        return None

def _normalize_bbox(bbox: Optional[list], width: int, height: int) -> Optional[list[float]]:
    if not bbox or len(bbox) != 4:
        return None
    if width <= 0 or height <= 0:
        return None
    x1, y1, x2, y2 = bbox
    nx1 = max(0.0, min(1.0, x1 / width))
    ny1 = max(0.0, min(1.0, y1 / height))
    nx2 = max(0.0, min(1.0, x2 / width))
    ny2 = max(0.0, min(1.0, y2 / height))
    if nx1 >= nx2 or ny1 >= ny2:
        return None
    return [nx1, ny1, nx2, ny2]

def _bbox_iou(bbox1: list[float], bbox2: list[float]) -> float:
    x1 = max(bbox1[0], bbox2[0])
    y1 = max(bbox1[1], bbox2[1])
    x2 = min(bbox1[2], bbox2[2])
    y2 = min(bbox1[3], bbox2[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    area1 = (bbox1[2] - bbox1[0]) * (bbox1[3] - bbox1[1])
    area2 = (bbox2[2] - bbox2[0]) * (bbox2[3] - bbox2[1])
    union = area1 + area2 - inter
    return inter / union if union > 0 else 0.0

def _bbox_distance(bbox1: list[float], bbox2: list[float]) -> float:
    cx1 = (bbox1[0] + bbox1[2]) / 2
    cy1 = (bbox1[1] + bbox1[3]) / 2
    cx2 = (bbox2[0] + bbox2[2]) / 2
    cy2 = (bbox2[1] + bbox2[3]) / 2
    return ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5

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

    def _run_ocr(self, image_path: str) -> tuple[list[str], list[dict]]:
        ocr = self._get_ocr()
        result, _ = ocr(image_path)
        if not result:
            return [], []

        texts = []
        items = []
        for line in result:
            if len(line) < 3:
                continue
            polygon, text, score = line[0], line[1], line[2]
            if not isinstance(text, str) or not text.strip():
                continue

            texts.append(text.strip())

            bbox = None
            if isinstance(polygon, (list, tuple)) and len(polygon) == 4:
                try:
                    xs = [p[0] for p in polygon]
                    ys = [p[1] for p in polygon]
                    bbox = [min(xs), min(ys), max(xs), max(ys)]
                except (IndexError, TypeError):
                    pass

            confidence = None
            if isinstance(score, (int, float)) and 0 <= score <= 1:
                confidence = float(score)

            items.append({
                "text": text.strip(),
                "bbox": bbox,
                "confidence": confidence,
            })

        return texts, items

    # ---- 字段抽取 ----

    def _extract_batch_number(self, texts: list[str]) -> Optional[dict]:
        for text in texts:
            if _BATCH_NUMBER_STRICT.fullmatch(text.strip()):
                return {"key": "batch_number", "value": text.strip(), "status": "observed"}
        for text in texts:
            m = _BATCH_NUMBER_LOOSE.search(text.strip())
            if m:
                return {"key": "batch_number", "value": m.group(), "status": "observed"}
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

    def _extract_void_mark(self, texts: list[str]) -> dict:
        for text in texts:
            for marker in _VOID_MARKERS:
                if marker in text:
                    return {"key": "void_mark", "value": "true", "status": "observed"}
        return {"key": "void_mark", "value": "false", "status": "observed"}

    # ---- 日期类：通用 + 5个独立方法（修复：补上这5个） ----

    def _extract_date_by_key(self, texts: list[str], key: str) -> Optional[dict]:
        kw_patterns = None
        for k, patterns in _DATE_KW_PATTERNS:
            if k == key:
                kw_patterns = patterns
                break
        if not kw_patterns:
            return None

        for text in texts:
            for kw_pattern in kw_patterns:
                m = kw_pattern.search(text)
                if m:
                    after = text[m.end():].strip("：: \t")
                    dm = _DATE_VALUE_PATTERN.search(after)
                    if dm:
                        val = f"{dm.group(1)}-{dm.group(2).zfill(2)}-{dm.group(3).zfill(2)}"
                        return {"key": key, "value": val, "status": "observed"}
                    dm2 = _DATE_VALUE_COMPACT.search(after)
                    if dm2:
                        raw = dm2.group(1)
                        val = f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
                        return {"key": key, "value": val, "status": "observed"}
                    return {"key": key, "value": None, "status": "unreadable"}
        return None

    def _extract_valid_from(self, texts: list[str]) -> Optional[dict]:
        return self._extract_date_by_key(texts, "valid_from")

    def _extract_valid_to(self, texts: list[str]) -> Optional[dict]:
        return self._extract_date_by_key(texts, "valid_to")

    def _extract_deadline_date(self, texts: list[str]) -> Optional[dict]:
        return self._extract_date_by_key(texts, "deadline_date")

    def _extract_enable_date(self, texts: list[str]) -> Optional[dict]:
        return self._extract_date_by_key(texts, "enable_date")

    def _extract_production_date(self, texts: list[str]) -> Optional[dict]:
        return self._extract_date_by_key(texts, "production_date")

    # ---- P1: 关系事实抽取 ----

    def _extract_same_label(self, texts, ocr_items, img_size, make_evidence_fn) -> dict:
        model_val = None
        mat_val = None
        model_idx = None
        mat_idx = None

        for i, t in enumerate(texts):
            if model_val is None:
                for p in _MODEL_PATTERNS:
                    m = p.search(t)
                    if m:
                        model_val = m.group(1)
                        model_idx = i
                        break
            if mat_val is None:
                for p in _MATERIAL_NUMBER_PATTERNS:
                    m = p.search(t)
                    if m:
                        mat_val = m.group(1)
                        mat_idx = i
                        break

        ev_refs = []
        if model_idx is not None:
            ev_refs.append(make_evidence_fn(texts[model_idx], model_idx))
        if mat_idx is not None and mat_idx != model_idx:
            ev_refs.append(make_evidence_fn(texts[mat_idx], mat_idx))

        if model_idx is None or mat_idx is None:
            return {"key": "same_label", "value": None, "status": "unreadable", "evidence_refs": ev_refs}

        if img_size and img_size[0] > 0 and img_size[1] > 0:
            model_bbox = _normalize_bbox(ocr_items[model_idx].get("bbox"), *img_size)
            mat_bbox = _normalize_bbox(ocr_items[mat_idx].get("bbox"), *img_size)
            if model_bbox and mat_bbox:
                iou = _bbox_iou(model_bbox, mat_bbox)
                dist = _bbox_distance(model_bbox, mat_bbox)
                if iou > 0 or dist < 0.15:
                    return {"key": "same_label", "value": "true", "status": "observed", "evidence_refs": ev_refs}

        if abs(model_idx - mat_idx) <= 2:
            return {"key": "same_label", "value": "true", "status": "observed", "evidence_refs": ev_refs}

        return {"key": "same_label", "value": "false", "status": "observed", "evidence_refs": ev_refs}

    def _extract_carrier(self, texts, ocr_items, img_size, make_evidence_fn) -> dict:
        full_text = "\n".join(texts)
        ev_refs = []
        found_idx = None
        has_outer = any(kw in full_text for kw in _CARRIER_OUTER_KW)
        has_tag = any(kw in full_text for kw in _CARRIER_TAG_KW)

        for i, t in enumerate(texts):
            if any(kw in t for kw in _CARRIER_OUTER_KW + _CARRIER_TAG_KW):
                found_idx = i
                break

        if found_idx is not None:
            ev_refs.append(make_evidence_fn(texts[found_idx], found_idx))

        if has_tag and not has_outer:
            return {"key": "carrier", "value": "attached_tag", "status": "observed", "evidence_refs": ev_refs}
        elif has_outer:
            return {"key": "carrier", "value": "outer_package", "status": "observed", "evidence_refs": ev_refs}
        else:
            return {"key": "carrier", "value": None, "status": "unknown", "evidence_refs": ev_refs}

    def _extract_tag_link_visible(self, texts, ocr_items, img_size, carrier_result, make_evidence_fn) -> dict:
        ev_refs = []
        found_idx = None
        has_link_kw = False
        for i, t in enumerate(texts):
            if any(kw in t for kw in _LINK_KW):
                has_link_kw = True
                found_idx = i
                break

        if found_idx is not None:
            ev_refs.append(make_evidence_fn(texts[found_idx], found_idx))

        if carrier_result.get("value") != "attached_tag":
            return {"key": "tag_link_visible", "value": "false", "status": "observed", "evidence_refs": ev_refs}

        if has_link_kw:
            return {"key": "tag_link_visible", "value": "true", "status": "observed", "evidence_refs": ev_refs}
        else:
            return {"key": "tag_link_visible", "value": "false", "status": "observed", "evidence_refs": ev_refs}

    # ---- 主入口 ----

    def extract(self, image_path, evidence_id="ev_001", material_id="mat_001", page=1, unit_id="") -> dict:
        try:
            texts, ocr_items = self._run_ocr(image_path)
        except Exception as e:
            return {
                "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "error",
                "facts": [{"key": "batch_number", "value": None, "status": "error", "evidence_refs": [evidence_id]}],
                "evidence": [], "missing_materials": [], "conflicts": [], "warnings": [],
                "error_code": None, "error_message": str(e),
            }

        img_size = _get_image_size(image_path)
        width, height = img_size if img_size else (0, 0)

        if not texts:
            return {
                "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
                "facts": [{"key": "batch_number", "value": None, "status": "unreadable", "evidence_refs": [evidence_id]}],
                "evidence": [], "missing_materials": [], "conflicts": [], "warnings": [],
                "error_code": None, "error_message": None,
            }

        evidence_list = []
        ev_counter = [0]

        def make_evidence(text, item_index):
            ev_counter[0] += 1
            ev_id = f"{evidence_id}_{ev_counter[0]}"
            item = ocr_items[item_index]
            norm_bbox = _normalize_bbox(item["bbox"], width, height) if width > 0 and height > 0 else None
            evidence_list.append({
                "evidence_id": ev_id, "material_id": material_id, "source": "label",
                "page": page, "bbox": norm_bbox, "location": "",
                "evidence_text": text, "confidence": item["confidence"],
            })
            return ev_id

        def _find_index(kw_patterns):
            for kp in kw_patterns:
                for i, t in enumerate(texts):
                    if kp.search(t):
                        return i
            return 0

        facts = []

        # batch_number
        bn = self._extract_batch_number(texts)
        if bn:
            idx = next((i for i, t in enumerate(texts) if bn["value"] in t), 0)
            bn["evidence_refs"] = [make_evidence(texts[idx], idx)]
            facts.append(bn)
        else:
            facts.append({"key": "batch_number", "value": None, "status": "absent", "evidence_refs": []})

        # model
        model = self._extract_model(texts)
        if model:
            idx = next((i for i, t in enumerate(texts) if model["value"] in t), 0)
            model["evidence_refs"] = [make_evidence(texts[idx], idx)]
            facts.append(model)
        else:
            facts.append({"key": "model", "value": None, "status": "absent", "evidence_refs": []})

        # material_number
        mat = self._extract_material_number(texts)
        if mat:
            idx = next((i for i, t in enumerate(texts) if mat["value"] in t), 0)
            mat["evidence_refs"] = [make_evidence(texts[idx], idx)]
            facts.append(mat)
        else:
            facts.append({"key": "material_number", "value": None, "status": "absent", "evidence_refs": []})

        # void_mark
        vm = self._extract_void_mark(texts)
        vm_idx = 0
        for i, t in enumerate(texts):
            for marker in _VOID_MARKERS:
                if marker in t:
                    vm_idx = i
                    break
        vm["evidence_refs"] = [make_evidence(texts[vm_idx], vm_idx)]
        facts.append(vm)

        # 日期类 5 个 key
        date_keys = ["valid_from", "valid_to", "deadline_date", "enable_date", "production_date"]
        for key_name in date_keys:
            extractor_fn = getattr(self, f"_extract_{key_name}")
            result = extractor_fn(texts)
            if result:
                kw_patterns = next((p for k, p in _DATE_KW_PATTERNS if k == key_name), [])
                idx = _find_index(kw_patterns)
                result["evidence_refs"] = [make_evidence(texts[idx], idx)]
                facts.append(result)
            else:
                facts.append({"key": key_name, "value": None, "status": "absent", "evidence_refs": []})

        # P1: 关系事实
        facts.append(self._extract_same_label(texts, ocr_items, img_size, make_evidence))
        carrier_result = self._extract_carrier(texts, ocr_items, img_size, make_evidence)
        facts.append(carrier_result)
        facts.append(self._extract_tag_link_visible(texts, ocr_items, img_size, carrier_result, make_evidence))

        return {
            "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
            "facts": facts, "evidence": evidence_list, "missing_materials": [],
            "conflicts": [], "warnings": [], "error_code": None, "error_message": None,
        }

    # ---- 单元级抽取 ----

    def extract_unit(self, images: list[dict], unit_id: str = "") -> dict:
        all_facts = []
        all_evidence = []

        for img in images:
            result = self.extract(
                image_path=img["image_path"],
                evidence_id=f"ev_{len(all_evidence) + 1}",
                material_id=img.get("material_id", "mat_unknown"),
                page=img.get("page", 1),
                unit_id=unit_id,
            )
            all_facts.extend(result.get("facts", []))
            all_evidence.extend(result.get("evidence", []))

        conflicts = []
        value_groups: dict[str, dict] = {}
        for fact in all_facts:
            if fact.get("status") != "observed" or fact.get("value") is None:
                continue
            key = fact["key"]
            value = fact["value"]
            value_groups.setdefault(key, {})
            value_groups[key].setdefault(value, [])
            value_groups[key][value].extend(fact.get("evidence_refs", []))

        for key, groups in value_groups.items():
            if len(groups) > 1:
                values = list(groups.keys())
                left_val, right_val = values[0], values[1]
                conflicts.append({
                    "field": key, "left": left_val, "right": right_val,
                    "reason": f"同一单元内识别出的{key}不一致：'{left_val}' vs '{right_val}'",
                    "evidence_refs": groups[left_val] + groups[right_val],
                })

        return {
            "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
            "facts": all_facts, "evidence": all_evidence, "missing_materials": [],
            "conflicts": conflicts, "warnings": [], "error_code": None, "error_message": None,
        }

    # ---- C pipeline 适配入口 ----

    def extract_from_context(self, context: dict, read_material, unit_id: str = "") -> dict:
        if not unit_id:
            unit_id = context.get("audit_unit_id", "")

        materials = context.get("materials", [])
        image_materials = [m for m in materials if m.get("role") in ("label", "package_photos", "image")]

        if not image_materials:
            return {
                "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
                "facts": [{"key": "batch_number", "value": None, "status": "not_submitted", "evidence_refs": []}],
                "evidence": [], "missing_materials": ["label"], "conflicts": [], "warnings": [],
                "error_code": None, "error_message": None,
            }

        all_facts, all_evidence, all_conflicts = [], [], []

        for mat in image_materials:
            material_id = mat.get("material_id", "unknown")
            page = mat.get("page_index", 1)
            try:
                image_bytes = read_material(material_id)
            except Exception as e:
                return {
                    "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "error",
                    "facts": [], "evidence": [], "missing_materials": [], "conflicts": [],
                    "warnings": [], "error_code": "material_read_failed",
                    "error_message": f"无法读取材料 {material_id}: {str(e)}",
                }

            if not isinstance(image_bytes, bytes):
                return {
                    "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "error",
                    "facts": [], "evidence": [], "missing_materials": [], "conflicts": [],
                    "warnings": [], "error_code": "material_read_failed",
                    "error_message": f"材料读取器未返回字节: {material_id}",
                }

            suffix = ".png" if image_bytes[:4] == b'\x89PNG' else ".jpg"
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(image_bytes)
                tmp_path = tmp.name

            try:
                result = self.extract(
                    image_path=tmp_path, evidence_id=f"ev_{material_id}_{page}",
                    material_id=material_id, page=page, unit_id=unit_id,
                )
                all_facts.extend(result.get("facts", []))
                all_evidence.extend(result.get("evidence", []))
                all_conflicts.extend(result.get("conflicts", []))
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        return {
            "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
            "facts": all_facts, "evidence": all_evidence, "missing_materials": [],
            "conflicts": all_conflicts, "warnings": [], "error_code": None, "error_message": None,
        }


# ---- 兼容旧接口 ----

_extractor_singleton = None

def extract(image_path: str, evidence_id: str = "ev_001") -> dict:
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
