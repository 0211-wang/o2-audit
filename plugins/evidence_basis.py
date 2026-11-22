# -*- coding: utf-8 -*-
"""Evidence-basis evaluation plugin: are completed verdicts grounded?

The published protocol requires that a ``completed`` prediction which needs
visual inspection cites at least one valid evidence entry whose
material/page belongs to the input task ("需要看图才能判断的 completed
结果至少一条有效材料引用"). This plugin grades exactly that basis for every
prediction, independent of whether the verdict itself is correct:

- ``required_visual_evidence_missing`` — completed + visual evidence
  required, but the evidence array is empty;
- per-entry codes mirroring the public validator's evidence section
  (unknown material/page, blank fact, invalid bbox, duplicates, ...);
- ``unknown_audit_unit`` — output row without a matching scheduled input.

The reference answers are intentionally not consulted: grounding is a
protocol property of the prediction itself.

Metrics: ``checked`` (outputs graded), ``grounded`` (no violations),
``grounding_rate`` (grounded / checked, null when nothing was checked).
"""

import json

nonempty = lambda value, maxlen=16384: (
    isinstance(value, str) and bool(value.strip()) and len(value) <= maxlen
)


def _number(value):
    return type(value) in (int, float) and value == value and value not in (
        float("inf"), float("-inf"),
    ) and value >= 0


def bbox_ok(bbox):
    return (
        isinstance(bbox, list) and len(bbox) == 4
        and all(_number(x) and x <= 1 for x in bbox)
        and bbox[0] < bbox[2] and bbox[1] < bbox[3]
    )


def _integer(value, minimum=1):
    return type(value) is int and value >= minimum


def visual_evidence_required(task, applicability):
    """Public, deterministic minimum from the official validator."""
    if applicability in ["not_applicable", "unknown"] or not task["materials"]:
        return False
    rule_id = task["rule_id"]
    metadata = task["metadata"]
    ctx = metadata.get("material_context", {})
    if not isinstance(ctx, dict):
        ctx = {}

    def contexts():
        return [ctx.get(x["material_id"], {}) for x in task["materials"]]

    if rule_id == "R002" and isinstance(metadata.get("required_faces"), list):
        faces = {
            x.get("face_id") for x in contexts()
            if isinstance(x, dict) and isinstance(x.get("face_id"), str)
        }
        if any(face not in faces for face in metadata["required_faces"]):
            return False
    if rule_id == "R006" and contexts() and all(
        isinstance(x, dict) and x.get("source_type") in ["design", "render", "unknown"]
        for x in contexts()
    ):
        return False
    if rule_id == "R019" and not any(
        isinstance(x, dict) and x.get("face_id") == "front" for x in contexts()
    ):
        return False
    if rule_id == "R022" and metadata.get("package_longest_edge_mm") is None:
        return False
    if rule_id in ["R024", "R030"] and contexts() and all(
        isinstance(x, dict) and x.get("is_standard_front_view") is False
        for x in contexts()
    ):
        return False
    if rule_id == "R059" and metadata.get("declared_color_name") in ["蓝色", "蓝盒", "蓝色练习盒"]:
        return False
    return True


def _evidence_issues(row, task):
    """Codes for every evidence-basis violation in one prediction row."""
    codes = []
    evidence = row.get("evidence")
    if not isinstance(evidence, list) or len(evidence) > 1000:
        return ["invalid_evidence_array"]
    if (
        row.get("execution_status") == "completed"
        and visual_evidence_required(task, row.get("applicability"))
        and not evidence
    ):
        codes.append("required_visual_evidence_missing")
    pages = {(m["material_id"], m["page_index"]) for m in task["materials"]}
    seen = set()
    for entry in evidence:
        if not isinstance(entry, dict) or not {"material_id", "page_index", "fact"} <= set(entry) \
                or set(entry) - {"material_id", "page_index", "fact", "bbox", "rule_quote"}:
            codes.append("invalid_evidence_fields")
            continue
        if not nonempty(entry["material_id"], 128) or not _integer(entry["page_index"]):
            codes.append("invalid_evidence_identifier_or_page")
        elif (entry["material_id"], entry["page_index"]) not in pages:
            codes.append("evidence_material_page_not_in_input")
        if not nonempty(entry["fact"]):
            codes.append("blank_evidence_fact")
        if "rule_quote" in entry and not nonempty(entry["rule_quote"]):
            codes.append("blank_rule_quote")
        if "bbox" in entry and not bbox_ok(entry["bbox"]):
            codes.append("invalid_bbox")
        encoded = json.dumps(entry, sort_keys=True, ensure_ascii=False)
        if encoded in seen:
            codes.append("duplicate_evidence")
        seen.add(encoded)
    return codes


def evaluate(inputs, outputs, references, context):
    tasks = {}
    for task in inputs:
        if isinstance(task, dict) and isinstance(task.get("audit_unit_id"), str):
            tasks[task["audit_unit_id"]] = task
    diagnostics = []
    checked = 0
    for row in outputs:
        if not isinstance(row, dict):
            diagnostics.append({"code": "prediction_not_object"})
            continue
        unit_id = row.get("audit_unit_id")
        task = tasks.get(unit_id) if isinstance(unit_id, str) else None
        if task is None:
            diagnostics.append({"audit_unit_id": unit_id, "codes": ["unknown_audit_unit"]})
            continue
        checked += 1
        codes = _evidence_issues(row, task)
        if codes:
            diagnostics.append({"audit_unit_id": unit_id, "codes": codes})
    grounded = checked - len(diagnostics)
    return {
        "plugin_id": "evidence_basis",
        "plugin_version": "1.0.0",
        "input_schema_version": "1.3.1",
        "metrics": {
            "checked": checked,
            "grounded": grounded,
            "grounding_rate": (grounded / checked) if checked else None,
        },
        "diagnostics": diagnostics,
        "errors": [],
    }
