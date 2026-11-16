from typing import Callable, Dict, Any
from .types import (
    FACT_STATUS_OBSERVED, FACT_STATUS_UNREADABLE,
    EXECUTION_COMPLETED, EXECUTION_ERROR
)


def _build_result(
    context: Dict[str, Any],
    facts: list,
    evidence: list,
    execution_status: str = EXECUTION_COMPLETED,
) -> dict:
    """保留阶段 1 夹具的字段和证据格式。"""
    material_id = context.get("material_id", "unknown")
    page_index = context.get("page_index", 0)
    return {
        "schema_version": "team-0.2",
        "execution_status": execution_status,
        "facts": facts,
        "evidence": [
            {**entry, "material_id": material_id, "page": page_index}
            for entry in evidence
        ],
    }


def extract(context: Dict[str, Any], read_material: Callable) -> dict:
    """
    Mock 提取器入口。
    根据 context['scenario'] 返回对应的夹具数据。
    """
    scenario = context.get("scenario", "r014_ok")

    if scenario == "r014_ok":
        return _build_result(
            context=context,
            facts=[{
                "fact_id": "fact_001",
                "name": "contract_date",
                "status": FACT_STATUS_OBSERVED,
                "value": "20240229-007",
                "evidence_refs": ["ev_001"],
            }],
            evidence=[{
                "evidence_id": "ev_001",
                "material_id": "",  # 会被 _build_result 填充
                "page": 0,
                "bbox": [0.1, 0.2, 0.4, 0.3],
                "text": "20240229-007",
            }],
        )

    elif scenario == "r014_bad_date":
        return _build_result(
            context=context,
            facts=[{
                "fact_id": "fact_002",
                "name": "contract_date",
                "status": FACT_STATUS_OBSERVED,
                "value": "20310229-007",
                "evidence_refs": ["ev_002"],
            }],
            evidence=[{
                "evidence_id": "ev_002",
                "material_id": "",
                "page": 0,
                "bbox": [0.1, 0.2, 0.4, 0.3],
                "text": "20310229-007",
            }],
        )

    elif scenario == "r014_unreadable":
        return _build_result(
            context=context,
            facts=[{
                "fact_id": "fact_003",
                "name": "contract_date",
                "status": FACT_STATUS_UNREADABLE,
                "value": None,
                "evidence_refs": ["ev_003"],
            }],
            evidence=[{
                "evidence_id": "ev_003",
                "material_id": "",
                "page": 0,
                "bbox": [0.1, 0.2, 0.4, 0.3],
                "text": None,
            }],
        )

    elif scenario == "r014_error":
        return {
            "schema_version": "team-0.2",
            "execution_status": EXECUTION_ERROR,
            "facts": [],
            "evidence": [],
        }

    else:
        # 默认返回 ok
        return extract({**context, "scenario": "r014_ok"}, read_material)