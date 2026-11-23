"""Generate and verify the exact 60-rule ledger CSV (R001-R060) for A-INCR-01 / P0-2."""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import importlib
import io
import json
from pathlib import Path
import re
import sys


PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT / "docs" / "rule_ledger_60.csv"

FAMILIES = {
    "F01": ("实拍证据完整性", "tests/test_team_a_f01_f02.py"),
    "F02": ("商品身份与型号", "tests/test_team_a_f01_f02.py"),
    "F03": ("字段完整性与格式", "tests/test_team_a_f03_f07.py"),
    "F04": ("标签位置与载体", "tests/test_team_a_f04.py"),
    "F05": ("图形与视觉关系", "tests/test_team_a_f05.py"),
    "F06": ("警示与说明内容", "tests/test_team_a_f06.py"),
    "F07": ("参数与数值关系", "tests/test_team_a_f03_f07.py"),
    "F08": ("证明文件结构与时效", "tests/test_team_a_f08.py"),
    "F09": ("跨材料关系核验", "tests/test_team_a_f09.py"),
    "F10": ("适用条件与规则边界", "tests/test_team_a_f10.py"),
}

# Map internal helper/module names in team_a.py to human-readable shared capabilities (A-REUSE-01/02)
SHARED_CAPABILITY_RULES = (
    ("model_normalization", ("normalize_model", "normalize_text", "models_equal", "check_material_number")),
    ("date_capability", ("parse_date", "parse_calendar_date", "check_batch_number")),
    ("unit_capability", ("_measure", "_parse_range", "_number", "_format_mm")),
    ("field_evidence_reader", ("_field", "_field_block", "_read_material_field", "_certificate_field", "_f06_text", "_feature_on")),
    ("object_relation_carrier", ("_carrier_value", "_same_label_signal", "_tag_link_signal", "_objects_by_id")),
    ("bbox_geometry", ("_bbox_of", "_field_boxes", "_segment_hits_rect", "_cut_lines")),
    ("graphics_primitives", ("team_a_graphics", "_f05_images", "_f05_marks", "_f05_region")),
)

CSV_COLUMNS = [
    "rule_id",
    "rule_version",
    "rule_family_id",
    "rule_family",
    "source_locator",
    "rule_text_sha256",
    "sop_file",
    "handler",
    "extractor",
    "shared_dependencies",
    "applicability_fields",
    "pass_codes",
    "reject_codes",
    "ambiguous_codes",
    "evidence_roles",
    "test_file",
    "test_case_ids",
    "policy_sha256",
    "status",
]


def _canonical_json_bytes(obj: object) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _effective_config(config: dict, rule_id: str, version: str) -> dict:
    overrides = config.get("rule_overrides", {}) if isinstance(config.get("rule_overrides"), dict) else {}
    effective = {k: v for k, v in config.items() if k != "rule_overrides"}
    selected = overrides.get(f"{rule_id}@{version}", {})
    if isinstance(selected, dict):
        effective.update(selected)
    return effective


def _collect_handler_calls(team_a_source: str) -> dict[str, set[str]]:
    tree = ast.parse(team_a_source)
    calls_by_fn: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            called: set[str] = set()
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Name):
                        called.add(sub.func.id)
                    elif isinstance(sub.func, ast.Attribute):
                        called.add(sub.func.attr)
                        if isinstance(sub.func.value, ast.Name):
                            called.add(sub.func.value.id)
                elif isinstance(sub, ast.Name):
                    if sub.id == "team_a_graphics":
                        called.add("team_a_graphics")
            calls_by_fn[node.name] = called
    return calls_by_fn


def _shared_deps_for_handler(fn_name: str, calls_by_fn: dict[str, set[str]]) -> list[str]:
    direct = calls_by_fn.get(fn_name, set())
    # One-hop expansion through helper functions in team_a.py for accurate dependency tracing
    expanded = set(direct)
    for callee in list(direct):
        if callee in calls_by_fn:
            expanded.update(calls_by_fn[callee])
    deps = []
    for cap_name, markers in SHARED_CAPABILITY_RULES:
        if any(m in expanded for m in markers):
            deps.append(cap_name)
    return deps


