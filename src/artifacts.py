"""Build, verify, and select frozen rule policies and unit-scoped materials."""

from __future__ import annotations

from copy import deepcopy
import csv
import hashlib
import io
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Callable

from .dependencies import PROJECT_DIR, rule_capabilities


_MANIFEST = "artifact_manifest.json"
_LEDGER_CSV = "rule_ledger.csv"
_JSON_LIMIT = 64 * 1024 * 1024
_ENTRY_FIELDS = {"rule_id", "rule_version", "artifact_version", "path", "sha256"}
OFFICIAL_LEDGER_COLUMNS = (
    "rule_id",
    "rule_version",
    "build_status",
    "artifact_version",
    "artifact_sha256",
    "trace_path",
    "shared_capabilities",
    "build_seconds",
    "manual_edit_count",
    "accuracy",
    "machine_review_rate",
)


def _check_not_symlink(target: Path, *, missing_ok: bool = False):
    try:
        info = target.lstat()
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError(f"Symbolic or redirected path is not accepted: {target}")
    return info


def _inspect_path(path: Path, *, missing_ok: bool = False, base: Path | None = None):
    """Reject symlinks/reparse points on ``path`` itself and every segment under ``base``.

    Top-level CLI arguments (``base=None``) check ``path`` directly via ``lstat`` so
    OS-managed root symlinks such as macOS ``/var -> /private/var`` and ``/tmp -> /private/tmp``
    do not break valid temporary directories while symlinked targets remain rejected.
    """
    target = Path(os.path.abspath(path))
    if base is None:
        return _check_not_symlink(target, missing_ok=missing_ok)
    anchor = Path(os.path.abspath(base))
    info = _check_not_symlink(anchor, missing_ok=missing_ok)
    if info is None:
        return None
    rel = target.relative_to(anchor)
    current = anchor
    for part in rel.parts:
        current = current / part
        info = _check_not_symlink(current, missing_ok=missing_ok)
        if info is None:
            return None
    return info


