"""
图片基础处理：尺寸读取、bbox 归一化。
依赖 Pillow。
"""

from PIL import Image
from io import BytesIO
from typing import List, Optional, Tuple


def get_image_size(image_bytes: bytes) -> Optional[Tuple[int, int]]:
    """返回 (width, height)，失败返回 None。"""
    try:
        img = Image.open(BytesIO(image_bytes))
        return img.size
    except Exception:
        return None


def pixel_bbox_to_normalized(
    pixel_bbox: List[int],
    img_width: int,
    img_height: int
) -> List[float]:
    """像素坐标 → 归一化坐标 (0~1)。"""
    x1, y1, x2, y2 = pixel_bbox
    return [
        round(x1 / img_width, 4),
        round(y1 / img_height, 4),
        round(x2 / img_width, 4),
        round(y2 / img_height, 4),
    ]


def is_valid_image(image_bytes: bytes) -> bool:
    """判断字节是否能正常被 Pillow 打开。"""
    try:
        img = Image.open(BytesIO(image_bytes))
        img.verify()
        return True
    except Exception:
        return False