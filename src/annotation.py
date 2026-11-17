"""Map target extraction and whole-unit audit results to official annotations."""

from collections import Counter
from copy import deepcopy

from .artifacts import material_reader
from .pipeline import AuditPipeline, StageError, _import_adapter


_IDENTITY_FIELDS = ("annotation_id", "audit_unit_id", "material_id", "page_index")
_EXTRACTED_FIELDS = {"value", "status", "bbox"}


def _identifier(row, key):
    value = row.get(key) if isinstance(row, dict) else None
    return value if isinstance(value, str) else None


def _duplicates(ids):
    return {identifier for identifier, count in Counter(ids).items() if identifier is not None and count > 1}


def _extract_target(annotator, input_path, context, target, protocol):
    material_id = target["material_id"]
    try:
        content = material_reader(input_path, context, protocol)(material_id)
    except (OSError, ValueError) as exc:
        raise StageError("annotation_material_read_failed", type(exc).__name__) from exc

    def read_target(requested_id):
        if requested_id != material_id:
            raise StageError("annotation_source_mismatch", "Only the target material is available to the annotator")
        return content

    try:
        extracted = annotator(deepcopy(context), deepcopy(target), read_target)
    except StageError:
        raise
    except Exception as exc:
        raise StageError("annotation_extractor_failed", type(exc).__name__) from exc
    if not isinstance(extracted, dict) or set(extracted) != _EXTRACTED_FIELDS:
        raise StageError("annotation_provider_invalid", "Expected value, status, and bbox")
    return extracted


def run_annotations(input_path, targets_path, artifacts, protocol, project_dir):
    """Return one trace per target and an official row for each successful extraction and audit."""
    contexts = protocol.read_rows(input_path, missing_ok=False)
    targets = protocol.read_rows(targets_path, missing_ok=False)
    unit_ids = [_identifier(context, "audit_unit_id") for context in contexts]
    by_unit = dict(zip(unit_ids, contexts))
    duplicate_units = _duplicates(unit_ids)
    duplicate_targets = _duplicates(_identifier(target, "annotation_id") for target in targets)
    pipeline = AuditPipeline(protocol, project_dir)
    providers, audits = {}, {}
    rows, traces = [], []

    for index, target in enumerate(targets, start=1):
        annotation_id = _identifier(target, "annotation_id")
        unit_id = _identifier(target, "audit_unit_id")
        trace = {"target_record": index, "annotation_id": annotation_id, "audit_unit_id": unit_id}
        traces.append(trace)
        stage = "target_validation"
        try:
            issues = protocol.annotation_target_errors(target)
            if issues:
                raise StageError("annotation_target_invalid", issues)
            if annotation_id in duplicate_targets:
                raise StageError("duplicate_annotation_id")
            if unit_id in duplicate_units:
                raise StageError("duplicate_input_id")
            if unit_id not in by_unit:
                raise StageError("annotation_unit_not_found")
            context = by_unit[unit_id]
            issues = protocol.input_errors(context)
            if issues:
                raise StageError("annotation_input_invalid", issues)
            trace.update(material_id=target["material_id"], page_index=target["page_index"])
            if not any(
                material["material_id"] == target["material_id"] and material["page_index"] == target["page_index"]
                for material in context["materials"]
            ):
                raise StageError("annotation_source_mismatch")

            stage = "artifact"
            key = context["rule_id"], context["rule_version"]
            trace.update(rule_id=key[0], rule_version=key[1])
            artifact = artifacts.get(key)
            if artifact is None:
                raise StageError("artifact_not_found")
            trace.update(
                artifact_version=artifact["artifact_version"],
                artifact_sha256=artifact["sha256"],
                artifact_path=artifact["path"],
            )

            stage = "annotator"
            config = artifact["config"]
            provider_name = config.get("annotator")
            if provider_name is None:
                raise StageError("annotator_not_configured")
            if provider_name not in providers:
                providers[provider_name] = _import_adapter(config, "annotator")
            extracted = _extract_target(providers[provider_name], input_path, context, target, protocol)

            stage = "audit"
            if unit_id not in audits:
                try:
                    audits[unit_id], audit_trace = pipeline.run_unit(input_path, context, artifact)
                except Exception as exc:
                    audits[unit_id] = {"execution_status": "error", "error_code": type(exc).__name__}
                else:
                    trace["audit_trace"] = audit_trace
            prediction = audits[unit_id]
            trace["audit_trace_id"] = prediction.get("trace_id")
            if prediction["execution_status"] != "completed":
                raise StageError("annotation_audit_failed", prediction.get("error_code"))

            stage = "output"
            row = {key: target[key] for key in _IDENTITY_FIELDS}
            row.update(extracted, label=prediction["label"])
            issues = protocol.annotation_errors(row, target, context)
            if issues:
                raise StageError("annotation_output_invalid", issues)
        except StageError as exc:
            trace.update(execution_status="error", error_code=exc.code, failed_stage=stage, diagnostic=exc.detail)
        except Exception as exc:
            trace.update(
                execution_status="error",
                error_code=f"annotation_{stage}_failed",
                failed_stage=stage,
                diagnostic=type(exc).__name__,
            )
        else:
            rows.append(row)
            trace["execution_status"] = "completed"
    return rows, traces
