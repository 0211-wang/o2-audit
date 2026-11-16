# -*- coding: utf-8 -*-
"""阶段4+5+6+7：facts 抽取 + 关系抽取 + 证据链整合 + pipeline adapter（按 team-0.2 合约）"""

from __future__ import annotations

import os
import re
import tempfile
import uuid
from typing import Callable, Dict, Any, List, Optional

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

    # ---- 日期类 ----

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
            return {"value": None, "status": "unreadable", "evidence_refs": ev_refs}

        if img_size and img_size[0] > 0 and img_size[1] > 0:
            model_bbox = _normalize_bbox(ocr_items[model_idx].get("bbox"), *img_size)
            mat_bbox = _normalize_bbox(ocr_items[mat_idx].get("bbox"), *img_size)
            if model_bbox and mat_bbox:
                iou = _bbox_iou(model_bbox, mat_bbox)
                dist = _bbox_distance(model_bbox, mat_bbox)
                if iou > 0 or dist < 0.15:
                    return {"value": "true", "status": "observed", "evidence_refs": ev_refs}

        if abs(model_idx - mat_idx) <= 2:
            return {"value": "true", "status": "observed", "evidence_refs": ev_refs}

        return {"value": "false", "status": "observed", "evidence_refs": ev_refs}

    def _extract_carrier(self, texts, ocr_items, img_size, make_evidence_fn) -> dict:
        full_text = "\n".join(texts)
        ev_refs = []
        has_outer = any(kw in full_text for kw in _CARRIER_OUTER_KW)
        has_tag = any(kw in full_text for kw in _CARRIER_TAG_KW)

        for i, t in enumerate(texts):
            if any(kw in t for kw in _CARRIER_OUTER_KW + _CARRIER_TAG_KW):
                ev_refs.append(make_evidence_fn(t, i))
                break

        if has_tag and not has_outer:
            return {"value": "attached_tag", "status": "observed", "evidence_refs": ev_refs}
        elif has_outer:
            return {"value": "outer_package", "status": "observed", "evidence_refs": ev_refs}
        else:
            return {"value": None, "status": "unknown", "evidence_refs": ev_refs}

    def _extract_tag_link_visible(self, texts, ocr_items, img_size, carrier_value, make_evidence_fn) -> dict:
        ev_refs = []
        has_link_kw = False
        for i, t in enumerate(texts):
            if any(kw in t for kw in _LINK_KW):
                has_link_kw = True
                ev_refs.append(make_evidence_fn(t, i))
                break

        if carrier_value != "attached_tag":
            return {"value": "false", "status": "observed", "evidence_refs": ev_refs}

        if has_link_kw:
            return {"value": "true", "status": "observed", "evidence_refs": ev_refs}
        else:
            return {"value": "false", "status": "observed", "evidence_refs": ev_refs}

    # ---- 主入口 ----

    def extract(self, image_path, evidence_id="ev_001", material_id="mat_001", page=1, unit_id="") -> dict:
        try:
            texts, ocr_items = self._run_ocr(image_path)
        except Exception as e:
            return {
                "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "error",
                "facts": [{"key": "batch_number", "value": None, "status": "error", "evidence_refs": [evidence_id]}],
                "evidence": [], "relations": {},
                "missing_materials": [], "conflicts": [], "warnings": [],
                "error_code": None, "error_message": str(e),
            }

        img_size = _get_image_size(image_path)
        width, height = img_size if img_size else (0, 0)

        if not texts:
            return {
                "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
                "facts": [{"key": "batch_number", "value": None, "status": "unreadable", "evidence_refs": [evidence_id]}],
                "evidence": [], "relations": {},
                "missing_materials": [], "conflicts": [], "warnings": [],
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

        # ---- P1: 关系事实 → 独立 relations 字段 ----
        same_label_result = self._extract_same_label(texts, ocr_items, img_size, make_evidence)
        carrier_result = self._extract_carrier(texts, ocr_items, img_size, make_evidence)
        tag_link_result = self._extract_tag_link_visible(
            texts, ocr_items, img_size, carrier_result["value"], make_evidence
        )

        relations = {
            "same_label": {
                "value": same_label_result["value"],
                "status": same_label_result["status"],
                "evidence_refs": same_label_result["evidence_refs"],
            },
            "carrier": {
                "value": carrier_result["value"],
                "status": carrier_result["status"],
                "evidence_refs": carrier_result["evidence_refs"],
            },
            "tag_link_visible": {
                "value": tag_link_result["value"],
                "status": tag_link_result["status"],
                "evidence_refs": tag_link_result["evidence_refs"],
            },
        }

        return {
            "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
            "facts": facts, "evidence": evidence_list, "relations": relations,
            "missing_materials": [], "conflicts": [], "warnings": [],
            "error_code": None, "error_message": None,
        }

    # ---- 单元级抽取 ----

    def extract_unit(self, images: list[dict], unit_id: str = "") -> dict:
        all_facts = []
        all_evidence = []
        all_relations = []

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
            all_relations.append(result.get("relations", {}))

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

        merged_relations = {}
        for rel in all_relations:
            for k, v in rel.items():
                if k not in merged_relations and v.get("value") is not None:
                    merged_relations[k] = v

        return {
            "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
            "facts": all_facts, "evidence": all_evidence, "relations": merged_relations,
            "missing_materials": [], "conflicts": conflicts, "warnings": [],
            "error_code": None, "error_message": None,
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
                "evidence": [], "relations": {},
                "missing_materials": ["label"], "conflicts": [], "warnings": [],
                "error_code": None, "error_message": None,
            }

        all_facts, all_evidence, all_conflicts = [], [], []
        all_relations = []

        for mat in image_materials:
            material_id = mat.get("material_id", "unknown")
            page = mat.get("page_index", 1)
            try:
                image_bytes = read_material(material_id)
            except Exception as e:
                return {
                    "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "error",
                    "facts": [], "evidence": [], "relations": {},
                    "missing_materials": [], "conflicts": [],
                    "warnings": [], "error_code": "material_read_failed",
                    "error_message": f"无法读取材料 {material_id}: {str(e)}",
                }

            if not isinstance(image_bytes, bytes):
                return {
                    "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "error",
                    "facts": [], "evidence": [], "relations": {},
                    "missing_materials": [], "conflicts": [],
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
                all_relations.append(result.get("relations", {}))
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        # 合并 facts（按 A 的口径）
        merged_facts = _merge_facts(all_facts)

        # 综合计算 relations（基于全部图）
        merged_relations = _compute_relations(all_relations)

        # 检测 conflicts
        conflicts = _detect_conflicts(merged_facts, all_facts)

        return {
            "schema_version": "team-0.2", "unit_id": unit_id, "execution_status": "completed",
            "facts": merged_facts, "evidence": all_evidence, "relations": merged_relations,
            "missing_materials": [], "conflicts": conflicts, "warnings": [],
            "error_code": None, "error_message": None,
        }


# ==================== 模块级 adapter（供 AuditPipeline 调用）====================

def _get_required_roles(scenario: str) -> list[str]:
    """按场景返回必需的材料 role 列表"""
    defaults = ["label"]
    return defaults


def _merge_facts(all_facts: List[dict]) -> List[dict]:
    """
    合并 facts：按 key 分组

    - 同 key 多个 observed 且值相同 → 合并 evidence_refs，保留一条
    - 同 key 多个 observed 且值不同 → 全部保留（A 侧冲突检测吃这个）
    - unreadable / absent / not_submitted / unknown → 按事实集合保留
    - 绝对禁止后到覆盖先到
    """
    groups: Dict[str, List[dict]] = {}

    for fact in all_facts:
        key = fact.get("key", "")
        if key not in groups:
            groups[key] = []
        groups[key].append(fact)

    merged = []

    for key, fact_list in groups.items():
        observed = [f for f in fact_list if f.get("status") == "observed"]
        non_observed = [f for f in fact_list if f.get("status") != "observed"]

        if observed:
            value_groups: Dict[str, List[dict]] = {}
            for f in observed:
                v = str(f.get("value", ""))
                if v not in value_groups:
                    value_groups[v] = []
                value_groups[v].append(f)

            if len(value_groups) == 1:
                # 所有 observed 值相同 → 合并 evidence_refs
                combined_refs = []
                for f in observed:
                    for ref in f.get("evidence_refs", []):
                        if ref not in combined_refs:
                            combined_refs.append(ref)

                merged.append({
                    "key": key,
                    "value": observed[0].get("value"),
                    "status": "observed",
                    "evidence_refs": combined_refs,
                })
            else:
                # 值不同 → 全部保留，标记 conflict_candidate
                for f in observed:
                    merged.append({
                        "key": key,
                        "value": f.get("value"),
                        "status": "observed",
                        "evidence_refs": f.get("evidence_refs", []),
                        "_conflict_candidate": True,
                    })

        # 非 observed 的全部保留
        for f in non_observed:
            merged.append({
                "key": key,
                "value": f.get("value"),
                "status": f.get("status", "unknown"),
                "evidence_refs": f.get("evidence_refs", []),
            })

    return merged


def _compute_relations(all_relations: List[dict]) -> dict:
    """
    综合计算 relations，基于全部图的输出。

    - same_label: 任何一张图返回 true → 整体 true
    - carrier: 取首个非空值
    - tag_link_visible: 任何一张图返回 false → 整体 false，否则 true
    """
    result = {
        "same_label": {"value": None, "status": "absent", "evidence_refs": []},
        "carrier": {"value": None, "status": "absent", "evidence_refs": []},
        "tag_link_visible": {"value": None, "status": "absent", "evidence_refs": []},
    }

    same_label_values = []
    carrier_values = []
    tag_link_values = []

    for item in all_relations:
        rels = item.get("relations", {}) if isinstance(item, dict) and "relations" in item else item

        # same_label
        sl = rels.get("same_label", {})
        if sl.get("value") is not None:
            same_label_values.append({
                "value": sl["value"],
                "evidence_refs": sl.get("evidence_refs", []),
            })

        # carrier
        c = rels.get("carrier", {})
        if c.get("value") is not None:
            carrier_values.append({
                "value": c["value"],
                "evidence_refs": c.get("evidence_refs", []),
            })

        # tag_link_visible
        tlv = rels.get("tag_link_visible", {})
        if tlv.get("value") is not None:
            tag_link_values.append({
                "value": tlv["value"],
                "evidence_refs": tlv.get("evidence_refs", []),
            })

    # same_label: 任一 true → true
    if same_label_values:
        has_true = any(v["value"] is True or v["value"] == "true" for v in same_label_values)
        result["same_label"] = {
            "value": has_true,
            "status": "observed",
            "evidence_refs": [ref for v in same_label_values for ref in v["evidence_refs"]],
        }

    # carrier: 取首个非空
    if carrier_values:
        result["carrier"] = {
            "value": carrier_values[0]["value"],
            "status": "observed",
            "evidence_refs": carrier_values[0]["evidence_refs"],
        }

    # tag_link_visible: 任一 false → false
    if tag_link_values:
        has_false = any(v["value"] is False or v["value"] == "false" for v in tag_link_values)
        result["tag_link_visible"] = {
            "value": not has_false,
            "status": "observed",
            "evidence_refs": [ref for v in tag_link_values for ref in v["evidence_refs"]],
        }

    return result


def _detect_conflicts(merged_facts: List[dict], all_facts: List[dict]) -> List[dict]:
    """
    检测同 key 不同值的冲突，记录到 conflicts。

    只客观记录，不判违规。
    """
    conflicts = []

    for fact in merged_facts:
        if fact.get("_conflict_candidate"):
            key = fact["key"]
            all_values = []
            for f in all_facts:
                if f.get("key") == key and f.get("status") == "observed":
                    all_values.append({
                        "value": f.get("value"),
                        "material_id": f.get("_source_material_id", "unknown"),
                        "page": f.get("_source_page", 0),
                    })

            seen_values = set()
            for v in all_values:
                vstr = str(v["value"])
                if vstr not in seen_values:
                    seen_values.add(vstr)
                    conflicts.append({
                        "type": "fact_value_conflict",
                        "key": key,
                        "value": v["value"],
                        "source_material_id": v["material_id"],
                        "source_page": v["page"],
                    })

    return conflicts


def extract(context: dict, read_material: Callable) -> dict:
    """
    **模块级 adapter 入口**，供 AuditPipeline 作为 extractor 调用。

    签名固定: extract(context, read_material) -> BResult dict
    配置示例: "extractor": "evidence.ocr_extractor:extract"

    内部调用 OCRExtractor.extract_from_context() 完成实际工作。
    """
    extractor = OCRExtractor()
    return extractor.extract_from_context(context, read_material)


# ---- 兼容旧接口 ----

_extractor_singleton = None

def extract_legacy(image_path: str, evidence_id: str = "ev_001") -> dict:
    """兼容旧调用方式"""
    global _extractor_singleton
    if _extractor_singleton is None:
        _extractor_singleton = OCRExtractor()
    return _extractor_singleton.extract(image_path, evidence_id=evidence_id)