"""Load the published protocol 1.3.1 validators (bundled by default, overridable via official_dir)."""

from __future__ import annotations

import json
from functools import cached_property
from pathlib import Path
from runpy import run_path

from jsonschema import Draft202012Validator


DEFAULT_OFFICIAL_DIR = Path(__file__).resolve().parent / "official_protocol"


def resolve_official_dir(official_dir: Path | str | None = None) -> Path:
    if official_dir is None or (isinstance(official_dir, str) and not official_dir.strip()):
        return DEFAULT_OFFICIAL_DIR
    return Path(official_dir).expanduser().resolve()


class Protocol:
    def __init__(self, official_dir: Path | str | None = None):
        self.official_dir = resolve_official_dir(official_dir)
        protocol_dir = self.official_dir / "02_协议与评分"
        self._protocol_dir = protocol_dir
        self.tools_dir = (protocol_dir / "校验工具").resolve()
        self._contracts = run_path(str(self.tools_dir / "contracts.py"))
        hashing = run_path(str(self.tools_dir / "artifact_hash.py"))
        self.read_rows = self._contracts["read_rows"]
        self.strict_loads = self._contracts["strict_loads"]
        self.safe_relative = self._contracts["safe_relative"]
        self.path_digest = hashing["path_digest"]
        self._input = self._load_schema(protocol_dir / "input.schema.json")
        self._output = self._load_schema(protocol_dir / "output.schema.json")

    def _load_schema(self, path):
        schema = json.loads(path.read_text(encoding="utf-8"))
        return Draft202012Validator(schema)

    def input_errors(self, context):
        return self._contracts["input_errors"](context) + self._schema_errors(self._input, context)

    def prediction_errors(self, output, context, artifact_version):
        return self._contracts["prediction_errors"](output, context, artifact_version) + self._schema_errors(
            self._output, output
        )

    @cached_property
    def _annotation_target(self):
        return self._load_schema(self._protocol_dir / "annotation_task.schema.json")

    @cached_property
    def _annotation_output(self):
        return self._load_schema(self._protocol_dir / "annotation.schema.json")

    def annotation_target_errors(self, target):
        issues = self._schema_errors(self._annotation_target, target)
        if issues:
            return issues
        nonempty = self._contracts["nonempty"]
        if any(not nonempty(target[key], 256) for key in ("annotation_id", "audit_unit_id", "material_id")):
            issues.append("annotation_target_identifier")
        if not self._contracts["integer"](target["page_index"]):
            issues.append("annotation_target_page_type")
        if not target["target"].strip():
            issues.append("annotation_target_blank_instruction")
        return issues

    def annotation_errors(self, output, target, context):
        issues = self._contracts["annotation_errors"](output, target, context) + self._schema_errors(
            self._annotation_output, output
        )
        if issues:
            return issues
        if output["page_index"] != target["page_index"]:
            issues.append("annotation_wrong_target_page")
        if output["status"] != "unreadable" and not isinstance(output["value"], str):
            issues.append("annotation_value_requires_string")
        return issues

    @cached_property
    def _feedback(self):
        return self._load_schema(self._protocol_dir / "feedback.schema.json")

    def feedback_errors(self, packet):
        issues = self._schema_errors(self._feedback, packet)
        if issues:
            return issues
        if not packet["feedback_id"].strip():
            issues.append("blank_feedback_id")
        for index, item in enumerate(packet["items"]):
            if any(not value.strip() for value in item.values()):
                issues.append(f"blank_feedback_item:{index}")
        return issues

    @staticmethod
    def _schema_errors(validator, value):
        return [
            f"schema:{'.'.join(map(str, error.absolute_path)) or 'root'}:{error.validator}"
            for error in validator.iter_errors(value)
        ]
