from typing import Callable, Dict, Any
from .types import (
    Fact, Evidence, BResult,
    FACT_STATUS_OBSERVED, FACT_STATUS_UNREADABLE,
    EXECUTION_COMPLETED, EXECUTION_ERROR
)


def _build_result(
    context: Dict[str, Any],
    facts: list,
    evidence: list,
    execution_status: str = EXECUTION_COMPLETED,
) -> dict:
    """把 context + facts + evidence 组装成 BResult dict"""
    material_id = context.get("material_id", "unknown")
    page_index = context.get("page_index", 0)

    # 填充 material_id 和 page
    for ev in evidence:
        ev["material_id"] = material_id
        ev["page"] = page_index

    bresult = BResult(
        execution_status=execution_status,
        facts=[Fact(**f) for f in facts],
        evidence=[Evidence(**ev) for ev in evidence],
    )

    # 转成 dict 方便序列化
    return {
        "schema_version": bresult.schema_version,
        "execution_status": bresult.execution_status,
        "facts": [
            {
                "fact_id": f.fact_id,
                "name": f.name,
                "status": f.status,
                "value": f.value,
                "evidence_refs": f.evidence_refs,
            }
            for f in bresult.facts
        ],
        "evidence": [
            {
                "evidence_id": e.evidence_id,
                "material_id": e.material_id,
                "page": e.page,
                "bbox": e.bbox,
                "text": e.text,
            }
            for e in bresult.evidence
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