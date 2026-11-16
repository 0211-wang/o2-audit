"""The C-owned path from a single audit input to the official prediction."""

from copy import deepcopy
from importlib import import_module
from time import monotonic
from uuid import uuid4

from .artifacts import material_reader
from .mocks import load_mocks


CONTRACT_VERSION = "team-0.2"
RESULT_ARRAYS = {
    "extract": ("facts", "evidence", "missing_materials", "conflicts", "warnings"),
    "judge": ("evidence_refs", "hit_rules", "rule_results"),
}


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


def _official_evidence(context, extracted, judged):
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

    refs = judged["evidence_refs"]
    if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in index for ref in refs):
        raise StageError("invalid_evidence_reference")
    return [index[ref] for ref in refs]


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
            stage = "judge"
            judged = _adapter_result(
                stage, judge(deepcopy(context), deepcopy(extracted), deepcopy(artifact)), unit_id
            )
            stage = "map_output"
            prediction.update(
                execution_status="completed",
                label=judged["verdict"],
                applicability=judged["applicability"],
                reason_code=judged["reason_code"],
                reason=judged["reason"],
                evidence=_official_evidence(context, extracted, judged),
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
