"""Build, verify, and select frozen rule policies and unit-scoped materials."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
from pathlib import Path
from typing import Callable


_MANIFEST = "artifact_manifest.json"
_JSON_LIMIT = 64 * 1024 * 1024
_ENTRY_FIELDS = {"rule_id", "rule_version", "artifact_version", "path", "sha256"}


def _inspect_path(path: Path, *, missing_ok: bool = False):
    absolute = path.absolute()
    component = Path(absolute.anchor)
    info = component.lstat()
    for part in absolute.parts[1:]:
        component /= part
        try:
            info = component.lstat()
        except FileNotFoundError:
            if missing_ok:
                return None
            raise
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Symbolic or redirected path is not accepted: {component}")
    return info


def _read_bytes(path: Path, *, limit: int | None = None) -> bytes:
    info = _inspect_path(path)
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


def _artifact_version(sha256: str) -> str:
    return f"sha256-{sha256}"


def rule_config(config: dict, rule_id: str, version: str) -> dict:
    """Select and freeze the configuration for one rule/version."""
    overrides = config.get("rule_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("rule_overrides must be an object")
    selected = overrides.get(f"{rule_id}@{version}", {})
    if not isinstance(selected, dict):
        raise ValueError(f"Invalid rule override for {rule_id}@{version}")
    effective = {key: value for key, value in config.items() if key != "rule_overrides"}
    effective.update(selected)
    if "rule_overrides" in effective:
        raise ValueError("Nested rule_overrides are not supported")
    _check_config(effective)
    return effective


def build(rules_path: Path, config_path: Path, out: Path, protocol) -> None:
    """Build per-rule policy files into a new directory and publish the manifest last."""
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

    _inspect_path(out.parent, missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    _inspect_path(out.parent)
    out.mkdir()
    try:
        engine = out / "engine"
        engine.mkdir()
        entries = []
        for index, ((rule_id, version), rule) in enumerate(sorted(rules.items()), start=1):
            policy_path = engine / f"{index:06d}.json"
            policy = _json_bytes({"rule": rule, "config": rule_config(config, rule_id, version)})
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
    manifest = protocol.strict_loads(_read_bytes(root / _MANIFEST, limit=_JSON_LIMIT).decode("utf-8"))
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

        data = _read_bytes(root / relative, limit=_JSON_LIMIT)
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
    root = input_path.absolute().parent
    materials = {item["material_id"]: item["relative_path"] for item in context["materials"]}

    def read(material_id: str) -> bytes:
        if not isinstance(material_id, str) or material_id not in materials:
            raise ValueError(f"Unknown material ID in current unit: {material_id}")
        relative = materials[material_id]
        if not protocol.safe_relative(relative):
            raise ValueError(f"Unsafe path for material: {material_id}")
        return _read_bytes(root / relative)

    return read
