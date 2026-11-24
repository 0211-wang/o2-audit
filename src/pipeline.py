"""The C-owned path from a single audit input to the official prediction."""

from copy import deepcopy
from importlib import import_module
import json
import math
from pathlib import Path
from time import monotonic
from uuid import uuid4

from .artifacts import material_reader
from .mocks import load_mocks


CONTRACT_VERSION = "team-0.2"
RESULT_ARRAYS = {
    "extract": ("facts", "evidence", "missing_materials", "conflicts", "warnings"),
    "judge": ("evidence_refs", "hit_rules", "rule_results"),
}
B001_RELATION_ENDPOINTS = {
    "label_on_carrier": ("label", ("package", "tag")),
    "tag_attached_to_package": ("tag", ("package",)),
}
GRAPHICS_RULES = ("R021", "R025", "R026", "R027", "R028", "R029", "R030", "R050")
"""Rules the judge answers from the pixels of the material photo (F05 + R021 标签边界 + R050 矩阵黑点)."""


class StageError(ValueError):
    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _import_adapter(config, field):
    module_name, function = config[field].split(":")
    try:
        adapter = getattr(import_module(module_name), function)
    except (ImportError, AttributeError) as exc:
        raise StageError("adapter_not_available", field) from exc
    if not callable(adapter):
        raise StageError("adapter_not_callable", field)
    return adapter


def _adapter_result(stage, result, unit_id):
    if (
        not isinstance(result, dict)
        or result.get("schema_version") != CONTRACT_VERSION
        or result.get("unit_id") != unit_id
        or result.get("execution_status") not in ("completed", "error")
    ):
        raise StageError(f"{stage}_contract_invalid")
    if result["execution_status"] == "error":
        code = result.get("error_code")
        message = result.get("error_message")
        if (
            not isinstance(code, str)
            or not code.strip()
            or len(code) > 256
            or not isinstance(message, str)
            or not message.strip()
        ):
            raise StageError(f"{stage}_contract_invalid", "error_code/error_message")
        raise StageError(code)
    if any(not isinstance(result.get(field), list) for field in RESULT_ARRAYS[stage]):
        raise StageError(f"{stage}_contract_invalid", "result arrays")
    return result


def _evidence_index(context, extracted):
    pages = {material["material_id"]: material["page_index"] for material in context["materials"]}
    index = {}
    for evidence in extracted["evidence"]:
        eid = evidence["evidence_id"]
        if not isinstance(eid, str) or not eid.strip() or eid in index:
            raise StageError("invalid_evidence_id")
        material_id = evidence["material_id"]
        if material_id not in pages:
            raise StageError("evidence_material_not_in_input")
        page = evidence["page"]
        if page is None:
            page = pages[material_id]
        if type(page) is not int or page != pages[material_id]:
            raise StageError("evidence_page_not_in_input")
        item = {"material_id": material_id, "page_index": page, "fact": evidence["evidence_text"]}
        if evidence.get("bbox") is not None:
            item["bbox"] = evidence["bbox"]
        index[eid] = item

    return index


def _official_evidence(context, extracted, judged, *, index=None):
    if index is None:
        index = _evidence_index(context, extracted)
    refs = judged["evidence_refs"]
    if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in index for ref in refs):
        raise StageError("invalid_evidence_reference")
    evidence = []
    seen = set()
    for ref in refs:
        item = index[ref]
        identity = json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False)
        if identity not in seen:
            evidence.append(item)
            seen.add(identity)
    evidence.extend(_judge_evidence_items(context, judged.get("evidence_items"), seen))
    return evidence


