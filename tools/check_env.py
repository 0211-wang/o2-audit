"""Verify core, protocol, adapter, SOP, and OCR runtime readiness for O2."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
from pathlib import Path
import re
from runpy import run_path
import sys
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
OFFICIAL_HASH_VECTOR = "bcb026addbbf331ea2a1773165296633951bf79d37f3ee90da16324668765f8c"
REQUIRED_ADAPTER_SLOTS = ("extractor", "judge", "annotator", "iteration_decider")
_ADAPTER_RE = re.compile(r"[\w.]+:\w+")


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def check_environment(
    *,
    require_ocr: bool = False,
    require_core: bool = True,
    config_path: Path | None = None,
) -> dict:
    if str(PROJECT) not in sys.path:
        sys.path.insert(0, str(PROJECT))

    errors: list[str] = []
    warnings: list[str] = []

    # 1. Core runtime & bundled protocol 1.3.1 hash vector check
    has_jsonschema = _module_available("jsonschema")
    if require_core and not has_jsonschema:
        errors.append("missing_jsonschema: run `pip install -r requirements.lock`")

    bundled_hash_ok = False
    hash_tool = PROJECT / "src" / "official_protocol" / "02_协议与评分" / "校验工具" / "artifact_hash.py"
    if hash_tool.is_file():
        hashing = run_path(str(hash_tool))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "hash_fixture"
            (root / "中文").mkdir(parents=True)
            (root / "a.txt").write_bytes(b"a\n")
            (root / "中文" / "b.txt").write_bytes(b"b")
            bundled_hash_ok = hashing["path_digest"](root) == OFFICIAL_HASH_VECTOR
    if not bundled_hash_ok:
        errors.append("bundled_protocol_hash_mismatch")

    # 2. Config & adapter readiness (all 4 slots required in config/team.json)
    cfg_file = config_path if config_path is not None else (PROJECT / "config" / "team.json")
    config = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.is_file() else {}
    adapter_slots = {
        slot: config.get(slot)
        for slot in REQUIRED_ADAPTER_SLOTS
    }
    missing_or_bad = [
        slot
        for slot, val in adapter_slots.items()
        if not isinstance(val, str) or _ADAPTER_RE.fullmatch(val) is None
    ]
    if missing_or_bad:
        errors.append(
            f"incomplete_team_config: missing or invalid adapter slot(s) in {cfg_file.name}: {', '.join(missing_or_bad)}"
        )

    # 3. Rule engine & SOP coverage
    handler_count = 0
    all_61_handlers = False
    try:
        team_a = importlib.import_module("team_a")
        handlers = getattr(team_a, "HANDLERS", {})
        handler_count = len(handlers)
        all_61_handlers = ("B001" in handlers) and all(f"R{i:03d}" in handlers for i in range(1, 61))
    except Exception as exc:
        errors.append(f"team_a_import_failed: {exc}")

    sop_index = PROJECT / "sop" / "index.json"
    sop_count = 0
    if sop_index.is_file():
        sop_count = int(json.loads(sop_index.read_text(encoding="utf-8")).get("count", 0))

    # 4. OCR runtime dependencies (requirements-ocr.lock)
    ocr_modules = {
        "PIL": _module_available("PIL"),
        "cv2": _module_available("cv2"),
        "onnxruntime": _module_available("onnxruntime"),
        "rapidocr_onnxruntime": _module_available("rapidocr_onnxruntime"),
    }
    ocr_ready = all(ocr_modules.values())
    if not ocr_ready:
        msg = "ocr_not_configured: run `pip install -r requirements-ocr.lock` for real-image OCR extraction"
        if require_ocr:
            errors.append(msg)
        else:
            warnings.append(msg)

    return {
        "ok": not errors,
        "python": sys.version.split()[0],
        "core": {
            "jsonschema": has_jsonschema,
            "bundled_protocol_hash_ok": bundled_hash_ok,
        },
        "rules": {
            "handler_count": handler_count,
            "all_61_handlers": all_61_handlers,
            "sop_files": sop_count,
        },
        "config_adapters": adapter_slots,
        "ocr": {
            "ready": ocr_ready,
            "modules": ocr_modules,
        },
        "warnings": warnings,
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-ocr", action="store_true", help="Fail if requirements-ocr.lock modules are missing")
    parser.add_argument("--allow-missing-core", action="store_true", help="Do not fail if jsonschema is absent")
    args = parser.parse_args()
    report = check_environment(require_ocr=args.require_ocr, require_core=not args.allow_missing_core)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
