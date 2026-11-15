"""
OCR Extractor - 阶段 3：接真实 OCR，跑通 R014 闭环。
使用 RapidOCR 本地识别。
R014 只抽 batch_number 原始字符串，保留前导零和原始字符。
"""

import os
import re
import uuid
from typing import Callable, Dict, Any, Optional
from dotenv import load_dotenv

from .types import (
    FACT_STATUS_OBSERVED, FACT_STATUS_UNREADABLE, FACT_STATUS_ABSENT,
    EXECUTION_COMPLETED, EXECUTION_ERROR
)
from .read_material import read_material
from .image_utils import get_image_size, pixel_bbox_to_normalized, is_valid_image

load_dotenv()


def _get_ocr():
    """延迟初始化 RapidOCR。"""
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()


def _extract_batch_number(texts: list) -> Optional[dict]:
    """
    从 OCR 结果里提取 R014 batch_number。
    格式：8位日期 + "-" + 3位流水号
    """
    if not texts:
        return None

    pattern = r'\b(\d{8}-\d{3})\b'
    for item in texts:
        text = item.get("text", "").strip()
        match = re.search(pattern, text)
        if match:
            return {
                "value": match.group(1),
                "bbox": item.get("bbox"),
                "raw_text": text,
            }

    loose_pattern = r'\b(\d{6,8}\-\d{2,4})\b'
    for item in texts:
        text = item.get("text", "").strip()
        match = re.search(loose_pattern, text)
        if match:
            return {
                "value": match.group(1),
                "bbox": item.get("bbox"),
                "raw_text": text,
            }

    return None


def extract(context: Dict[str, Any], read_material_fn: Callable = None) -> dict:
    """阶段 3 主流程。"""
    if read_material_fn is None:
        read_material_fn = read_material

    material_id = context.get("material_id", "")
    page_index = context.get("page_index", 0)

    # 1. 读取材料
    read_result = read_material_fn(material_id)
    if not read_result["success"]:
        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_ERROR,
            "error_code": read_result.get("error_code"),
            "error_msg": read_result.get("error_msg"),
            "facts": [],
            "evidence": [],
        }

    image_bytes = read_result["bytes"]

    # 2. 校验图片
    if not is_valid_image(image_bytes):
        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_ERROR,
            "error_code": "corrupt",
            "error_msg": "image file is corrupted",
            "facts": [],
            "evidence": [],
        }

    img_size = get_image_size(image_bytes)
    if not img_size:
        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_ERROR,
            "error_code": "cannot_read_dimensions",
            "error_msg": "cannot read image dimensions",
            "facts": [],
            "evidence": [],
        }

    img_width, img_height = img_size

    # 3. 调 OCR
    try:
        ocr = _get_ocr()
        result, _ = ocr(image_bytes)
    except Exception as e:
        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_ERROR,
            "error_code": "ocr_failed",
            "error_msg": f"OCR error: {str(e)}",
            "facts": [],
            "evidence": [],
        }

    # 整理格式
    texts = []
    if result:
        for item in result:
            bbox_pixels = item[0]
            text = item[1]
            xs = [p[0] for p in bbox_pixels]
            ys = [p[1] for p in bbox_pixels]
            bbox = [min(xs), min(ys), max(xs), max(ys)]
            texts.append({"text": text, "bbox": bbox})

    # 4. 提取 batch_number
    matched = _extract_batch_number(texts)

    fact_id = f"fact_{uuid.uuid4().hex[:8]}"
    evidence_id = f"ev_{uuid.uuid4().hex[:8]}"

    # 5. 构造 BResult
    if matched:
        bbox = matched.get("bbox")
        norm_bbox = pixel_bbox_to_normalized(bbox, img_width, img_height) if bbox else None

        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_COMPLETED,
            "facts": [{
                "fact_id": fact_id,
                "name": "batch_number",
                "status": FACT_STATUS_OBSERVED,
                "value": matched["value"],
                "evidence_refs": [evidence_id],
            }],
            "evidence": [{
                "evidence_id": evidence_id,
                "material_id": material_id,
                "page": page_index,
                "bbox": norm_bbox,
                "text": matched.get("raw_text"),
            }],
        }
    else:
        if len(texts) == 0:
            return {
                "schema_version": "team-0.2",
                "execution_status": EXECUTION_COMPLETED,
                "facts": [{
                    "fact_id": fact_id,
                    "name": "batch_number",
                    "status": FACT_STATUS_UNREADABLE,
                    "value": None,
                    "evidence_refs": [],
                }],
                "evidence": [],
            }
        else:
            return {
                "schema_version": "team-0.2",
                "execution_status": EXECUTION_COMPLETED,
                "facts": [{
                    "fact_id": fact_id,
                    "name": "batch_number",
                    "status": FACT_STATUS_ABSENT,
                    "value": None,
                    "evidence_refs": [],
                }],
                "evidence": [],
            }