def _judge_evidence_items(context, items, seen):
    """Evidence the judge computed itself (e.g. a graphical mark's bbox).

    The official contract only requires ``material_id``/``page_index``/``fact``
    (plus optional ``bbox``), so a judge that measures the image directly can
    carry its own evidence when the extractor emitted no fact for that pixel
    region.
    """
    if items is None:
        return []
    if not isinstance(items, list):
        raise StageError("judge_contract_invalid", "evidence_items")
    pages = {material["material_id"]: material["page_index"] for material in context["materials"]}
    accepted = []
    for number, item in enumerate(items):
        path = f"evidence_items[{number}]"
        if not isinstance(item, dict) or set(item) - {"material_id", "page_index", "fact", "bbox"}:
            raise StageError("judge_contract_invalid", path)
        material_id, page_index, fact = item.get("material_id"), item.get("page_index"), item.get("fact")
        if not isinstance(material_id, str) or material_id not in pages:
            raise StageError("judge_contract_invalid", f"{path}.material_id")
        if type(page_index) is not int or page_index != pages[material_id]:
            raise StageError("judge_contract_invalid", f"{path}.page_index")
        if not isinstance(fact, str) or not fact.strip():
            raise StageError("judge_contract_invalid", f"{path}.fact")
        entry = {"material_id": material_id, "page_index": page_index, "fact": fact}
        box = item.get("bbox")
        if box is not None:
            if (
                not isinstance(box, list)
                or len(box) != 4
                or any(type(coordinate) not in (int, float) or not math.isfinite(coordinate) for coordinate in box)
                or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
            ):
                raise StageError("judge_contract_invalid", f"{path}.bbox")
            entry["bbox"] = box
        identity = json.dumps(entry, ensure_ascii=False, sort_keys=True, allow_nan=False)
        if identity in seen:
            continue
        accepted.append(entry)
        seen.add(identity)
    return accepted


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _b001_records(extracted, field):
    rows = extracted.get(field)
    if not isinstance(rows, list):
        raise StageError("extract_contract_invalid", field)
    for number, record in enumerate(rows):
        path = f"{field}[{number}]"
        if not isinstance(record, dict):
            raise StageError("extract_contract_invalid", path)
        yield path, record


def _check_b001_refs(record, path, evidence_index):
    refs = record.get("evidence_refs")
    if not isinstance(refs, list) or any(not _nonblank(ref) or ref not in evidence_index for ref in refs):
        raise StageError("extract_contract_invalid", f"{path}.evidence_refs")


