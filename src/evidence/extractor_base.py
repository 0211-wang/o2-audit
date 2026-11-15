from abc import ABC, abstractmethod
from typing import Callable, Dict, Any


class BaseExtractor(ABC):
    """所有提取器的抽象基类"""

    @abstractmethod
    def extract(self, context: Dict[str, Any], read_material: Callable) -> Dict[str, Any]:
        """
        参数:
            context: 包含 material_id, page_index, scenario 等
            read_material: 调用它读取材料内容，签名由调用方定义

        返回:
            BResult 的 dict 形式（方便序列化）
        """
        pass