"""
OCR Extractor - 阶段 2：接真实材料读取。
目前只做：读取 → 判断状态 → 返回 BResult。
OCR 识别留 TODO，阶段 3 再接。
"""

import uuid
from typing import Callable, Dict, Any
from .types import (
    FACT_STATUS_OBSERVED, FACT_STATUS_UNREADABLE, FACT_STATUS_ABSENT,
    EXECUTION_COMPLETED, EXECUTION_ERROR
)
from .read_material import read_material
from .image_utils import get_image_size, is_valid_image


def extract(context: Dict[str, Any], read_material_fn: Callable) -> dict:
    """
    真实材料读取 + 状态判断。
    """
    material_id = context.get("material_id", "")
    page_index = context.get("page_index", 0)

    # 1. 调用 read_material 读取
    read_result = read_material_fn(material_id)

    # 2. 读取失败 → error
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

    # 3. 文件损坏检查
    if not is_valid_image(image_bytes):
        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_ERROR,
            "error_code": "corrupt",
            "error_msg": "image file is corrupted",
            "facts": [],
            "evidence": [],
        }

    # 4. 获取图片尺寸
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

    # 5. 阶段 2 占位：返回 unreadable
    #    阶段 3 接 OCR 后改为 observed / absent
    fact_id = f"fact_{uuid.uuid4().hex[:8]}"
    evidence_id = f"ev_{uuid.uuid4().hex[:8]}"

    return {
        "schema_version": "team-0.2",
        "execution_status": EXECUTION_COMPLETED,
        "facts": [{
            "fact_id": fact_id,
            "name": "contract_date",
            "status": FACT_STATUS_UNREADABLE,
            "value": None,
            "evidence_refs": [evidence_id],
        }],
        "evidence": [{
            "evidence_id": evidence_id,
            "material_id": material_id,
            "page": page_index,
            "bbox": [0.0, 0.0, 1.0, 1.0],
            "text": None,
        }],
    }