def _read_bytes(path: Path, *, limit: int | None = None, base: Path | None = None) -> bytes:
    info = _inspect_path(path, base=base)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    if limit is None:
        return path.read_bytes()
    if info.st_size > limit:
        raise ValueError(f"JSON file exceeds 64 MiB: {path}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"JSON file exceeds 64 MiB: {path}")
    return data


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _identifier(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 256


def _rule_key(rule: dict) -> tuple[str, str]:
    if not isinstance(rule, dict) or not all(_identifier(rule.get(key)) for key in ("rule_id", "version")):
        raise ValueError("Each rule needs nonblank rule_id and version strings")
    rule_text = rule.get("rule_text")
    if not isinstance(rule_text, str) or not rule_text.strip():
        raise ValueError("Each rule needs nonblank rule_text")
    return rule["rule_id"], rule["version"]


def _check_config(config: dict) -> None:
    if not isinstance(config, dict) or config.get("mode") not in ("mock", "team"):
        raise ValueError('Config must select mode "mock" or "team"')
    adapters = ["extractor", "judge"] if config["mode"] == "team" else []
    adapters.extend(field for field in ("annotator", "iteration_decider") if field in config)
    for key in adapters:
        adapter = config.get(key)
        if not isinstance(adapter, str) or not re.fullmatch(r"[\w.]+:\w+", adapter):
            raise ValueError(f"{config['mode'].capitalize()} config needs {key} in module:function form")
    if "rules" in config:
        rules_cfg = config["rules"]
        if not isinstance(rules_cfg, dict) or any(not _identifier(k) or not isinstance(v, dict) for k, v in rules_cfg.items()):
            raise ValueError("Config rules must map rule_id strings to parameter objects")
    if "capabilities" in config:
        caps_cfg = config["capabilities"]
        if not isinstance(caps_cfg, dict) or any(not _identifier(k) or not _identifier(v) for k, v in caps_cfg.items()):
            raise ValueError("Config capabilities must map capability names to nonblank version strings")


def _artifact_version(sha256: str) -> str:
    return f"sha256-{sha256}"


def _scope_rule_parameters(rules_table: dict, rule_id: str, version: str) -> dict | None:
    """Extract only ``rule_id``'s parameter slice (and ``version``'s threshold if versioned)."""
    if rule_id not in rules_table:
        return None
    entry = deepcopy(rules_table[rule_id])
    thresholds = entry.get("thresholds_mm")
    if isinstance(thresholds, dict) and thresholds:
        if version in thresholds:
            entry["thresholds_mm"] = {version: thresholds[version]}
        else:
            entry["thresholds_mm"] = {}
    return {rule_id: entry}


def rule_config(config: dict, rule_id: str, version: str) -> dict:
    """Select and freeze the configuration and transitive capabilities for one rule/version."""
    overrides = config.get("rule_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("rule_overrides must be an object")
    selected = overrides.get(f"{rule_id}@{version}", {})
    if not isinstance(selected, dict):
        raise ValueError(f"Invalid rule override for {rule_id}@{version}")
    effective = deepcopy({key: value for key, value in config.items() if key != "rule_overrides"})
    effective.update(deepcopy(selected))
    if "rule_overrides" in effective:
        raise ValueError("Nested rule_overrides are not supported")
    _check_config(effective)

    if "rules" in effective:
        scoped_rules = _scope_rule_parameters(effective["rules"], rule_id, version)
        if scoped_rules is None:
            effective.pop("rules", None)
        else:
            effective["rules"] = scoped_rules

    if "capabilities" in effective:
        needed = set(rule_capabilities(rule_id))
        effective["capabilities"] = {
            cap: effective["capabilities"][cap]
            for cap in sorted(effective["capabilities"])
            if cap in needed
        }

    return effective


def _synthesize_sop_doc(rule: dict, config: dict, entry: dict, rule_text_sha256: str, deps: tuple[str, ...]) -> dict:
    rule_id, version = entry["rule_id"], entry["rule_version"]
    repo_sop = PROJECT_DIR / "sop" / f"{rule_id}_{version}.json"
    if repo_sop.is_file():
        try:
            doc = json.loads(repo_sop.read_text(encoding="utf-8"))
            if (
                isinstance(doc, dict)
                and doc.get("rule_id") == rule_id
                and doc.get("rule_version") == version
                and isinstance(doc.get("artifact"), dict)
                and doc["artifact"].get("source_hash") == rule_text_sha256
            ):
                doc["template_only"] = False
                doc["artifact"] = {
                    "version": entry["artifact_version"],
                    "source_hash": rule_text_sha256,
                    "dependencies": list(deps) or [entry["path"]],
                }
                return doc
        except (OSError, ValueError, TypeError):
            pass

    return {
        "template_only": False,
        "rule_id": rule_id,
        "rule_version": version,
        "source_quotes": [{"quote": rule["rule_text"], "source": "rules.jsonl", "locator": f"{rule_id}@{version}"}],
        "sop": {
            "applicability": {"rule_id": rule_id, "rule_version": version},
            "facts_to_check": [{"fact": "rule_input", "item": "all", "reading": "Evaluate unit materials under frozen rule"}],
            "evidence_requirements": [{"material_role": "materials", "requirement": "Cite unit-scoped material_id and page_index"}],
            "normalization": ["Unicode NFKC + strip outer whitespace"],
            "decision_order": ["applicability", "conflict_or_exception", "violation", "unknown", "pass"],
            "label_conditions": {"pass": [], "reject": [], "ambiguous": []},
            "clarifications": [],
        },
        "build_policy": {
            "atomic_capabilities": list(deps) or ["core_pipeline"],
            "reuse_decisions": [f"Transitive shared capabilities: {', '.join(deps) or 'core_pipeline'}"],
            "data_requirements": ["Input JSONL + relative materials only; no reference leakage"],
            "labeling_plan": {"consistency": "annotate label shares AuditPipeline.run_unit with infer"},
            "model_and_tool_config": {
                "mode": config.get("mode"),
                "extractor": config.get("extractor") or "mock",
                "judge": config.get("judge") or "mock",
            },
            "evaluation_plugins": ["quality", "evidence_basis", "iteration_gate"],
            "quality_gates": {"schema_and_contracts": "strict"},
            "resource_budget": {"cost_units": "null_when_unknown"},
            "promotion_conditions": ["protected new_error_ids == []", "repair accuracy non-decreasing"],
            "rollback_conditions": ["restore baseline root sha256 via version rollback"],
        },
        "artifact": {
            "version": entry["artifact_version"],
            "source_hash": rule_text_sha256,
            "dependencies": list(deps) or [entry["path"]],
        },
    }


def write_artifact_companions(out: Path, entries: list[dict], policies: dict[tuple[str, str], dict]) -> None:
    """Write deterministic SOP/build_policy JSONs and 11-column rule_ledger.csv into ``out``."""
    sop_dir = out / "sop"
    sop_dir.mkdir(exist_ok=True)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=OFFICIAL_LEDGER_COLUMNS, lineterminator="\n")
    writer.writeheader()

    for entry in sorted(entries, key=lambda item: (item["rule_id"], item["rule_version"])):
        key = (entry["rule_id"], entry["rule_version"])
        policy = policies[key]
        rule = policy["rule"]
        cfg = policy["config"]
        deps = rule_capabilities(entry["rule_id"])
        rule_text_sha = hashlib.sha256(rule["rule_text"].encode("utf-8")).hexdigest()
        sop_doc = _synthesize_sop_doc(rule, cfg, entry, rule_text_sha, deps)
        sop_bytes = _json_bytes(sop_doc)
        if len(sop_bytes) > _JSON_LIMIT:
            raise ValueError(f"SOP exceeds 64 MiB for {key[0]}@{key[1]}")
        (sop_dir / f"{key[0]}_{key[1]}.json").write_bytes(sop_bytes)

        writer.writerow({
            "rule_id": entry["rule_id"],
            "rule_version": entry["rule_version"],
            "build_status": "completed",
            "artifact_version": entry["artifact_version"],
            "artifact_sha256": entry["sha256"],
            "trace_path": entry["path"],
            "shared_capabilities": ";".join(deps),
            "build_seconds": "",
            "manual_edit_count": 0,
            "accuracy": "",
            "machine_review_rate": "",
        })

    (out / _LEDGER_CSV).write_bytes(buf.getvalue().encode("utf-8"))


def build(rules_path: Path, config_path: Path, out: Path, protocol) -> None:
    """Build per-rule policy files, SOP/policy, ledger, and publish the manifest last."""
    if not stat.S_ISREG(_inspect_path(rules_path).st_mode):
        raise ValueError("Rules path must be a regular file")
    rules = {}
    for rule in protocol.read_rows(rules_path, missing_ok=False):
        key = _rule_key(rule)
        if key in rules:
            raise ValueError(f"Duplicate rule: {key[0]}@{key[1]}")
        rules[key] = rule
    if not rules:
        raise ValueError("Rules JSONL must contain at least one rule")
    config = protocol.strict_loads(_read_bytes(config_path, limit=_JSON_LIMIT).decode("utf-8"))
    _check_config(config)

    if _inspect_path(out, missing_ok=True) is not None:
        raise FileExistsError(f"Artifact output already exists: {out}")
    _inspect_path(out.parent, missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    _inspect_path(out.parent)
    out.mkdir()
    try:
        engine = out / "engine"
        engine.mkdir()
        entries = []
        policies: dict[tuple[str, str], dict] = {}
        for index, ((rule_id, version), rule) in enumerate(sorted(rules.items()), start=1):
            policy_path = engine / f"{index:06d}.json"
            policy_obj = {"rule": rule, "config": rule_config(config, rule_id, version)}
            policy = _json_bytes(policy_obj)
            if len(policy) > _JSON_LIMIT:
                raise ValueError(f"Policy exceeds 64 MiB for {rule_id}@{version}")
            policy_path.write_bytes(policy)
            digest = protocol.path_digest(policy_path)
            entries.append({
                "rule_id": rule_id,
                "rule_version": version,
                "artifact_version": _artifact_version(digest),
                "path": policy_path.relative_to(out).as_posix(),
                "sha256": digest,
            })
            policies[(rule_id, version)] = policy_obj
        write_artifact_companions(out, entries, policies)
        pending_manifest = out / ".artifact_manifest.tmp"
        manifest = _json_bytes({"entries": entries})
        if len(manifest) > _JSON_LIMIT:
            raise ValueError("Artifact manifest exceeds 64 MiB")
        pending_manifest.write_bytes(manifest)
        pending_manifest.replace(out / _MANIFEST)
    except BaseException:
        shutil.rmtree(out)
        raise


def load_artifacts(root: Path, protocol) -> dict:
    """Verify the manifest and the exact bytes of each policy before selecting a rule."""
    if not stat.S_ISDIR(_inspect_path(root).st_mode):
        raise ValueError("Artifact root must be a directory")
    manifest = protocol.strict_loads(_read_bytes(root / _MANIFEST, limit=_JSON_LIMIT, base=root).decode("utf-8"))
    if not isinstance(manifest, dict) or set(manifest) != {"entries"}:
        raise ValueError("Invalid artifact manifest")
    entries = manifest["entries"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Artifact manifest needs at least one entry")

    artifacts = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != _ENTRY_FIELDS:
            raise ValueError("Invalid artifact manifest entry")
        if not all(_identifier(entry[key]) for key in ("rule_id", "rule_version", "artifact_version")):
            raise ValueError("Invalid artifact manifest entry identifiers")
        key = entry["rule_id"], entry["rule_version"]
        if key in artifacts:
            raise ValueError(f"Duplicate artifact entry: {key[0]}@{key[1]}")
        relative = entry["path"]
        if not protocol.safe_relative(relative) or relative == _MANIFEST:
            raise ValueError(f"Invalid policy path for {key[0]}@{key[1]}")
        digest = entry["sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid artifact digest for {key[0]}@{key[1]}")

        data = _read_bytes(root / relative, limit=_JSON_LIMIT, base=root)
        if hashlib.sha256(data).hexdigest() != digest or entry["artifact_version"] != _artifact_version(digest):
            raise ValueError(f"Artifact hash or version mismatch for {key[0]}@{key[1]}")
        policy = protocol.strict_loads(data.decode("utf-8"))
        if not isinstance(policy, dict) or set(policy) != {"rule", "config"} or _rule_key(policy["rule"]) != key:
            raise ValueError(f"Policy does not match manifest for {key[0]}@{key[1]}")
        _check_config(policy["config"])
        artifacts[key] = {
            "artifact_version": entry["artifact_version"],
            "sha256": digest,
            "path": relative,
            "rule": policy["rule"],
            "config": policy["config"],
        }
    return artifacts


def material_reader(input_path: Path, context: dict, protocol) -> Callable[[str], bytes]:
    """Give the extractor read access to material IDs in this input unit."""
    input_abs = Path(os.path.abspath(input_path))
    _inspect_path(input_abs, missing_ok=True)
    root = input_abs.parent
    materials = {item["material_id"]: item["relative_path"] for item in context["materials"]}

    def read(material_id: str) -> bytes:
        if not isinstance(material_id, str) or material_id not in materials:
            raise ValueError(f"Unknown material ID in current unit: {material_id}")
        relative = materials[material_id]
        if not protocol.safe_relative(relative):
            raise ValueError(f"Unsafe path for material: {material_id}")
        return _read_bytes(root / relative, base=root)

    return read