def _checked_b001_evidence(context, extracted):
    for path, record in _b001_records(extracted, "evidence"):
        for field in ("evidence_id", "material_id", "source", "location", "evidence_text"):
            if not _nonblank(record.get(field)):
                raise StageError("extract_contract_invalid", f"{path}.{field}")
        for field in ("page", "bbox", "confidence"):
            if field not in record:
                raise StageError("extract_contract_invalid", f"{path}.{field}")
        confidence = record["confidence"]
        if confidence is not None and (type(confidence) not in (int, float) or not 0 <= confidence <= 1):
            raise StageError("extract_contract_invalid", f"{path}.confidence")
        box = record["bbox"]
        if box is not None and (
            not isinstance(box, list)
            or len(box) != 4
            or any(type(coordinate) not in (int, float) for coordinate in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
        ):
            raise StageError("extract_contract_invalid", f"{path}.bbox")
    return _evidence_index(context, extracted)


def _check_b001_extract(context, extracted):
    evidence_index = _checked_b001_evidence(context, extracted)
    object_kinds = {}
    for path, obj in _b001_records(extracted, "objects"):
        object_id = obj.get("object_id")
        if not _nonblank(object_id) or object_id in object_kinds:
            raise StageError("extract_contract_invalid", f"{path}.object_id")
        kind = obj.get("kind")
        if kind not in ("package", "label", "tag", "certificate"):
            raise StageError("extract_contract_invalid", f"{path}.kind")
        object_kinds[object_id] = kind
        _check_b001_refs(obj, path, evidence_index)

    for path, fact in _b001_records(extracted, "facts"):
        if not _nonblank(fact.get("key")):
            raise StageError("extract_contract_invalid", f"{path}.key")
        status = fact.get("status")
        if status not in ("observed", "absent", "unreadable", "not_submitted", "unknown"):
            raise StageError("extract_contract_invalid", f"{path}.status")
        if "value" not in fact or (fact["value"] is not None) != (status == "observed"):
            raise StageError("extract_contract_invalid", f"{path}.value")
        object_id = fact.get("object_id")
        if object_id is not None and (not _nonblank(object_id) or object_id not in object_kinds):
            raise StageError("extract_contract_invalid", f"{path}.object_id")
        _check_b001_refs(fact, path, evidence_index)

    for path, relation in _b001_records(extracted, "relations"):
        kind = relation.get("kind")
        if not _nonblank(kind) or kind not in B001_RELATION_ENDPOINTS:
            raise StageError("extract_contract_invalid", f"{path}.kind")
        if relation.get("status") not in ("observed", "absent", "unknown"):
            raise StageError("extract_contract_invalid", f"{path}.status")
        source_kind, target_kinds = B001_RELATION_ENDPOINTS[kind]
        for field, allowed_kinds in (("from_object_id", (source_kind,)), ("to_object_id", target_kinds)):
            object_id = relation.get(field)
            if not _nonblank(object_id) or object_kinds.get(object_id) not in allowed_kinds:
                raise StageError("extract_contract_invalid", f"{path}.{field}")
        _check_b001_refs(relation, path, evidence_index)

    for path, conflict in _b001_records(extracted, "conflicts"):
        for field in ("field", "reason"):
            if not _nonblank(conflict.get(field)):
                raise StageError("extract_contract_invalid", f"{path}.{field}")
        for field in ("left", "right"):
            if field not in conflict:
                raise StageError("extract_contract_invalid", f"{path}.{field}")
        _check_b001_refs(conflict, path, evidence_index)

    for field in ("missing_materials", "warnings"):
        if any(not isinstance(item, str) for item in extracted[field]):
            raise StageError("extract_contract_invalid", field)
    return evidence_index


class AuditPipeline:
    def __init__(self, protocol, project_dir):
        self.protocol = protocol
        self.project_dir = project_dir
        self._mock_adapters = None
        self._team_adapters = {}

    def _adapters(self, config):
        if config["mode"] == "mock":
            if self._mock_adapters is None:
                self._mock_adapters = load_mocks(self.project_dir)
            return self._mock_adapters
        key = (config["extractor"], config["judge"])
        if key not in self._team_adapters:
            self._team_adapters[key] = (_import_adapter(config, "extractor"), _import_adapter(config, "judge"))
        return self._team_adapters[key]

    def run_unit(self, input_path, context, artifact):
        started = monotonic()
        unit_id = context["audit_unit_id"]
        prediction = {key: context[key] for key in ("audit_unit_id", "rule_id", "rule_version")}
        prediction.update(
            artifact_version=artifact["artifact_version"],
            trace_id=uuid4().hex,
            cost_units=None,
            latency_ms=0,
        )
        trace = dict(
            prediction,
            sample_id=context["sample_id"],
            artifact_sha256=artifact["sha256"],
            artifact_path=artifact["path"],
            mode=artifact["config"]["mode"],
        )
        stage = "adapters"
        try:
            extract, judge = self._adapters(artifact["config"])
            stage = "extract"
            read_material = material_reader(input_path, context, self.protocol)
            extracted = _adapter_result(stage, extract(deepcopy(context), read_material), unit_id)
            evidence_index = _check_b001_extract(context, extracted) if context["rule_id"] == "B001" else None
            stage = "judge"
            judge_context = deepcopy(context)
            if context["rule_id"] in GRAPHICS_RULES:
                # F05 needs the image bytes: the judge gets the input root so it
                # can open each material's relative_path. Other rules keep the
                # exact context the extractor contract pins.
                judge_context.setdefault("_material_root", str(Path(input_path).absolute().parent))
            judged = _adapter_result(
                stage, judge(judge_context, deepcopy(extracted), deepcopy(artifact)), unit_id
            )
            stage = "map_output"
            if evidence_index is None:
                evidence_index = _evidence_index(context, extracted)
            evidence = _official_evidence(context, extracted, judged, index=evidence_index)
            trace["evidence_refs"] = deepcopy(judged["evidence_refs"])
            trace["evidence_sources"] = {ref: evidence_index[ref] for ref in judged["evidence_refs"]}
            if judged.get("evidence_items") is not None:
                trace["judge_evidence_items"] = deepcopy(judged["evidence_items"])
            prediction.update(
                execution_status="completed",
                label=judged["verdict"],
                applicability=judged["applicability"],
                reason_code=judged["reason_code"],
                reason=judged["reason"],
                evidence=evidence,
            )
            issues = self.protocol.prediction_errors(prediction, context, artifact["artifact_version"])
            if issues:
                raise StageError("prediction_contract_invalid", issues)
        except Exception as exc:
            if isinstance(exc, StageError):
                code, detail = exc.code, exc.detail
            else:
                code, detail = f"{stage}_failed", type(exc).__name__
            prediction.update(
                execution_status="error",
                label=None,
                applicability=None,
                reason_code="execution_error",
                reason=f"审核执行失败（{stage}）",
                error_code=code,
                evidence=[],
            )
            trace.update(failed_stage=stage, diagnostic=detail)

        prediction["latency_ms"] = (monotonic() - started) * 1000
        issues = self.protocol.prediction_errors(prediction, context, artifact["artifact_version"])
        if issues:
            raise ValueError(f"Unable to serialize prediction: {issues}")
        trace.update(prediction)
        return prediction, trace
