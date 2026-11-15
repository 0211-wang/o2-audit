"""Replay synthetic team-0.2 fixtures for the C integration checks."""

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any


def load_mocks(
    root: Path,
) -> tuple[
    Callable[[dict, Callable[[str], bytes]], dict],
    Callable[[dict, dict, Any], dict],
]:
    """Load synthetic cases from the repository root and return B and A adapters."""
    fixture_dir = root / "tests" / "fixtures" / "contracts"
    cases = {}
    for fixture_path in (fixture_dir / "r014" / "cases.json", fixture_dir / "states.json"):
        for case in json.loads(fixture_path.read_text(encoding="utf-8")):
            unit_id = case["context"]["audit_unit_id"]
            if unit_id in cases:
                raise ValueError(f"Duplicate synthetic mock unit: {unit_id}")
            cases[unit_id] = case

    def match_case(context: dict) -> dict:
        unit_id = context.get("audit_unit_id")
        if unit_id not in cases:
            raise ValueError(f"No synthetic mock fixture for unit: {unit_id!r}")
        case = cases[unit_id]
        if json.dumps(context, sort_keys=True) != json.dumps(case["context"], sort_keys=True):
            raise ValueError(f"Context differs from the synthetic fixture for unit: {unit_id}")
        return case

    def extract(context: dict, read_material: Callable[[str], bytes]) -> dict:
        result = match_case(context)["b_result"]
        if result["execution_status"] == "completed":
            for material in context["materials"]:
                read_material(material["material_id"])
        return deepcopy(result)

    def judge(context: dict, b_result: dict, artifact: Any) -> dict:
        case = match_case(context)
        if b_result != case["b_result"]:
            raise ValueError(f"BResult differs from the synthetic fixture for unit: {context['audit_unit_id']}")
        if case["a_result"] is None:
            raise ValueError("A mock must not run after a B mock execution error")
        return deepcopy(case["a_result"])

    return extract, judge
