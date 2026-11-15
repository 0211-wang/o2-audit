"""Load the published validators from a local copy of the official materials."""

import json
from pathlib import Path
from runpy import run_path

from jsonschema import Draft202012Validator


class Protocol:
    def __init__(self, official_dir: Path):
        protocol_dir = official_dir / "02_协议与评分"
        tools_dir = protocol_dir / "校验工具"
        self._contracts = run_path(str(tools_dir / "contracts.py"))
        hashing = run_path(str(tools_dir / "artifact_hash.py"))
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

    @staticmethod
    def _schema_errors(validator, value):
        return [
            f"schema:{'.'.join(map(str, error.absolute_path)) or 'root'}:{error.validator}"
            for error in validator.iter_errors(value)
        ]
