# -*- coding: utf-8 -*-
"""team-0.2 合约数据结构定义"""

from dataclasses import dataclass, field
from typing import List, Optional, Literal


# ============ 枚举常量 ============

FACT_STATUS_OBSERVED = "observed"
FACT_STATUS_ABSENT = "absent"
FACT_STATUS_UNREADABLE = "unreadable"
FACT_STATUS_NOT_SUBMITTED = "not_submitted"
FACT_STATUS_UNKNOWN = "unknown"

EXECUTION_COMPLETED = "completed"
EXECUTION_ERROR = "error"

# 证据来源
EVIDENCE_SOURCE = Literal["package_image", "label", "certificate", "other"]

# 关系事实取值（A 约定：字符串语义）
RELATION_VALUE = Literal["true", "false", "same", "different"]


# ============ 数据结构 ============

@dataclass
class Fact:
    key: str
    status: str  # 五种 FactStatus 之一
    value: Optional[str] = None
    evidence_refs: List[str] = field(default_factory=list)


@dataclass
class Evidence:
    evidence_id: str
    material_id: str
    source: EVIDENCE_SOURCE
    page: Optional[int]
    bbox: Optional[List[float]]  # [x1, y1, x2, y2] 归一化，不确定为 None
    location: str = ""
    evidence_text: str = ""
    confidence: Optional[float] = None


@dataclass
class BResult:
    schema_version: str = "team-0.2"
    unit_id: str = ""
    execution_status: str = EXECUTION_COMPLETED
    facts: List[Fact] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)
    missing_materials: List[str] = field(default_factory=list)
    conflicts: List[dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error_code: Optional[str] = None
    error_message: Optional[str] = None