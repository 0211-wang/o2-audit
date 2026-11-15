from typing import Dict, Any, List


def validate(bresult: Dict[str, Any], context: Dict[str, Any]) -> List[str]:
    """
    校验 BResult 结构是否合法。
    
    返回:
        错误列表，空列表表示全部通过。
    """
    errors: List[str] = []

    # 1. 检查 schema_version
    if bresult.get("schema_version") != "team-0.2":
        errors.append(f"schema_version 错误: {bresult.get('schema_version')}")

    # 2. error 状态时 facts/evidence 必须为空
    if bresult.get("execution_status") == "error":
        if bresult.get("facts"):
            errors.append("execution_status=error 时 facts 必须为空")
        if bresult.get("evidence"):
            errors.append("execution_status=error 时 evidence 必须为空")
        return errors  # error 状态不再做其他检查

    # 3. 所有 evidence_refs 能在 evidence[] 中找到
    evidence_ids = {ev["evidence_id"] for ev in bresult.get("evidence", [])}
    for fact in bresult.get("facts", []):
        for ref in fact.get("evidence_refs", []):
            if ref not in evidence_ids:
                errors.append(f"evidence_refs 引用不存在: {ref}")

    # 4. material_id 属于当前 context
    expected_material_id = context.get("material_id")
    if expected_material_id:
        for ev in bresult.get("evidence", []):
            if ev.get("material_id") != expected_material_id:
                errors.append(
                    f"material_id 不匹配: {ev.get('material_id')} != {expected_material_id}"
                )

    # 5. bbox 合法性检查
    for ev in bresult.get("evidence", []):
        bbox = ev.get("bbox", [])
        if len(bbox) != 4:
            errors.append(f"bbox 长度不是 4: {bbox}")
            continue
        x1, y1, x2, y2 = bbox
        if not (0 <= x1 < x2 <= 1) or not (0 <= y1 < y2 <= 1):
            errors.append(f"bbox 非法: {bbox}")

    return errors