def _collect_test_ids(test_file_rel: str, rule_id: str) -> list[str]:
    path = PROJECT / test_file_rel
    if not path.is_file():
        return []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    rid_lower = rule_id.lower()
    rid_pattern = re.compile(rf"\b{re.escape(rule_id)}\b", re.IGNORECASE)
    matched: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        cls_matches = bool(rid_pattern.search(node.name)) or rid_lower in node.name.lower()
        for item in node.body:
            if not isinstance(item, ast.FunctionDef) or not item.name.startswith("test_"):
                continue
            seg = ast.get_source_segment(source, item) or ""
            if cls_matches or rid_lower in item.name.lower() or rid_pattern.search(seg):
                matched.append(f"{node.name}.{item.name}")
    # Also check R014 dedicated contract/team tests
    if rule_id == "R014":
        for extra in ("tests/test_team_a.py", "tests/test_r014_team_chain.py"):
            ep = PROJECT / extra
            if ep.is_file():
                matched.append(extra)
    return matched


def build_rows(*, official_dir: Path | None = None) -> list[dict[str, str]]:
    if str(PROJECT) not in sys.path:
        sys.path.insert(0, str(PROJECT))

    rule_texts_doc = json.loads((PROJECT / "sop" / "rule_texts.json").read_text(encoding="utf-8"))
    rule_texts = {
        (item["rule_id"], item["rule_version"]): item
        for item in rule_texts_doc.get("rules", [])
    }

    official_rules = {}
    if official_dir is not None:
        official_jsonl = Path(official_dir).expanduser().resolve() / "01_规则包" / "进阶规则60条.jsonl"
        if official_jsonl.is_file():
            for line in official_jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                official_rules[(obj["rule_id"], obj["version"])] = obj

    config = json.loads((PROJECT / "config" / "team.json").read_text(encoding="utf-8"))
    team_a = importlib.import_module("team_a")
    handlers = getattr(team_a, "HANDLERS", {})
    version_support = getattr(team_a, "VERSION_SUPPORT", {})
    calls_by_fn = _collect_handler_calls((PROJECT / "team_a.py").read_text(encoding="utf-8"))

    rows: list[dict[str, str]] = []
    for index in range(1, 61):
        rule_id = f"R{index:03d}"
        rule_version = "3.0"
        family_id = f"F{(index - 1) // 6 + 1:02d}"
        family_name, default_test_file = FAMILIES[family_id]

        rt = rule_texts.get((rule_id, rule_version))
        if rt is None:
            raise ValueError(f"Missing {rule_id}@{rule_version} in sop/rule_texts.json")
        rule_text_sha = rt["sha256"]
        if (rule_id, rule_version) in official_rules:
            off_sha = hashlib.sha256(official_rules[(rule_id, rule_version)]["rule_text"].encode("utf-8")).hexdigest()
            if off_sha != rule_text_sha:
                raise ValueError(f"Official rule_text SHA mismatch for {rule_id}@{rule_version}")

        sop_rel = f"sop/{rule_id}_{rule_version}.json"
        sop_path = PROJECT / sop_rel
        if not sop_path.is_file():
            raise ValueError(f"Missing SOP file: {sop_rel}")
        sop_doc = json.loads(sop_path.read_text(encoding="utf-8"))
        sop_body = sop_doc.get("sop") or {}
        applicability = sop_body.get("applicability") or {}
        label_conds = sop_body.get("label_conditions") or {}

        handler_fn = handlers.get(rule_id)
        handler_name = f"team_a:{handler_fn.__name__}" if callable(handler_fn) else ""
        supported = version_support.get(rule_id)
        handler_ok = bool(callable(handler_fn) and (supported is None or rule_version in supported))

        eff_cfg = _effective_config(config, rule_id, rule_version)
        policy_sha = hashlib.sha256(
            _canonical_json_bytes({
                "rule_id": rule_id,
                "rule_version": rule_version,
                "rule_text_sha256": rule_text_sha,
                "config": eff_cfg,
            })
        ).hexdigest()

        deps = _shared_deps_for_handler(handler_fn.__name__, calls_by_fn) if callable(handler_fn) else []
        test_file = "tests/test_team_a.py" if rule_id == "R014" else default_test_file
        test_ids = _collect_test_ids(default_test_file, rule_id)
        if rule_id == "R014" and not test_ids:
            test_ids = _collect_test_ids("tests/test_team_a.py", rule_id)

        pass_codes = [c["reason_code"] for c in label_conds.get("pass", []) if isinstance(c, dict) and c.get("reason_code")]
        reject_codes = [c["reason_code"] for c in label_conds.get("reject", []) if isinstance(c, dict) and c.get("reason_code")]
        ambiguous_codes = [c["reason_code"] for c in label_conds.get("ambiguous", []) if isinstance(c, dict) and c.get("reason_code")]
        evidence_roles = [
            e["material_role"]
            for e in sop_body.get("evidence_requirements", [])
            if isinstance(e, dict) and e.get("material_role") and e["material_role"] != "evidence_bbox"
        ]
        app_fields = list(applicability.get("metadata_fields") or [])
        status = "implemented_tested" if (handler_ok and sop_path.is_file() and bool(test_ids)) else "incomplete"

        rows.append({
            "rule_id": rule_id,
            "rule_version": rule_version,
            "rule_family_id": family_id,
            "rule_family": family_name,
            "source_locator": f"01_规则包/进阶规则60条.jsonl#{rule_id}@{rule_version}",
            "rule_text_sha256": rule_text_sha,
            "sop_file": sop_rel,
            "handler": handler_name,
            "extractor": str(eff_cfg.get("extractor", "")),
            "shared_dependencies": ";".join(deps),
            "applicability_fields": ";".join(app_fields),
            "pass_codes": ";".join(pass_codes),
            "reject_codes": ";".join(reject_codes),
            "ambiguous_codes": ";".join(ambiguous_codes),
            "evidence_roles": ";".join(evidence_roles),
            "test_file": test_file,
            "test_case_ids": ";".join(test_ids[:8]) + (f";...(+{len(test_ids) - 8})" if len(test_ids) > 8 else ""),
            "policy_sha256": policy_sha,
            "status": status,
        })

    if len(rows) != 60 or [r["rule_id"] for r in rows] != [f"R{i:03d}" for i in range(1, 61)]:
        raise ValueError("Ledger must contain exactly R001..R060")
    return rows


def render_csv(rows: list[dict[str, str]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Target CSV path (default: docs/rule_ledger_60.csv)")
    parser.add_argument("--official-dir", type=Path, default=None, help="Optional official pack root to cross-check rule_text hashes")
    parser.add_argument("--check", action="store_true", help="Verify target CSV matches generated output without rewriting")
    args = parser.parse_args()

    rows = build_rows(official_dir=args.official_dir)
    expected = render_csv(rows)
    if args.check:
        if not args.out.is_file():
            print(f"Missing ledger CSV: {args.out}", file=sys.stderr)
            return 1
        actual = args.out.read_text(encoding="utf-8")
        if actual != expected:
            print(f"Ledger CSV drifted from repo state: {args.out}. Run `python -B tools/build_ledger.py`.", file=sys.stderr)
            return 1
        print(f"Ledger CSV OK: {len(rows)} rules (R001-R060), all status={sorted({r['status'] for r in rows})}")
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(expected, encoding="utf-8", newline="\n")
    print(f"Wrote {args.out} ({len(rows)} rules, R001-R060)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
