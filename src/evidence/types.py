from dataclasses import dataclass, field
from typing import List, Optional


# ============ 枚举常量 ============

FACT_STATUS_OBSERVED = "observed"
FACT_STATUS_ABSENT = "absent"
FACT_STATUS_UNREADABLE = "unreadable"
FACT_STATUS_NOT_SUBMITTED = "not_submitted"
FACT_STATUS_UNKNOWN = "unknown"

EXECUTION_COMPLETED = "completed"
EXECUTION_ERROR = "error"


# ============ 数据结构 ============

@dataclass
class Fact:
    fact_id: str
    name: str
    status: str  # 五种 FactStatus 之一
    value: Optional[str] = None
    evidence_refs: List[str] = field(default_factory=list)


@dataclass
class Evidence:
    evidence_id: str
    material_id: str
    page: int
    bbox: List[float]  # [x1, y1, x2, y2], 归一化 0~1
    text: Optional[str] = None


@dataclass
class BResult:
    schema_version: str = "team-0.2"
    execution_status: str = EXECUTION_COMPLETED
    facts: List[Fact] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)