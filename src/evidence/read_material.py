"""
read_material 封装层。
只调用 C 提供的接口，自己不 open() 文件、不遍历目录。
"""

import requests
from typing import Dict, Any


def read_material(material_id: str, timeout: int = 10) -> Dict[str, Any]:
    """
    调用 C 提供的 material 读取接口。

    返回:
        {
            "success": bool,
            "bytes": bytes | None,
            "content_type": str | None,
            "error_code": str | None,
            "error_msg": str | None,
        }
    """
    try:
        response = requests.get(
            f"http://localhost:8080/materials/{material_id}",
            timeout=timeout
        )

        if response.status_code == 404:
            return {
                "success": False,
                "bytes": None,
                "content_type": None,
                "error_code": "not_found",
                "error_msg": f"material {material_id} not found",
            }

        if response.status_code != 200:
            return {
                "success": False,
                "bytes": None,
                "content_type": None,
                "error_code": "http_error",
                "error_msg": f"HTTP {response.status_code}",
            }

        content = response.content

        if not content or len(content) == 0:
            return {
                "success": False,
                "bytes": None,
                "content_type": None,
                "error_code": "empty",
                "error_msg": "material is empty (0 bytes)",
            }

        # 根据文件头判断类型
        if content[:4] == b'\x89PNG':
            content_type = "image/png"
        elif content[:2] == b'\xff\xd8':
            content_type = "image/jpeg"
        elif content[:4] == b'%PDF':
            content_type = "application/pdf"
        else:
            content_type = "unknown"

        return {
            "success": True,
            "bytes": content,
            "content_type": content_type,
            "error_code": None,
            "error_msg": None,
        }

    except requests.exceptions.Timeout:
        return {
            "success": False,
            "bytes": None,
            "content_type": None,
            "error_code": "timeout",
            "error_msg": f"read timeout after {timeout}s",
        }
    except requests.exceptions.ConnectionError:
        return {
            "success": False,
            "bytes": None,
            "content_type": None,
            "error_code": "connection_error",
            "error_msg": "cannot connect to material service",
        }
    except Exception as e:
        return {
            "success": False,
            "bytes": None,
            "content_type": None,
            "error_code": "unknown_error",
            "error_msg": str(e),
        }