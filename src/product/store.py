"""Persistent SQLite and CLI-backed workspace store for O2 product workflows."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import mimetypes
import os
from pathlib import Path
import re
from runpy import run_path
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
from uuid import uuid4

from ..artifacts import OFFICIAL_LEDGER_COLUMNS, rule_config
from ..dependencies import analyze_config_impact, rule_capabilities


PROJECT_DIR = Path(__file__).resolve().parents[2]
BUNDLED_OFFICIAL_DIR = PROJECT_DIR / "src" / "official_protocol"
DEFAULT_PLUGINS_DIR = PROJECT_DIR / "plugins"
_MAX_LINE_BYTES = 512 * 1024
_MAX_FILE_BYTES = 64 * 1024 * 1024
_PLUGIN_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical_json_bytes(obj: object) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _rule_sort_key(rule_id: str, rule_version: str) -> tuple[int, str, str]:
    group = 0 if rule_id.startswith("B") else 1
    return (group, rule_id, rule_version)


def _check_not_symlink(target: Path, *, missing_ok: bool = False):
    try:
        info = target.lstat()
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    attrs = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError(f"Symbolic or redirected path is not accepted: {target}")
    return info


def _inspect_no_symlink(path: Path, *, missing_ok: bool = False, base: Path | None = None):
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


def _load_protocol_helpers(official_dir: Path | None):
    root = BUNDLED_OFFICIAL_DIR if official_dir is None else Path(official_dir).expanduser().resolve()
    tools_dir = (root / "02_协议与评分" / "校验工具").resolve()
    contracts = run_path(str(tools_dir / "contracts.py"))
    hashing = run_path(str(tools_dir / "artifact_hash.py"))
    return {
        "official_dir": root,
        "strict_loads": contracts["strict_loads"],
        "safe_relative": contracts["safe_relative"],
        "read_rows": contracts["read_rows"],
        "path_digest": hashing["path_digest"],
    }


def _short_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


class ProductError(ValueError):
    """Structured error carrying UI-friendly error feedback fields (P-UX-03)."""

    def __init__(self, message: str, *, code: str = "request_error", target: str = "",
                 status_code: int = 400, next_actions: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.target = target
        self.status_code = status_code
        self.next_actions = next_actions or []

    def to_payload(self) -> dict:
        return {
            "ok": False,
            "error": {
                "target": self.target or "请求参数",
                "code": self.code,
                "reason": str(self),
                "next_actions": self.next_actions,
            },
        }


class ProductStore:
    """Durable workspace store bridging the Web UI with official CLI & SQLite stores."""

    def __init__(
        self,
        workspace: Path | str,
        *,
        project_dir: Path | str = PROJECT_DIR,
        official_dir: Path | str | None = None,
        plugin_dir: Path | str | None = None,
    ):
        self.project_dir = Path(project_dir).expanduser().resolve()
        self.workspace = Path(workspace).expanduser().resolve()
        self.official_dir = Path(official_dir).expanduser().resolve() if official_dir else None
        self.source_plugin_dir = (
            Path(plugin_dir).expanduser().resolve() if plugin_dir else (self.project_dir / "plugins").resolve()
        )
        self._helpers = _load_protocol_helpers(self.official_dir)
        self._lock = threading.RLock()

        self.db_path = self.workspace / "product.sqlite3"
        self.builds_dir = self.workspace / "builds"
        self.build_inputs_dir = self.workspace / "build_inputs"
        self.build_exports_dir = self.workspace / "build_exports"
        self.versions_dir = self.workspace / "versions"
        self.audit_runs_dir = self.workspace / "audit_runs"
        self.evaluations_dir = self.workspace / "evaluations"
        self.plugins_dir = self.workspace / "plugins"

        for directory in (
            self.workspace,
            self.builds_dir,
            self.build_inputs_dir,
            self.build_exports_dir,
            self.versions_dir,
            self.audit_runs_dir,
            self.evaluations_dir,
            self.plugins_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

        self._init_db()
        self._sync_plugins()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS import_batches (
                    import_id TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    total_lines INTEGER NOT NULL,
                    valid_count INTEGER NOT NULL,
                    inserted_count INTEGER NOT NULL,
                    updated_count INTEGER NOT NULL,
                    unchanged_count INTEGER NOT NULL,
                    error_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rules (
                    rule_key TEXT PRIMARY KEY,
                    rule_id TEXT NOT NULL,
                    rule_version TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    rule_family_id TEXT NOT NULL DEFAULT '',
                    rule_family TEXT NOT NULL DEFAULT '',
                    rule_text TEXT NOT NULL,
                    rule_text_sha256 TEXT NOT NULL,
                    raw_json TEXT NOT NULL,
                    source_import_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS import_errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    import_id TEXT NOT NULL,
                    line_no INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    raw_excerpt TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS batch_sources (
                    batch_id TEXT PRIMARY KEY,
                    rules_path TEXT NOT NULL,
                    config_path TEXT NOT NULL,
                    source_label TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS build_runs (
                    run_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    batch_id TEXT,
                    rule_keys_json TEXT NOT NULL,
                    config_path TEXT NOT NULL,
                    config_sha256 TEXT NOT NULL,
                    export_dir TEXT NOT NULL,
                    artifact_root_sha256 TEXT,
                    process_pid INTEGER,
                    total INTEGER NOT NULL DEFAULT 0,
                    counts_json TEXT NOT NULL DEFAULT '{}',
                    import_errors_json TEXT NOT NULL DEFAULT '[]',
                    run_stats_json TEXT NOT NULL DEFAULT '{}',
                    complete INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    error_code TEXT,
                    error_detail TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS version_labels (
                    sha256 TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    rule_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_runs (
                    run_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    input_path TEXT NOT NULL,
                    input_root TEXT NOT NULL,
                    artifacts_path TEXT NOT NULL,
                    active_root_sha256 TEXT,
                    predictions_path TEXT NOT NULL,
                    trace_path TEXT NOT NULL,
                    process_pid INTEGER,
                    unit_count INTEGER NOT NULL DEFAULT 0,
                    prediction_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    error_detail TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS evaluations (
                    eval_id TEXT PRIMARY KEY,
                    run_id TEXT,
                    baseline_run_id TEXT,
                    inputs_path TEXT NOT NULL,
                    outputs_path TEXT NOT NULL,
                    baseline_outputs_path TEXT,
                    references_path TEXT NOT NULL,
                    repair_inputs_path TEXT,
                    plugins_json TEXT NOT NULL,
                    report_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plugin_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plugin_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _sync_plugins(self) -> None:
        if not self.source_plugin_dir.is_dir():
            return
        for entry in sorted(self.source_plugin_dir.iterdir()):
            if not entry.is_file() or entry.suffix not in (".json", ".py"):
                continue
            target = self.plugins_dir / entry.name
            if not target.exists():
                shutil.copy2(entry, target)

    def _run_cli(
        self,
        cli_args: list[str],
        *,
        timeout: float = 120.0,
        extra_env: dict[str, str] | None = None,
    ) -> dict:
        cmd = [sys.executable, "-B", str(self.project_dir / "app.py")]
        if self.official_dir is not None:
            cmd.extend(["--official-dir", str(self.official_dir)])
        cmd.extend(cli_args)
        env = dict(os.environ)
        if self.official_dir is not None:
            env["O2_OFFICIAL_DIR"] = str(self.official_dir)
        if extra_env:
            env.update(extra_env)
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.project_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        pid = proc.pid
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            return {"pid": pid, "returncode": -1, "stdout": stdout, "stderr": f"CLI timed out after {timeout}s\n{stderr}"}
        return {"pid": pid, "returncode": proc.returncode, "stdout": stdout, "stderr": stderr}

    def _resolve_default_config_path(self) -> Path:
        team_cfg = self.project_dir / "config" / "team.json"
        if team_cfg.is_file():
            return team_cfg
        fallback = self.build_inputs_dir / "default_mock_config.json"
        if not fallback.exists():
            fallback.write_bytes(_canonical_json_bytes({"mode": "mock"}))
        return fallback

    def _stage_config(self, config_path: str | None = None, config_json: object = None) -> tuple[Path, str]:
        if config_json is not None:
            if isinstance(config_json, str):
                raw = config_json.encode("utf-8")
            elif isinstance(config_json, dict):
                raw = _canonical_json_bytes(config_json)
            else:
                raise ProductError("config_json 必须是 JSON 对象或字符串", code="invalid_config", target="构建配置")
        elif config_path:
            source = Path(config_path).expanduser().resolve()
            if not source.is_file():
                raise ProductError(f"配置文件不存在: {source}", code="config_not_found", target=str(source))
            raw = source.read_bytes()
        else:
            source = self._resolve_default_config_path()
            raw = source.read_bytes()
        # Normalize valid JSON so identical configs hash identically; keep raw bytes if malformed so CLI reports exact error
        try:
            parsed = self._helpers["strict_loads"](raw.decode("utf-8"))
            if isinstance(parsed, dict):
                raw = _canonical_json_bytes(parsed)
        except Exception:
            pass
        digest = hashlib.sha256(raw).hexdigest()
        dest = self.build_inputs_dir / f"config_{digest[:16]}.json"
        if not dest.exists():
            dest.write_bytes(raw)
        return dest, digest

    def _stage_bytes(self, prefix: str, data: bytes, suffix: str = ".jsonl") -> tuple[Path, str]:
        digest = hashlib.sha256(data).hexdigest()
        dest = self.build_inputs_dir / f"{prefix}_{digest[:16]}{suffix}"
        if not dest.exists():
            dest.write_bytes(data)
        return dest, digest

    # ------------------------------------------------------------------
    # Overview (P-TASK-16 restart verification & dashboard bootstrap)
    # ------------------------------------------------------------------
    def get_overview(self) -> dict:
        rules_info = self.list_rules()
        builds_info = self.list_builds()
        runs_info = self.list_runs()
        evals_info = self.list_evaluations()
        versions_info = self.list_versions()
        plugins_info = self.list_plugins()
        official_hint = None
        env_official = os.environ.get("O2_OFFICIAL_DIR")
        if env_official:
            candidate = Path(env_official).expanduser() / "01_规则包" / "进阶规则60条.jsonl"
            if candidate.is_file():
                official_hint = str(candidate)
        return {
            "workspace": str(self.workspace),
            "default_config_path": str(self._resolve_default_config_path()),
            "official_rules_hint": official_hint,
            "counts": {
                "active_rules": rules_info["active_rule_count"],
                "unique_rule_ids": rules_info["unique_rule_ids_count"],
                "import_batches": len(rules_info["import_batches"]),
                "build_batches": len(builds_info["batches"]),
                "build_runs": len(builds_info["runs"]),
                "audit_runs": len(runs_info["runs"]),
                "evaluations": len(evals_info["evaluations"]),
                "versions": len(versions_info["versions"]),
                "plugins_total": len(plugins_info["plugins"]),
                "plugins_enabled": sum(1 for p in plugins_info["plugins"] if p["enabled"]),
            },
            "active_version_sha256": versions_info["active_sha256"],
            "persistence": {
                "rules_and_imports": {
                    "active_rule_keys": [r["rule_key"] for r in rules_info["rules"]],
                    "import_ids": [b["import_id"] for b in rules_info["import_batches"]],
                },
                "builds_and_jobs": {
                    "batch_ids": [b["batch_id"] for b in builds_info["batches"]],
                    "run_ids": [r["run_id"] for r in builds_info["runs"]],
                },
                "runs_and_evaluations": {
                    "run_ids": [r["run_id"] for r in runs_info["runs"]],
                    "eval_ids": [e["eval_id"] for e in evals_info["evaluations"]],
                },
                "versions": {
                    "active_sha256": versions_info["active_sha256"],
                    "version_sha256s": [v["sha256"] for v in versions_info["versions"]],
                    "history_ids": [h["id"] for h in versions_info["history"]],
                },
            },
        }

    # ------------------------------------------------------------------
    # P-TASK-01, P-TASK-02, P-TASK-03, P-TASK-08: Rules & Import
    # ------------------------------------------------------------------
    def import_rules(
        self,
        *,
        rules_path: str | None = None,
        rules_jsonl: str | None = None,
        source_name: str | None = None,
    ) -> dict:
        if rules_jsonl is not None:
            raw_text = rules_jsonl
            raw_bytes = raw_text.encode("utf-8")
            label = source_name or "uploaded_rules.jsonl"
        elif rules_path:
            path = Path(rules_path).expanduser().resolve()
            if not path.is_file():
                raise ProductError(
                    f"规则文件不存在: {path}",
                    code="rules_file_not_found",
                    target=str(path),
                    next_actions=[{"action": "retry_import", "label": "检查路径并重新导入"}],
                )
            info = path.stat()
            if info.st_size > _MAX_FILE_BYTES:
                raise ProductError("规则文件超过 64 MiB 上限", code="file_too_large", target=str(path))
            raw_bytes = path.read_bytes()
            try:
                raw_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ProductError(
                    f"规则文件不是合法 UTF-8: {exc}",
                    code="invalid_encoding",
                    target=str(path),
                    next_actions=[{"action": "retry_import", "label": "转换为 UTF-8 后重试"}],
                ) from exc
            label = source_name or path.name
        else:
            raise ProductError(
                "请提供 rules_path 或上传 JSONL 规则内容",
                code="missing_rules_input",
                target="规则导入",
                next_actions=[{"action": "focus_import", "label": "选择 JSONL 文件"}],
            )

        lines = raw_text.splitlines()
        non_empty_lines = [(idx, text) for idx, text in enumerate(lines, start=1) if text.strip()]
        if not non_empty_lines:
            raise ProductError(
                "规则 JSONL 不包含任何记录",
                code="empty_rules_file",
                target=label,
                next_actions=[{"action": "focus_import", "label": "重新选择非空规则文件"}],
            )

        strict_loads = self._helpers["strict_loads"]
        valid_records: list[tuple[int, str, str, dict, str]] = []
        errors: list[dict] = []
        seen_in_file: dict[str, int] = {}

        for line_no, text in non_empty_lines:
            excerpt = text[:180]
            if len(text.encode("utf-8")) > _MAX_LINE_BYTES:
                errors.append({"line": line_no, "code": "line_too_large", "detail": "单行超过 512 KiB", "raw_excerpt": excerpt})
                continue
            try:
                rule = strict_loads(text)
            except Exception as exc:
                errors.append({"line": line_no, "code": "invalid_json", "detail": str(exc), "raw_excerpt": excerpt})
                continue
            if not isinstance(rule, dict):
                errors.append({"line": line_no, "code": "invalid_rule", "detail": "每行必须是 JSON 对象", "raw_excerpt": excerpt})
                continue
            rule_id = rule.get("rule_id")
            version = rule.get("version")
            rule_text = rule.get("rule_text")
            if not isinstance(rule_id, str) or not rule_id.strip() or len(rule_id) > 256:
                errors.append({"line": line_no, "code": "missing_rule_id", "detail": "缺少非空 rule_id 字符串", "raw_excerpt": excerpt})
                continue
            if not isinstance(version, str) or not version.strip() or len(version) > 256:
                errors.append({"line": line_no, "code": "missing_version", "detail": "缺少非空 version 字符串", "raw_excerpt": excerpt})
                continue
            if not isinstance(rule_text, str) or not rule_text.strip():
                errors.append({"line": line_no, "code": "missing_rule_text", "detail": "缺少非空 rule_text 原文", "raw_excerpt": excerpt})
                continue

            rule_key = f"{rule_id}@{version}"
            if rule_key in seen_in_file:
                errors.append({
                    "line": line_no,
                    "code": "duplicate_in_file",
                    "detail": f"同文件重复规则 {rule_key}（首次出现在第 {seen_in_file[rule_key]} 行）",
                    "raw_excerpt": excerpt,
                })
                continue
            seen_in_file[rule_key] = line_no
            canonical_raw = json.dumps(rule, ensure_ascii=False, sort_keys=True, allow_nan=False)
            valid_records.append((line_no, rule_key, canonical_raw, rule, rule_text))

        import_id = _short_id("imp")
        source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        now = _utc_now()
        inserted = 0
        updated = 0
        unchanged = 0

        with self._lock, self._connect() as conn:
            for _, rule_key, canonical_raw, rule, rule_text in valid_records:
                text_sha = hashlib.sha256(rule_text.encode("utf-8")).hexdigest()
                existing = conn.execute(
                    "SELECT raw_json FROM rules WHERE rule_key=?", (rule_key,)
                ).fetchone()
                if existing is None:
                    inserted += 1
                elif existing["raw_json"] == canonical_raw:
                    unchanged += 1
                else:
                    updated += 1
                conn.execute(
                    """
                    INSERT INTO rules (
                        rule_key, rule_id, rule_version, title, rule_family_id, rule_family,
                        rule_text, rule_text_sha256, raw_json, source_import_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(rule_key) DO UPDATE SET
                        title=excluded.title,
                        rule_family_id=excluded.rule_family_id,
                        rule_family=excluded.rule_family,
                        rule_text=excluded.rule_text,
                        rule_text_sha256=excluded.rule_text_sha256,
                        raw_json=excluded.raw_json,
                        source_import_id=excluded.source_import_id,
                        updated_at=excluded.updated_at
                    """,
                    (
                        rule_key,
                        rule["rule_id"],
                        rule["version"],
                        str(rule.get("title") or ""),
                        str(rule.get("rule_family_id") or ""),
                        str(rule.get("rule_family") or ""),
                        rule_text,
                        text_sha,
                        canonical_raw,
                        import_id,
                        now,
                    ),
                )
            for err in errors:
                conn.execute(
                    "INSERT INTO import_errors(import_id, line_no, code, detail, raw_excerpt) VALUES (?,?,?,?,?)",
                    (import_id, err["line"], err["code"], err["detail"], err["raw_excerpt"]),
                )
            conn.execute(
                """
                INSERT INTO import_batches (
                    import_id, source_name, source_sha256, total_lines, valid_count,
                    inserted_count, updated_count, unchanged_count, error_count, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    import_id, label, source_sha256, len(non_empty_lines), len(valid_records),
                    inserted, updated, unchanged, len(errors), now,
                ),
            )
            active_count = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
            unique_ids = conn.execute("SELECT COUNT(DISTINCT rule_id) FROM rules").fetchone()[0]

        error_feedback = None
        if errors:
            lines_preview = ", ".join(f"第{e['line']}行({e['code']})" for e in errors[:5])
            if len(errors) > 5:
                lines_preview += f" 等共 {len(errors)} 行"
            error_feedback = {
                "scenario": "bad_rule_import",
                "target": f"规则导入批次 {import_id} ({label})",
                "code": "import_errors",
                "reason": f"发现 {len(errors)} 行异常：{lines_preview}；其余 {len(valid_records)} 条有效规则已保留，当前活动规则共 {active_count} 条。",
                "next_actions": [
                    {"action": "view_valid_rules", "label": f"查看合法规则 ({active_count} 条)"},
                    {"action": "retry_import", "label": "修正后重新导入"},
                    {"action": "build_valid_rules", "label": "仅构建当前合法规则"},
                ],
            }

        return {
            "ok": True,
            "import_id": import_id,
            "source_name": label,
            "source_sha256": source_sha256,
            "total_lines": len(non_empty_lines),
            "valid_count": len(valid_records),
            "inserted_count": inserted,
            "updated_count": updated,
            "unchanged_count": unchanged,
            "error_count": len(errors),
            "has_errors": bool(errors),
            "errors": errors,
            "active_rule_count": active_count,
            "unique_rule_ids_count": unique_ids,
            "error_feedback": error_feedback,
            "created_at": now,
        }

    def list_rules(self, *, query: str = "", version: str = "", family: str = "") -> dict:
        with self._connect() as conn:
            rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT rule_key, rule_id, rule_version, title, rule_family_id, rule_family, "
                    "rule_text, rule_text_sha256, source_import_id, updated_at FROM rules"
                ).fetchall()
            ]
            batches = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM import_batches ORDER BY created_at DESC LIMIT 20"
                ).fetchall()
            ]
            for batch in batches:
                batch["errors"] = [
                    {
                        "line": r["line_no"],
                        "code": r["code"],
                        "detail": r["detail"],
                        "raw_excerpt": r["raw_excerpt"],
                    }
                    for r in conn.execute(
                        "SELECT line_no, code, detail, raw_excerpt FROM import_errors WHERE import_id=? ORDER BY line_no, id",
                        (batch["import_id"],),
                    ).fetchall()
                ]

        rows.sort(key=lambda r: _rule_sort_key(r["rule_id"], r["rule_version"]))
        total_active = len(rows)
        unique_ids = len({r["rule_id"] for r in rows})
        q = query.strip().lower()
        if q:
            rows = [
                r for r in rows
                if q in r["rule_id"].lower()
                or q in r["title"].lower()
                or q in r["rule_text"].lower()
                or q in r["rule_family"].lower()
            ]
        if version.strip():
            rows = [r for r in rows if r["rule_version"] == version.strip()]
        if family.strip():
            rows = [r for r in rows if r["rule_family_id"] == family.strip() or r["rule_family"] == family.strip()]

        return {
            "active_rule_count": total_active,
            "unique_rule_ids_count": unique_ids,
            "filtered_count": len(rows),
            "rules": rows,
            "import_batches": batches,
        }

    def get_rule_detail(self, rule_id: str, rule_version: str) -> dict:
        rule_key = f"{rule_id}@{rule_version}"
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM rules WHERE rule_key=?", (rule_key,)).fetchone()
        if row is None:
            raise ProductError(f"未找到规则 {rule_key}", code="rule_not_found", target=rule_key, status_code=404)
        built_jobs = []
        builds_db = self.builds_dir / "builds.sqlite3"
        if builds_db.is_file():
            bconn = sqlite3.connect(builds_db, timeout=30)
            bconn.row_factory = sqlite3.Row
            try:
                built_jobs = [
                    dict(r)
                    for r in bconn.execute(
                        "SELECT job_id, rule_id, rule_version, status FROM jobs WHERE rule_id=? AND rule_version=?",
                        (rule_id, rule_version),
                    ).fetchall()
                ]
            finally:
                bconn.close()
        return {
            "rule_key": row["rule_key"],
            "rule_id": row["rule_id"],
            "rule_version": row["rule_version"],
            "title": row["title"],
            "rule_family_id": row["rule_family_id"],
            "rule_family": row["rule_family"],
            "rule_text": row["rule_text"],
            "rule_text_sha256": row["rule_text_sha256"],
            "raw": json.loads(row["raw_json"]),
            "source_import_id": row["source_import_id"],
            "updated_at": row["updated_at"],
            "built_jobs": built_jobs,
        }

    # ------------------------------------------------------------------
    # P-TASK-04, P-TASK-05, P-TASK-06, P-TASK-10, P-TASK-11: Builds
    # ------------------------------------------------------------------
    def _execute_batch_build_cli(
        self,
        *,
        mode: str,
        rules_file: Path,
        config_file: Path,
        config_sha256: str,
        rule_keys: list[str],
        source_label: str,
        limit: int | None = None,
        retry_failed: bool = False,
    ) -> dict:
        run_id = _short_id("bld")
        export_dir = self.build_exports_dir / run_id
        cli_args = [
            "batch-build",
            "--rules", str(rules_file),
            "--config", str(config_file),
            "--store", str(self.builds_dir),
            "--out", str(export_dir),
        ]
        if limit is not None:
            cli_args.extend(["--limit", str(int(limit))])
        if retry_failed:
            cli_args.append("--retry-failed")

        result = self._run_cli(cli_args)
        report_path = export_dir / "batch_report.json"
        now = _utc_now()
        report = None
        if report_path.is_file():
            report = json.loads(report_path.read_text(encoding="utf-8"))

        if report is None:
            err_detail = (result["stderr"] or result["stdout"] or "batch-build failed").strip()
            err_code = "worker_busy" if "worker is already running" in err_detail else "build_failed"
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO build_runs (
                        run_id, mode, batch_id, rule_keys_json, config_path, config_sha256,
                        export_dir, artifact_root_sha256, process_pid, total, counts_json,
                        import_errors_json, run_stats_json, complete, status, error_code, error_detail, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        run_id, mode, None, json.dumps(rule_keys, ensure_ascii=False), str(config_file),
                        config_sha256, str(export_dir), None, result["pid"], 0, "{}", "[]", "{}",
                        0, "error", err_code, err_detail, now,
                    ),
                )
            return {
                "ok": False,
                "run_id": run_id,
                "mode": mode,
                "batch_id": None,
                "process_pid": result["pid"],
                "status": "error",
                "error_code": err_code,
                "error_detail": err_detail,
                "complete": False,
                "total": 0,
                "counts": {},
                "import_errors": [],
                "jobs": [],
                "export_dir": str(export_dir),
                "artifact_root_sha256": None,
                "error_feedback": {
                    "scenario": "build_failure",
                    "target": f"构建任务 {run_id} ({source_label})",
                    "code": err_code,
                    "reason": err_detail,
                    "next_actions": [
                        {"action": "check_config", "label": "检查构建配置与规则文件"},
                        {"action": "retry_build", "label": "修正后重新构建"},
                    ],
                },
                "created_at": now,
            }

        # Read summary run stats from stdout JSON
        run_stats = {}
        stdout_text = result["stdout"].strip()
        if stdout_text:
            try:
                parsed_stdout = json.loads(stdout_text.splitlines()[-1])
                run_stats = parsed_stdout.get("run", {})
            except Exception:
                run_stats = {}

        batch_id = report["batch_id"]
        counts = report.get("counts", {})
        import_errors = report.get("import_errors", [])
        complete = bool(report.get("complete"))
        manifest_path = export_dir / "artifact_manifest.json"
        artifact_root_sha256 = None
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("entries"):
                artifact_root_sha256 = self._helpers["path_digest"](export_dir)

        has_job_errors = counts.get("error", 0) > 0
        if complete:
            status = "completed"
            error_code = None
            error_detail = None
        elif has_job_errors:
            status = "error"
            error_code = "build_failed"
            failed_ids = [f"{j['rule_id']}@{j['rule_version']}" for j in report.get("jobs", []) if j["status"] == "error"]
            error_detail = f"{len(failed_ids)} 条规则构建失败: {', '.join(failed_ids[:5])}"
        elif import_errors:
            status = "partial_error"
            error_code = "import_errors"
            error_detail = f"{len(import_errors)} 行规则导入异常，已构建 {counts.get('completed', 0)} 条合法规则"
        else:
            status = "checkpointed"
            error_code = None
            error_detail = None

        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO batch_sources(batch_id, rules_path, config_path, source_label, created_at) VALUES (?,?,?,?,?)",
                (batch_id, str(rules_file), str(config_file), source_label, now),
            )
            conn.execute(
                """
                INSERT INTO build_runs (
                    run_id, mode, batch_id, rule_keys_json, config_path, config_sha256,
                    export_dir, artifact_root_sha256, process_pid, total, counts_json,
                    import_errors_json, run_stats_json, complete, status, error_code, error_detail, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id, mode, batch_id, json.dumps(rule_keys, ensure_ascii=False), str(config_file),
                    config_sha256, str(export_dir), artifact_root_sha256, result["pid"],
                    report["total"], json.dumps(counts, ensure_ascii=False),
                    json.dumps(import_errors, ensure_ascii=False), json.dumps(run_stats, ensure_ascii=False),
                    int(complete), status, error_code, error_detail, now,
                ),
            )

        error_feedback = None
        if has_job_errors or import_errors:
            error_feedback = {
                "scenario": "build_failure",
                "target": f"构建批次 {batch_id[:12]} ({source_label})",
                "code": error_code or "build_failed",
                "reason": error_detail or "存在构建失败或异常导入记录",
                "failed_job_count": counts.get("error", 0),
                "import_error_count": len(import_errors),
                "next_actions": [
                    {"action": "filter_failures", "label": "查看失败与异常明细", "batch_id": batch_id},
                    {"action": "retry_failed", "label": "重试失败任务（幂等）", "batch_id": batch_id},
                ],
            }

        return {
            "ok": True,
            "run_id": run_id,
            "mode": mode,
            "batch_id": batch_id,
            "process_pid": result["pid"],
            "status": status,
            "complete": complete,
            "total": report["total"],
            "counts": counts,
            "run": run_stats,
            "import_errors": import_errors,
            "jobs": report.get("jobs", []),
            "export_dir": str(export_dir),
            "artifact_root_sha256": artifact_root_sha256,
            "error_code": error_code,
            "error_detail": error_detail,
            "error_feedback": error_feedback,
            "created_at": now,
        }

    def build_single_rule(
        self,
        *,
        rule_id: str,
        rule_version: str,
        config_path: str | None = None,
        config_json: object = None,
        auto_register: bool = False,
    ) -> dict:
        rule_key = f"{rule_id}@{rule_version}"
        with self._connect() as conn:
            row = conn.execute("SELECT raw_json FROM rules WHERE rule_key=?", (rule_key,)).fetchone()
        if row is None:
            raise ProductError(
                f"规则库中不存在 {rule_key}，请先导入规则",
                code="rule_not_found",
                target=rule_key,
                status_code=404,
                next_actions=[{"action": "focus_import", "label": "前往导入规则"}],
            )
        rule_obj = json.loads(row["raw_json"])
        rules_file, _ = self._stage_bytes("single", _canonical_json_bytes(rule_obj))
        config_file, config_sha = self._stage_config(config_path=config_path, config_json=config_json)
        res = self._execute_batch_build_cli(
            mode="single",
            rules_file=rules_file,
            config_file=config_file,
            config_sha256=config_sha,
            rule_keys=[rule_key],
            source_label=f"单条构建 {rule_key}",
        )
        job = res["jobs"][0] if res.get("jobs") else None
        res["rule_key"] = rule_key
        res["job_id"] = job["job_id"] if job else None
        res["attempt_id"] = job["attempts"][-1]["attempt_id"] if job and job.get("attempts") else None
        res["artifact_version"] = f"sha256-{job['job_id']}" if job and job.get("status") == "completed" else None
        res["artifact_sha256"] = job["job_id"] if job and job.get("status") == "completed" else None
        if auto_register and res.get("artifact_root_sha256"):
            res["registered_version"] = self.register_version(
                artifacts_path=res["export_dir"],
                label=f"单条构建 {rule_key}",
            )
        return res

    def build_batch(
        self,
        *,
        source: str = "registry",
        rules_path: str | None = None,
        rules_jsonl: str | None = None,
        config_path: str | None = None,
        config_json: object = None,
        limit: int | None = None,
        retry_failed: bool = False,
        rule_keys: list[str] | None = None,
        auto_register: bool = False,
        label: str | None = None,
    ) -> dict:
        if limit is not None and (not isinstance(limit, int) or limit < 1):
            raise ProductError("limit 必须是正整数", code="invalid_limit", target="批量构建")

        selected_keys: list[str] = []
        if rules_jsonl is not None:
            raw_bytes = rules_jsonl.encode("utf-8")
            rules_file, _ = self._stage_bytes("raw_batch", raw_bytes)
            source_label = label or "上传 JSONL 批量构建"
        elif rules_path:
            src_path = Path(rules_path).expanduser().resolve()
            if not src_path.is_file():
                raise ProductError(f"规则文件不存在: {src_path}", code="rules_file_not_found", target=str(src_path))
            rules_file, _ = self._stage_bytes("raw_batch", src_path.read_bytes())
            source_label = label or f"文件批量构建 ({src_path.name})"
        else:
            with self._connect() as conn:
                rows = [
                    dict(r)
                    for r in conn.execute("SELECT rule_key, rule_id, rule_version, raw_json FROM rules").fetchall()
                ]
            if rule_keys:
                allowed = set(rule_keys)
                rows = [r for r in rows if r["rule_key"] in allowed]
            if not rows:
                raise ProductError(
                    "当前规则库为空，请先导入规则再执行批量构建",
                    code="empty_rule_registry",
                    target="规则库",
                    next_actions=[{"action": "focus_import", "label": "先导入规则"}],
                )
            rows.sort(key=lambda r: _rule_sort_key(r["rule_id"], r["rule_version"]))
            selected_keys = [r["rule_key"] for r in rows]
            canonical_lines = "".join(
                json.dumps(json.loads(r["raw_json"]), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
                for r in rows
            ).encode("utf-8")
            rules_file, _ = self._stage_bytes("registry_batch", canonical_lines)
            source_label = label or f"规则库批量构建 ({len(rows)} 条)"

        config_file, config_sha = self._stage_config(config_path=config_path, config_json=config_json)
        res = self._execute_batch_build_cli(
            mode="batch",
            rules_file=rules_file,
            config_file=config_file,
            config_sha256=config_sha,
            rule_keys=selected_keys,
            source_label=source_label,
            limit=limit,
            retry_failed=retry_failed,
        )
        if auto_register and res.get("artifact_root_sha256"):
            res["registered_version"] = self.register_version(
                artifacts_path=res["export_dir"],
                label=label or f"批量构建 {res['batch_id'][:8]}",
            )
        return res

    def _read_live_batch(self, batch_id: str) -> dict:
        builds_db = self.builds_dir / "builds.sqlite3"
        if not builds_db.is_file():
            raise ProductError("构建存储尚未初始化", code="build_store_missing", target=batch_id, status_code=404)
        conn = sqlite3.connect(builds_db, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            batch_row = conn.execute("SELECT * FROM batches WHERE batch_id=?", (batch_id,)).fetchone()
            if batch_row is None:
                raise ProductError(f"未找到构建批次 {batch_id}", code="batch_not_found", target=batch_id, status_code=404)
            jobs = [
                dict(row)
                for row in conn.execute(
                    "SELECT line, job_id, rule_id, rule_version, status "
                    "FROM batch_jobs JOIN jobs USING(job_id) WHERE batch_id=? ORDER BY line",
                    (batch_id,),
                ).fetchall()
            ]
            for job in jobs:
                attempts = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT attempt_id, status, code, detail, operation, started_at, finished_at, latency_ms "
                        "FROM attempts WHERE job_id=? ORDER BY started_at, rowid",
                        (job["job_id"],),
                    ).fetchall()
                ]
                job["attempts"] = attempts
                job["attempt_count"] = len(attempts)
                last = attempts[-1] if attempts else None
                job["error_code"] = last["code"] if last else None
                job["error_detail"] = last["detail"] if last else None
                job["artifact_version"] = f"sha256-{job['job_id']}" if job["status"] == "completed" else None
            import_errors = [
                dict(row)
                for row in conn.execute(
                    "SELECT line, code, detail FROM import_errors WHERE batch_id=? ORDER BY line",
                    (batch_id,),
                ).fetchall()
            ]
        finally:
            conn.close()

        counts = dict(Counter(j["status"] for j in jobs))
        interrupted_attempts = sum(
            1 for j in jobs for a in j["attempts"] if a["status"] == "interrupted"
        )
        running_attempts = sum(
            1 for j in jobs for a in j["attempts"] if a["status"] == "running"
        )
        complete = bool(jobs) and not import_errors and all(j["status"] == "completed" for j in jobs)
        needs_resume = counts.get("pending", 0) > 0 or counts.get("running", 0) > 0
        failed_jobs = [j for j in jobs if j["status"] == "error"]
        return {
            "batch_id": batch_id,
            "source_sha256": batch_row["source_sha256"],
            "config_sha256": batch_row["config_sha256"],
            "total": len(jobs),
            "counts": {
                "completed": counts.get("completed", 0),
                "pending": counts.get("pending", 0),
                "running": counts.get("running", 0),
                "error": counts.get("error", 0),
            },
            "complete": complete,
            "jobs": jobs,
            "import_errors": import_errors,
            "failure_summary": {
                "failed_job_count": len(failed_jobs),
                "import_error_count": len(import_errors),
                "total_failures": len(failed_jobs) + len(import_errors),
                "failed_jobs": failed_jobs,
                "import_errors": import_errors,
            },
            "recovery": {
                "needs_resume": needs_resume,
                "has_interrupted_attempts": interrupted_attempts > 0 or running_attempts > 0,
                "interrupted_attempts": interrupted_attempts,
                "running_attempts": running_attempts,
                "pending_count": counts.get("pending", 0),
                "completed_count": counts.get("completed", 0),
                "error_count": counts.get("error", 0),
            },
        }

    def list_builds(self) -> dict:
        with self._connect() as conn:
            runs = [
                {
                    "run_id": r["run_id"],
                    "mode": r["mode"],
                    "batch_id": r["batch_id"],
                    "rule_keys": json.loads(r["rule_keys_json"]),
                    "config_path": r["config_path"],
                    "config_sha256": r["config_sha256"],
                    "export_dir": r["export_dir"],
                    "artifact_root_sha256": r["artifact_root_sha256"],
                    "process_pid": r["process_pid"],
                    "total": r["total"],
                    "counts": json.loads(r["counts_json"]),
                    "import_errors": json.loads(r["import_errors_json"]),
                    "run": json.loads(r["run_stats_json"]),
                    "complete": bool(r["complete"]),
                    "status": r["status"],
                    "error_code": r["error_code"],
                    "error_detail": r["error_detail"],
                    "created_at": r["created_at"],
                }
                for r in conn.execute("SELECT * FROM build_runs ORDER BY created_at DESC").fetchall()
            ]
            sources = {
                r["batch_id"]: dict(r)
                for r in conn.execute("SELECT * FROM batch_sources ORDER BY created_at DESC").fetchall()
            }

        batches = []
        builds_db = self.builds_dir / "builds.sqlite3"
        if builds_db.is_file():
            bconn = sqlite3.connect(builds_db, timeout=30)
            bconn.row_factory = sqlite3.Row
            try:
                batch_ids = [r["batch_id"] for r in bconn.execute("SELECT batch_id FROM batches").fetchall()]
            finally:
                bconn.close()
            for bid in batch_ids:
                live = self._read_live_batch(bid)
                src = sources.get(bid, {})
                related_runs = [r for r in runs if r["batch_id"] == bid]
                latest_export = next((r for r in related_runs if r["artifact_root_sha256"]), related_runs[0] if related_runs else None)
                batches.append({
                    "batch_id": bid,
                    "source_label": src.get("source_label") or f"批次 {bid[:12]}",
                    "total": live["total"],
                    "counts": live["counts"],
                    "complete": live["complete"],
                    "import_error_count": len(live["import_errors"]),
                    "failure_count": live["failure_summary"]["total_failures"],
                    "recovery": live["recovery"],
                    "latest_run_id": latest_export["run_id"] if latest_export else None,
                    "latest_export_dir": latest_export["export_dir"] if latest_export else None,
                    "latest_artifact_root_sha256": latest_export["artifact_root_sha256"] if latest_export else None,
                    "created_at": src.get("created_at") or (related_runs[-1]["created_at"] if related_runs else ""),
                })
            batches.sort(key=lambda b: b["created_at"], reverse=True)

        return {"batches": batches, "runs": runs}

    def get_batch_detail(self, batch_id: str, *, status_filter: str | None = None) -> dict:
        live = self._read_live_batch(batch_id)
        with self._connect() as conn:
            src = conn.execute("SELECT * FROM batch_sources WHERE batch_id=?", (batch_id,)).fetchone()
            runs = [
                {
                    "run_id": r["run_id"],
                    "mode": r["mode"],
                    "export_dir": r["export_dir"],
                    "artifact_root_sha256": r["artifact_root_sha256"],
                    "process_pid": r["process_pid"],
                    "counts": json.loads(r["counts_json"]),
                    "run": json.loads(r["run_stats_json"]),
                    "complete": bool(r["complete"]),
                    "status": r["status"],
                    "error_code": r["error_code"],
                    "error_detail": r["error_detail"],
                    "created_at": r["created_at"],
                }
                for r in conn.execute(
                    "SELECT * FROM build_runs WHERE batch_id=? ORDER BY created_at DESC", (batch_id,)
                ).fetchall()
            ]

        jobs = live["jobs"]
        if status_filter and status_filter != "all":
            if status_filter not in ("pending", "running", "completed", "error"):
                raise ProductError(f"非法状态筛选: {status_filter}", code="invalid_status_filter", target="构建状态")
            jobs = [j for j in jobs if j["status"] == status_filter]

        error_feedback = None
        if live["failure_summary"]["total_failures"] > 0:
            error_feedback = {
                "scenario": "build_failure",
                "target": f"构建批次 {batch_id[:12]}",
                "code": "build_failures_present",
                "reason": (
                    f"失败构建任务 {live['failure_summary']['failed_job_count']} 条，"
                    f"异常导入记录 {live['failure_summary']['import_error_count']} 条。"
                ),
                "next_actions": [
                    {"action": "retry_failed", "label": "重试失败任务（幂等）", "batch_id": batch_id},
                    {"action": "resume_batch", "label": "续跑未完成任务", "batch_id": batch_id},
                ],
            }

        return {
            **live,
            "source_label": src["source_label"] if src else f"批次 {batch_id[:12]}",
            "status_filter": status_filter or "all",
            "jobs": jobs,
            "runs": runs,
            "error_feedback": error_feedback,
        }

    def _require_batch_source(self, batch_id: str) -> tuple[Path, Path, str, str]:
        with self._connect() as conn:
            src = conn.execute("SELECT * FROM batch_sources WHERE batch_id=?", (batch_id,)).fetchone()
        if src is None:
            raise ProductError(
                f"找不到批次 {batch_id} 的源规则与配置记录，无法续跑或重试",
                code="batch_source_not_found",
                target=batch_id,
                status_code=404,
            )
        rules_file = Path(src["rules_path"])
        config_file = Path(src["config_path"])
        if not rules_file.is_file() or not config_file.is_file():
            raise ProductError(
                f"批次 {batch_id} 对应的源规则或配置文件已丢失",
                code="batch_source_missing_files",
                target=batch_id,
                status_code=404,
            )
        config_sha = hashlib.sha256(config_file.read_bytes()).hexdigest()
        return rules_file, config_file, config_sha, src["source_label"]

    def resume_batch(self, batch_id: str, *, limit: int | None = None) -> dict:
        pre = self._read_live_batch(batch_id)
        rules_file, config_file, config_sha, source_label = self._require_batch_source(batch_id)
        pre_completed_ids = [j["job_id"] for j in pre["jobs"] if j["status"] == "completed"]
        pre_running_attempts = pre["recovery"]["running_attempts"]
        res = self._execute_batch_build_cli(
            mode="resume",
            rules_file=rules_file,
            config_file=config_file,
            config_sha256=config_sha,
            rule_keys=[],
            source_label=f"续跑恢复 {source_label}",
            limit=limit,
            retry_failed=False,
        )
        post = self._read_live_batch(batch_id)
        post_completed_ids = {j["job_id"] for j in post["jobs"] if j["status"] == "completed"}
        res["recovery"] = {
            "pre_counts": pre["counts"],
            "post_counts": post["counts"],
            "interrupted_recovered": pre_running_attempts,
            "preserved_completed": sum(1 for jid in pre_completed_ids if jid in post_completed_ids),
            "reused": res.get("run", {}).get("reused", 0),
            "attempted": res.get("run", {}).get("attempted", 0),
            "needs_resume": post["recovery"]["needs_resume"],
        }
        return res

    def retry_batch(self, batch_id: str) -> dict:
        pre = self._read_live_batch(batch_id)
        rules_file, config_file, config_sha, source_label = self._require_batch_source(batch_id)
        res = self._execute_batch_build_cli(
            mode="retry",
            rules_file=rules_file,
            config_file=config_file,
            config_sha256=config_sha,
            rule_keys=[],
            source_label=f"失败重试 {source_label}",
            retry_failed=True,
        )
        res["pre_error_count"] = pre["counts"]["error"]
        return res

    # ------------------------------------------------------------------
    # P-TASK-13, P-TASK-14: Version Snapshots, Activation & Rollback
    # ------------------------------------------------------------------
    def _inspect_manifest_summary(self, artifact_dir: Path) -> dict:
        manifest_path = artifact_dir / "artifact_manifest.json"
        if not manifest_path.is_file():
            return {"rule_count": 0, "rules": [], "iteration_report": None}
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest.get("entries", [])
        rules = [f"{e['rule_id']}@{e['rule_version']}" for e in entries]
        iter_report = None
        iter_path = artifact_dir / "iteration_report.json"
        if iter_path.is_file():
            try:
                iter_report = json.loads(iter_path.read_text(encoding="utf-8"))
            except Exception:
                iter_report = None
        return {"rule_count": len(entries), "rules": rules, "iteration_report": iter_report}

    def register_version(
        self,
        *,
        artifacts_path: str | None = None,
        build_run_id: str | None = None,
        label: str | None = None,
    ) -> dict:
        resolved_path = None
        if build_run_id:
            with self._connect() as conn:
                row = conn.execute("SELECT export_dir, mode, batch_id FROM build_runs WHERE run_id=?", (build_run_id,)).fetchone()
            if row is None:
                raise ProductError(f"未找到构建记录 {build_run_id}", code="build_run_not_found", target=build_run_id, status_code=404)
            resolved_path = Path(row["export_dir"]).expanduser().resolve()
            if not label:
                label = f"{row['mode']}:{build_run_id}"
        elif artifacts_path:
            resolved_path = Path(artifacts_path).expanduser().resolve()
            if not label:
                label = resolved_path.name
        else:
            raise ProductError("请提供 artifacts_path 或 build_run_id", code="missing_artifacts_path", target="版本注册")

        if not resolved_path.is_dir():
            raise ProductError(f"产物目录不存在: {resolved_path}", code="artifacts_not_found", target=str(resolved_path))

        result = self._run_cli(["version", "--store", str(self.versions_dir), "register", "--artifacts", str(resolved_path)])
        if result["returncode"] != 0:
            raise ProductError(
                (result["stderr"] or result["stdout"] or "注册产物快照失败").strip(),
                code="version_register_failed",
                target=str(resolved_path),
            )
        payload = json.loads(result["stdout"])
        sha256 = payload["sha256"]
        summary = self._inspect_manifest_summary(Path(payload["artifacts"]))
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO version_labels(sha256, label, source_path, rule_count, created_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET
                    label=CASE WHEN excluded.label != '' THEN excluded.label ELSE version_labels.label END,
                    rule_count=excluded.rule_count
                """,
                (sha256, label or sha256[:12], str(resolved_path), summary["rule_count"], now),
            )
        return {
            "ok": True,
            "sha256": sha256,
            "artifacts": payload["artifacts"],
            "label": label or sha256[:12],
            "rule_count": summary["rule_count"],
            "rules": summary["rules"],
            "created_at": now,
        }

    def list_versions(self) -> dict:
        if not (self.versions_dir / "versions.sqlite3").is_file():
            return {"active_sha256": None, "versions": [], "history": []}
        result = self._run_cli(["version", "--store", str(self.versions_dir), "list"])
        if result["returncode"] != 0:
            raise ProductError(
                (result["stderr"] or "读取版本库失败").strip(),
                code="version_list_failed",
                target="版本库",
                status_code=500,
            )
        raw = json.loads(result["stdout"])
        active_sha = raw.get("active_sha256")
        with self._connect() as conn:
            labels = {
                r["sha256"]: dict(r)
                for r in conn.execute("SELECT * FROM version_labels").fetchall()
            }
        versions = []
        for sha in raw.get("versions", []):
            snapshot_dir = self.versions_dir / "artifacts" / sha
            summary = self._inspect_manifest_summary(snapshot_dir)
            meta = labels.get(sha, {})
            versions.append({
                "sha256": sha,
                "is_active": sha == active_sha,
                "label": meta.get("label") or sha[:12],
                "source_path": meta.get("source_path") or str(snapshot_dir),
                "artifacts": str(snapshot_dir),
                "rule_count": summary["rule_count"],
                "rules": summary["rules"],
                "iteration_report": summary["iteration_report"],
                "created_at": meta.get("created_at") or "",
            })
        versions.sort(key=lambda v: (not v["is_active"], v["created_at"]), reverse=False)
        return {
            "active_sha256": active_sha,
            "versions": versions,
            "history": raw.get("history", []),
        }

    def _switch_version(self, action: str, sha256: str, expected_active: str | None = None) -> dict:
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
            raise ProductError("sha256 必须是 64 位小写十六进制产物根哈希", code="invalid_sha256", target="版本切换")
        cli_args = ["version", "--store", str(self.versions_dir), action, "--sha256", sha256]
        if expected_active is not None:
            cli_args.extend(["--expected-active", expected_active])
        result = self._run_cli(cli_args)
        if result["returncode"] != 0:
            raise ProductError(
                (result["stderr"] or result["stdout"] or f"版本 {action} 失败").strip(),
                code=f"version_{action}_failed",
                target=sha256[:16],
                next_actions=[{"action": "refresh_versions", "label": "刷新当前活动版本后重试"}],
            )
        payload = json.loads(result["stdout"])
        listing = self.list_versions()
        return {
            "ok": True,
            "action": action,
            "active_sha256": payload["active_sha256"],
            "previous_sha256": payload["previous_sha256"],
            "artifacts": payload["artifacts"],
            "history": listing["history"],
        }

    def activate_version(self, sha256: str, expected_active: str | None = None) -> dict:
        return self._switch_version("activate", sha256, expected_active=expected_active)

    def rollback_version(self, sha256: str, expected_active: str | None = None) -> dict:
        return self._switch_version("rollback", sha256, expected_active=expected_active)

    # ------------------------------------------------------------------
    # P-TASK-07, P-TASK-08, P-TASK-12, P-UX-02: Audit Runs & Evidence
    # ------------------------------------------------------------------
    def _resolve_active_or_explicit_artifacts(self, artifacts_path: str | None) -> tuple[Path, Path, str | None]:
        if artifacts_path:
            target = Path(artifacts_path).expanduser().resolve()
            if (target / "artifact_manifest.json").is_file():
                return target, target, self._helpers["path_digest"](target)
            if (target / "versions.sqlite3").is_file():
                listing = self._run_cli(["version", "--store", str(target), "list"])
                if listing["returncode"] != 0:
                    raise ProductError("无法读取指定版本库", code="version_store_error", target=str(target))
                active_sha = json.loads(listing["stdout"]).get("active_sha256")
                if not active_sha:
                    raise ProductError("指定版本库尚未激活任何版本", code="no_active_version", target=str(target))
                return target, (target / "artifacts" / active_sha), active_sha
            raise ProductError(f"产物目录无效（缺少 artifact_manifest.json）: {target}", code="invalid_artifacts", target=str(target))

        listing = self.list_versions()
        active_sha = listing.get("active_sha256")
        if not active_sha:
            raise ProductError(
                "版本库尚未激活任何版本，请先注册并激活产物版本，或手动指定 artifacts_path",
                code="no_active_version",
                target="活动版本",
                next_actions=[{"action": "goto_versions", "label": "前往版本管理激活版本"}],
            )
        return self.versions_dir, (self.versions_dir / "artifacts" / active_sha), active_sha

    def run_infer(
        self,
        *,
        input_path: str,
        artifacts_path: str | None = None,
        label: str | None = None,
    ) -> dict:
        inp = Path(input_path).expanduser().resolve()
        if not inp.is_file():
            raise ProductError(f"审核输入文件不存在: {inp}", code="input_not_found", target=str(inp))
        cli_artifacts, resolved_dir, root_sha = self._resolve_active_or_explicit_artifacts(artifacts_path)

        run_id = _short_id("run")
        run_dir = self.audit_runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        out_path = run_dir / "predictions.jsonl"
        trace_path = run_dir / "predictions.jsonl.trace.jsonl"

        result = self._run_cli([
            "infer",
            "--input", str(inp),
            "--artifacts", str(cli_artifacts),
            "--out", str(out_path),
        ])
        now = _utc_now()
        if not out_path.is_file():
            err_detail = (result["stderr"] or result["stdout"] or "infer failed").strip()
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO audit_runs (
                        run_id, label, input_path, input_root, artifacts_path, active_root_sha256,
                        predictions_path, trace_path, process_pid, unit_count, prediction_count,
                        error_count, status, error_detail, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        run_id, label or f"审核运行 {run_id}", str(inp), str(inp.parent),
                        str(resolved_dir), root_sha, str(out_path), str(trace_path),
                        result["pid"], 0, 0, 0, "error", err_detail, now,
                    ),
                )
            raise ProductError(err_detail, code="infer_failed", target=run_id)

        summary = {}
        if result["stdout"].strip():
            try:
                summary = json.loads(result["stdout"].strip().splitlines()[-1])
            except Exception:
                summary = {}
        unit_count = int(summary.get("units", 0))
        prediction_count = int(summary.get("predictions", 0))
        error_count = int(summary.get("execution_errors", 0))
        status = "completed" if result["returncode"] == 0 and error_count == 0 else "completed_with_errors"
        err_detail = result["stderr"].strip() or None

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_runs (
                    run_id, label, input_path, input_root, artifacts_path, active_root_sha256,
                    predictions_path, trace_path, process_pid, unit_count, prediction_count,
                    error_count, status, error_detail, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id, label or f"审核运行 ({root_sha[:8] if root_sha else run_id})",
                    str(inp), str(inp.parent), str(resolved_dir), root_sha,
                    str(out_path), str(trace_path), result["pid"],
                    unit_count, prediction_count, error_count, status, err_detail, now,
                ),
            )

        return {
            "ok": True,
            "run_id": run_id,
            "label": label or f"审核运行 ({root_sha[:8] if root_sha else run_id})",
            "input_path": str(inp),
            "artifacts_path": str(resolved_dir),
            "active_root_sha256": root_sha,
            "predictions_path": str(out_path),
            "trace_path": str(trace_path),
            "process_pid": result["pid"],
            "unit_count": unit_count,
            "prediction_count": prediction_count,
            "error_count": error_count,
            "status": status,
            "error_detail": err_detail,
            "created_at": now,
        }

    def import_run(
        self,
        *,
        input_path: str,
        predictions_path: str,
        trace_path: str | None = None,
        artifacts_path: str | None = None,
        label: str | None = None,
    ) -> dict:
        inp = Path(input_path).expanduser().resolve()
        pred = Path(predictions_path).expanduser().resolve()
        if not inp.is_file():
            raise ProductError(f"输入文件不存在: {inp}", code="input_not_found", target=str(inp))
        if not pred.is_file():
            raise ProductError(f"预测文件不存在: {pred}", code="predictions_not_found", target=str(pred))

        inputs = self._helpers["read_rows"](inp, missing_ok=False)
        preds = self._helpers["read_rows"](pred, missing_ok=False)
        trace = Path(trace_path).expanduser().resolve() if trace_path else pred.with_name(pred.name + ".trace.jsonl")
        art_dir = ""
        root_sha = None
        if artifacts_path:
            art_candidate = Path(artifacts_path).expanduser().resolve()
            if (art_candidate / "artifact_manifest.json").is_file():
                art_dir = str(art_candidate)
                root_sha = self._helpers["path_digest"](art_candidate)

        run_id = _short_id("run")
        run_dir = self.audit_runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        stored_pred = run_dir / "predictions.jsonl"
        shutil.copy2(pred, stored_pred)
        stored_trace = run_dir / "predictions.jsonl.trace.jsonl"
        if trace.is_file():
            shutil.copy2(trace, stored_trace)
        else:
            stored_trace.write_text("", encoding="utf-8")

        error_count = sum(1 for p in preds if isinstance(p, dict) and p.get("execution_status") == "error")
        now = _utc_now()
        run_label = label or f"导入结果 ({pred.name})"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_runs (
                    run_id, label, input_path, input_root, artifacts_path, active_root_sha256,
                    predictions_path, trace_path, process_pid, unit_count, prediction_count,
                    error_count, status, error_detail, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id, run_label, str(inp), str(inp.parent), art_dir, root_sha,
                    str(stored_pred), str(stored_trace), None,
                    len(inputs), len(preds), error_count, "imported", None, now,
                ),
            )
        return {
            "ok": True,
            "run_id": run_id,
            "label": run_label,
            "input_path": str(inp),
            "artifacts_path": art_dir,
            "active_root_sha256": root_sha,
            "predictions_path": str(stored_pred),
            "trace_path": str(stored_trace),
            "unit_count": len(inputs),
            "prediction_count": len(preds),
            "error_count": error_count,
            "status": "imported",
            "created_at": now,
        }

    def list_runs(self) -> dict:
        with self._connect() as conn:
            runs = [
                dict(r)
                for r in conn.execute("SELECT * FROM audit_runs ORDER BY created_at DESC").fetchall()
            ]
        return {"runs": runs}

    def _get_run_row(self, run_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM audit_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ProductError(f"未找到审核运行 {run_id}", code="run_not_found", target=run_id, status_code=404)
        return dict(row)

    def _load_run_records(self, run_row: dict) -> tuple[list[dict], list[dict], dict[str, dict]]:
        read_rows = self._helpers["read_rows"]
        inputs = read_rows(Path(run_row["input_path"]), missing_ok=False)
        preds = read_rows(Path(run_row["predictions_path"]), missing_ok=True)
        traces_list = read_rows(Path(run_row["trace_path"]), missing_ok=True)
        traces = {}
        for row in traces_list:
            if isinstance(row, dict) and isinstance(row.get("audit_unit_id"), str):
                traces[row["audit_unit_id"]] = row
        return inputs, preds, traces

    def _resolve_rule_source_for_run(self, run_row: dict, rule_id: str, rule_version: str) -> dict:
        candidate_dirs: list[Path] = []
        if run_row.get("active_root_sha256"):
            candidate_dirs.append(self.versions_dir / "artifacts" / run_row["active_root_sha256"])
        if run_row.get("artifacts_path"):
            candidate_dirs.append(Path(run_row["artifacts_path"]))

        for artifact_dir in candidate_dirs:
            manifest_path = artifact_dir / "artifact_manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                for entry in manifest.get("entries", []):
                    if entry.get("rule_id") == rule_id and entry.get("rule_version") == rule_version:
                        rel = entry["path"]
                        if not self._helpers["safe_relative"](rel):
                            continue
                        policy_file = artifact_dir / rel
                        raw = policy_file.read_bytes()
                        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                            continue
                        policy = json.loads(raw.decode("utf-8"))
                        rule = policy["rule"]
                        rule_text = rule["rule_text"]
                        return {
                            "rule_id": rule_id,
                            "rule_version": rule_version,
                            "title": rule.get("title") or "",
                            "rule_text": rule_text,
                            "rule_text_sha256": hashlib.sha256(rule_text.encode("utf-8")).hexdigest(),
                            "policy_sha256": entry["sha256"],
                            "artifact_version": entry["artifact_version"],
                            "policy_path": rel,
                            "source": "frozen_artifact",
                        }
            except Exception:
                continue

        with self._connect() as conn:
            row = conn.execute(
                "SELECT title, rule_text, rule_text_sha256 FROM rules WHERE rule_key=?",
                (f"{rule_id}@{rule_version}",),
            ).fetchone()
        if row is not None:
            return {
                "rule_id": rule_id,
                "rule_version": rule_version,
                "title": row["title"],
                "rule_text": row["rule_text"],
                "rule_text_sha256": row["rule_text_sha256"],
                "policy_sha256": None,
                "artifact_version": None,
                "policy_path": None,
                "source": "rule_registry",
            }
        return {
            "rule_id": rule_id,
            "rule_version": rule_version,
            "title": "",
            "rule_text": "",
            "rule_text_sha256": None,
            "policy_sha256": None,
            "artifact_version": None,
            "policy_path": None,
            "source": "unavailable",
        }

    def get_run_units(self, run_id: str) -> dict:
        run_row = self._get_run_row(run_id)
        inputs, preds, traces = self._load_run_records(run_row)
        preds_by_id = {p["audit_unit_id"]: p for p in preds if isinstance(p, dict) and "audit_unit_id" in p}
        units = []
        for task in inputs:
            uid = task["audit_unit_id"]
            pred = preds_by_id.get(uid)
            trace = traces.get(uid)
            units.append({
                "audit_unit_id": uid,
                "sample_id": task.get("sample_id"),
                "rule_id": task["rule_id"],
                "rule_version": task["rule_version"],
                "label": pred.get("label") if pred else None,
                "applicability": pred.get("applicability") if pred else None,
                "execution_status": pred.get("execution_status") if pred else (trace.get("execution_status") if trace else "missing"),
                "reason_code": pred.get("reason_code") if pred else None,
                "reason": pred.get("reason") if pred else None,
                "error_code": pred.get("error_code") if pred else None,
                "artifact_version": pred.get("artifact_version") if pred else (trace.get("artifact_version") if trace else None),
                "artifact_sha256": trace.get("artifact_sha256") if trace else None,
                "trace_id": pred.get("trace_id") if pred else None,
                "evidence_count": len(pred.get("evidence", [])) if pred else 0,
                "material_count": len(task.get("materials", [])),
            })
        return {"run": run_row, "units": units}

    def get_unit_detail(self, run_id: str, audit_unit_id: str) -> dict:
        run_row = self._get_run_row(run_id)
        inputs, preds, traces = self._load_run_records(run_row)
        task = next((t for t in inputs if t.get("audit_unit_id") == audit_unit_id), None)
        if task is None:
            raise ProductError(f"运行 {run_id} 中未找到单元 {audit_unit_id}", code="unit_not_found", target=audit_unit_id, status_code=404)
        pred = next((p for p in preds if isinstance(p, dict) and p.get("audit_unit_id") == audit_unit_id), None)
        trace = traces.get(audit_unit_id)

        materials_map = {}
        materials = []
        for item in task.get("materials", []):
            mid = item["material_id"]
            enriched = {
                "material_id": mid,
                "role": item.get("role"),
                "page_index": item.get("page_index"),
                "media_type": item.get("media_type"),
                "relative_path": item.get("relative_path"),
                "image_url": f"/api/runs/{run_id}/materials/{mid}",
            }
            materials_map[mid] = enriched
            materials.append(enriched)

        evidence = []
        for idx, ev in enumerate((pred or {}).get("evidence", []), start=1):
            mid = ev.get("material_id")
            mat = materials_map.get(mid, {})
            page_index = ev.get("page_index")
            mat_page = mat.get("page_index")
            evidence.append({
                "index": idx,
                "material_id": mid,
                "page_index": page_index,
                "material_page_index": mat_page,
                "page_match": (mid in materials_map) and (page_index == mat_page),
                "role": mat.get("role"),
                "media_type": mat.get("media_type"),
                "image_url": mat.get("image_url"),
                "fact": ev.get("fact"),
                "bbox": ev.get("bbox"),
            })

        rule_source = self._resolve_rule_source_for_run(run_row, task["rule_id"], task["rule_version"])
        sop_doc = self._load_sop_doc(task["rule_id"], task["rule_version"])
        if sop_doc is not None:
            rule_source["sop_file"] = f"sop/{task['rule_id']}_{task['rule_version']}.json"
            rule_source["sop_decision_order"] = (sop_doc.get("sop") or {}).get("decision_order", [])
        artifact_info = {
            "artifact_version": (pred or {}).get("artifact_version") or (trace or {}).get("artifact_version") or rule_source.get("artifact_version"),
            "artifact_sha256": (trace or {}).get("artifact_sha256") or rule_source.get("policy_sha256"),
            "active_root_sha256": run_row.get("active_root_sha256"),
            "trace_id": (pred or {}).get("trace_id"),
            "trace": trace,
        }
        reason_code = (pred or {}).get("reason_code")
        verdict = {
            "label": (pred or {}).get("label"),
            "applicability": (pred or {}).get("applicability"),
            "execution_status": (pred or {}).get("execution_status") or (trace or {}).get("execution_status") or "missing",
            "reason_code": reason_code,
            "reason": (pred or {}).get("reason"),
            "sop_condition": self._lookup_sop_condition(task["rule_id"], task["rule_version"], reason_code),
            "error_code": (pred or {}).get("error_code"),
            "latency_ms": (pred or {}).get("latency_ms"),
        }
        return {
            "run_id": run_id,
            "audit_unit_id": audit_unit_id,
            "sample_id": task.get("sample_id"),
            "rule_id": task["rule_id"],
            "rule_version": task["rule_version"],
            "review_date": task.get("review_date"),
            "metadata": task.get("metadata", {}),
            "rule_source": rule_source,
            "verdict": verdict,
            "materials": materials,
            "evidence": evidence,
            "artifact": artifact_info,
        }

    def read_run_material(self, run_id: str, material_id: str) -> tuple[bytes, str, str]:
        run_row = self._get_run_row(run_id)
        inputs = self._helpers["read_rows"](Path(run_row["input_path"]), missing_ok=False)
        matched = None
        for task in inputs:
            for item in task.get("materials", []):
                if item.get("material_id") == material_id:
                    matched = item
                    break
            if matched is not None:
                break
        if matched is None:
            raise ProductError(f"运行 {run_id} 中不存在材料 {material_id}", code="material_not_found", target=material_id, status_code=404)
        relative = matched.get("relative_path")
        if not self._helpers["safe_relative"](relative):
            raise ProductError(f"材料路径不安全: {material_id}", code="unsafe_material_path", target=material_id, status_code=403)
        input_root = Path(run_row["input_root"])
        full_path = input_root / relative
        info = _inspect_no_symlink(full_path, base=input_root)
        if not stat.S_ISREG(info.st_mode):
            raise ProductError(f"材料不是普通文件: {material_id}", code="invalid_material_file", target=material_id, status_code=404)
        data = full_path.read_bytes()
        media_type = matched.get("media_type") or mimetypes.guess_type(full_path.name)[0] or "application/octet-stream"
        return data, media_type, full_path.name

    def export_run(self, run_id: str, *, fmt: str = "json") -> tuple[bytes, str, str]:
        run_row = self._get_run_row(run_id)
        _, preds, traces = self._load_run_records(run_row)

        with self._connect() as conn:
            latest_eval = conn.execute(
                "SELECT eval_id, summary_json FROM evaluations WHERE run_id=? ORDER BY created_at DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        latest_metrics = json.loads(latest_eval["summary_json"]) if latest_eval else None

        if fmt == "jsonl":
            data = Path(run_row["predictions_path"]).read_bytes()
            return data, "application/x-ndjson; charset=utf-8", f"{run_id}_predictions.jsonl"

        rows = []
        for pred in preds:
            uid = pred.get("audit_unit_id")
            trace = traces.get(uid, {})
            rows.append({
                "audit_unit_id": uid,
                "rule_id": pred.get("rule_id"),
                "rule_version": pred.get("rule_version"),
                "label": pred.get("label"),
                "applicability": pred.get("applicability"),
                "execution_status": pred.get("execution_status"),
                "reason_code": pred.get("reason_code"),
                "reason": pred.get("reason"),
                "error_code": pred.get("error_code"),
                "artifact_version": pred.get("artifact_version"),
                "artifact_sha256": trace.get("artifact_sha256"),
                "trace_id": pred.get("trace_id"),
                "evidence_count": len(pred.get("evidence", [])),
            })

        if fmt == "csv":
            buf = io.StringIO()
            fields = [
                "audit_unit_id", "rule_id", "rule_version", "label", "applicability",
                "execution_status", "reason_code", "reason", "error_code",
                "artifact_version", "artifact_sha256", "trace_id", "evidence_count",
            ]
            writer = csv.DictWriter(buf, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                writer.writerow(r)
            return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", f"{run_id}_results.csv"

        if fmt == "json":
            payload = {
                "run_id": run_id,
                "label": run_row["label"],
                "active_root_sha256": run_row["active_root_sha256"],
                "unit_count": run_row["unit_count"],
                "prediction_count": len(rows),
                "error_count": run_row["error_count"],
                "latest_evaluation": latest_metrics,
                "rows": rows,
            }
            encoded = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
            return encoded, "application/json; charset=utf-8", f"{run_id}_results.json"

        raise ProductError(f"不支持的导出格式: {fmt}", code="invalid_export_format", target=run_id)

    # ------------------------------------------------------------------
    # P-TASK-09, P-TASK-15, P-UX-03: Plugins & Standard Evaluations
    # ------------------------------------------------------------------
    def list_plugins(self) -> dict:
        self._sync_plugins()
        with self._connect() as conn:
            eval_rows = [
                json.loads(r["summary_json"])
                for r in conn.execute("SELECT summary_json FROM evaluations ORDER BY created_at DESC LIMIT 20").fetchall()
            ]
        last_status: dict[str, dict] = {}
        for summary in eval_rows:
            for item in summary.get("plugins", []):
                pid = item.get("plugin_id")
                if pid and pid not in last_status:
                    last_status[pid] = item

        plugins = []
        for path in sorted(self.plugins_dir.glob("*.json")):
            plugin_id = path.stem
            try:
                manifest = self._helpers["strict_loads"](path.read_text(encoding="utf-8"))
                enabled = bool(manifest.get("enabled", True))
                plugins.append({
                    "plugin_id": manifest.get("plugin_id", plugin_id),
                    "plugin_version": manifest.get("plugin_version", "unknown"),
                    "input_schema_version": manifest.get("input_schema_version", "unknown"),
                    "entrypoint": manifest.get("entrypoint", ""),
                    "enabled": enabled,
                    "manifest_path": str(path),
                    "manifest_error": None,
                    "last_run": last_status.get(manifest.get("plugin_id", plugin_id)),
                })
            except Exception as exc:
                plugins.append({
                    "plugin_id": plugin_id,
                    "plugin_version": "unknown",
                    "input_schema_version": "unknown",
                    "entrypoint": "",
                    "enabled": False,
                    "manifest_path": str(path),
                    "manifest_error": str(exc),
                    "last_run": last_status.get(plugin_id),
                })
        return {"plugin_dir": str(self.plugins_dir), "plugins": plugins}

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict:
        if not isinstance(plugin_id, str) or not _PLUGIN_ID_RE.fullmatch(plugin_id):
            raise ProductError(f"非法插件 ID: {plugin_id}", code="invalid_plugin_id", target=str(plugin_id))
        if type(enabled) is not bool:
            raise ProductError("enabled 必须是布尔值 true/false", code="invalid_enabled_flag", target=plugin_id)
        manifest_path = self.plugins_dir / f"{plugin_id}.json"
        if not manifest_path.is_file():
            raise ProductError(f"未找到插件清单: {plugin_id}", code="plugin_not_found", target=plugin_id, status_code=404)
        with self._lock:
            manifest = self._helpers["strict_loads"](manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ProductError("插件清单格式损坏", code="plugin_manifest_error", target=plugin_id)
            manifest["enabled"] = enabled
            tmp = self.plugins_dir / f".{plugin_id}.json.tmp"
            tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(manifest_path)
            now = _utc_now()
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO plugin_events(plugin_id, action, enabled, created_at) VALUES (?,?,?,?)",
                    (plugin_id, "enable" if enabled else "disable", int(enabled), now),
                )
        return {
            "ok": True,
            "plugin_id": plugin_id,
            "plugin_version": manifest.get("plugin_version"),
            "enabled": enabled,
            "manifest_path": str(manifest_path),
            "updated_at": now,
        }

    def run_evaluation(
        self,
        *,
        run_id: str | None = None,
        baseline_run_id: str | None = None,
        inputs_path: str | None = None,
        outputs_path: str | None = None,
        baseline_outputs_path: str | None = None,
        references_path: str | None = None,
        repair_inputs_path: str | None = None,
        plugins: list[str] | None = None,
        timeout_seconds: float | None = None,
    ) -> dict:
        if run_id:
            run_row = self._get_run_row(run_id)
            inputs_path = inputs_path or run_row["input_path"]
            outputs_path = outputs_path or run_row["predictions_path"]
        if baseline_run_id:
            base_row = self._get_run_row(baseline_run_id)
            baseline_outputs_path = baseline_outputs_path or base_row["predictions_path"]

        if not inputs_path or not outputs_path or not references_path:
            raise ProductError(
                "评估需要提供 inputs（或 run_id）、outputs 与 references 路径",
                code="missing_eval_inputs",
                target="插件评估",
                next_actions=[{"action": "select_run_and_refs", "label": "选择审核运行并填写参考答案路径"}],
            )

        inp = Path(inputs_path).expanduser().resolve()
        outp = Path(outputs_path).expanduser().resolve()
        refp = Path(references_path).expanduser().resolve()
        for label, path in (("inputs", inp), ("outputs", outp), ("references", refp)):
            if not path.is_file():
                raise ProductError(f"{label} 文件不存在: {path}", code=f"{label}_not_found", target=str(path))

        selected_plugins = plugins if plugins else ["quality"]
        if not isinstance(selected_plugins, list) or not all(isinstance(p, str) and p.strip() for p in selected_plugins):
            raise ProductError("plugins 必须是非空插件 ID 列表", code="invalid_plugins", target="插件评估")

        eval_id = _short_id("eval")
        eval_dir = self.evaluations_dir / eval_id
        eval_dir.mkdir(parents=True, exist_ok=True)
        report_path = eval_dir / "report.json"

        cli_args = [
            "evaluate",
            "--plugin-dir", str(self.plugins_dir),
            "--inputs", str(inp),
            "--outputs", str(outp),
            "--references", str(refp),
            "--out", str(report_path),
        ]
        for pid in selected_plugins:
            cli_args.extend(["--plugin", pid])
        if baseline_outputs_path:
            basep = Path(baseline_outputs_path).expanduser().resolve()
            if not basep.is_file():
                raise ProductError(f"baseline_outputs 不存在: {basep}", code="baseline_not_found", target=str(basep))
            cli_args.extend(["--baseline-outputs", str(basep)])
            baseline_outputs_path = str(basep)
        if repair_inputs_path:
            repp = Path(repair_inputs_path).expanduser().resolve()
            if not repp.is_file():
                raise ProductError(f"repair_inputs 不存在: {repp}", code="repair_inputs_not_found", target=str(repp))
            cli_args.extend(["--repair-inputs", str(repp)])
            repair_inputs_path = str(repp)

        extra_env = {"PLUGIN_TIMEOUT_SECONDS": str(timeout_seconds)} if timeout_seconds is not None else None
        result = self._run_cli(cli_args, extra_env=extra_env)
        if not report_path.is_file():
            raise ProductError(
                (result["stderr"] or result["stdout"] or "evaluate 命令失败").strip(),
                code="evaluate_failed",
                target=eval_id,
            )

        raw_report = json.loads(report_path.read_text(encoding="utf-8"))
        reports = raw_report["reports"] if isinstance(raw_report, dict) and "reports" in raw_report else [raw_report]

        plugin_summaries = []
        error_feedbacks = []
        healthy_plugins = []
        quality_metrics = None
        comparison = None
        for rep in reports:
            pid = rep.get("plugin_id")
            pver = rep.get("plugin_version")
            errs = rep.get("errors") or []
            diags = rep.get("diagnostics") or []
            disabled = any(isinstance(d, dict) and d.get("code") == "plugin_disabled" for d in diags)
            if errs:
                p_status = "error"
            elif disabled:
                p_status = "disabled"
            else:
                p_status = "ok"
                healthy_plugins.append(pid)
            if pid == "quality" and p_status == "ok":
                quality_metrics = rep.get("metrics") or {}
                comparison = quality_metrics.get("comparison")
            plugin_summaries.append({
                "plugin_id": pid,
                "plugin_version": pver,
                "input_schema_version": rep.get("input_schema_version"),
                "status": p_status,
                "disabled": disabled,
                "error_count": len(errs),
                "errors": errs,
                "metrics": rep.get("metrics") or {},
            })

        for ps in plugin_summaries:
            if ps["errors"]:
                first_err = ps["errors"][0]
                error_feedbacks.append({
                    "scenario": "plugin_failure",
                    "target": f"评估插件 {ps['plugin_id']} (v{ps['plugin_version']})",
                    "plugin_id": ps["plugin_id"],
                    "code": first_err.get("code", "plugin_failed"),
                    "reason": first_err.get("detail") or first_err.get("code") or "插件执行失败",
                    "healthy_plugins": healthy_plugins,
                    "next_actions": [
                        {"action": "disable_plugin", "label": f"禁用插件 {ps['plugin_id']}", "plugin_id": ps["plugin_id"]},
                        {"action": "rerun_healthy", "label": "仅用健康插件重新评估", "plugins": healthy_plugins},
                    ],
                })

        has_errors = bool(error_feedbacks)
        status = "partial_error" if has_errors else "completed"
        summary = {
            "eval_id": eval_id,
            "status": status,
            "has_plugin_errors": has_errors,
            "plugins": plugin_summaries,
            "quality_metrics": quality_metrics,
            "comparison": comparison,
            "error_feedbacks": error_feedbacks,
        }
        now = _utc_now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO evaluations (
                    eval_id, run_id, baseline_run_id, inputs_path, outputs_path, baseline_outputs_path,
                    references_path, repair_inputs_path, plugins_json, report_path, status, summary_json, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eval_id, run_id, baseline_run_id, str(inp), str(outp), baseline_outputs_path,
                    str(refp), repair_inputs_path, json.dumps(selected_plugins, ensure_ascii=False),
                    str(report_path), status, json.dumps(summary, ensure_ascii=False), now,
                ),
            )

        return {
            "ok": True,
            "eval_id": eval_id,
            "run_id": run_id,
            "baseline_run_id": baseline_run_id,
            "status": status,
            "has_plugin_errors": has_errors,
            "plugins": selected_plugins,
            "plugin_summaries": plugin_summaries,
            "quality_metrics": quality_metrics,
            "comparison": comparison,
            "error_feedbacks": error_feedbacks,
            "reports": reports,
            "report_path": str(report_path),
            "created_at": now,
        }

    def list_evaluations(self) -> dict:
        with self._connect() as conn:
            rows = [
                {
                    "eval_id": r["eval_id"],
                    "run_id": r["run_id"],
                    "baseline_run_id": r["baseline_run_id"],
                    "plugins": json.loads(r["plugins_json"]),
                    "status": r["status"],
                    "summary": json.loads(r["summary_json"]),
                    "report_path": r["report_path"],
                    "created_at": r["created_at"],
                }
                for r in conn.execute("SELECT * FROM evaluations ORDER BY created_at DESC").fetchall()
            ]
        return {"evaluations": rows}

    def get_evaluation(self, eval_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM evaluations WHERE eval_id=?", (eval_id,)).fetchone()
        if row is None:
            raise ProductError(f"未找到评估记录 {eval_id}", code="evaluation_not_found", target=eval_id, status_code=404)
        raw_report = json.loads(Path(row["report_path"]).read_text(encoding="utf-8"))
        reports = raw_report["reports"] if isinstance(raw_report, dict) and "reports" in raw_report else [raw_report]
        summary = json.loads(row["summary_json"])
        return {
            "eval_id": row["eval_id"],
            "run_id": row["run_id"],
            "baseline_run_id": row["baseline_run_id"],
            "inputs_path": row["inputs_path"],
            "outputs_path": row["outputs_path"],
            "baseline_outputs_path": row["baseline_outputs_path"],
            "references_path": row["references_path"],
            "plugins": json.loads(row["plugins_json"]),
            "status": row["status"],
            "summary": summary,
            "reports": reports,
            "created_at": row["created_at"],
        }

    def export_evaluation(self, eval_id: str, *, fmt: str = "json") -> tuple[bytes, str, str]:
        detail = self.get_evaluation(eval_id)
        if fmt == "json":
            encoded = (json.dumps(detail, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
            return encoded, "application/json; charset=utf-8", f"{eval_id}_report.json"
        if fmt == "csv":
            quality_rep = next((r for r in detail["reports"] if r.get("plugin_id") == "quality"), None)
            rows = [d for d in (quality_rep or {}).get("diagnostics", []) if isinstance(d, dict) and "audit_unit_id" in d]
            buf = io.StringIO()
            fields = ["audit_unit_id", "rule_id", "rule_version", "outcome", "correct", "change", "baseline_outcome", "issues"]
            writer = csv.DictWriter(buf, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({
                    "audit_unit_id": r.get("audit_unit_id"),
                    "rule_id": r.get("rule_id"),
                    "rule_version": r.get("rule_version"),
                    "outcome": r.get("outcome"),
                    "correct": r.get("correct"),
                    "change": r.get("change", ""),
                    "baseline_outcome": r.get("baseline_outcome", ""),
                    "issues": ";".join(r.get("issues", [])),
                })
            return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", f"{eval_id}_comparison.csv"
        raise ProductError(f"不支持的导出格式: {fmt}", code="invalid_export_format", target=eval_id)

    # ------------------------------------------------------------------
    # SOP Label Conditions & R001-R060 Construction Ledger (A-INCR-01)
    # ------------------------------------------------------------------
    def _load_sop_doc(self, rule_id: str, rule_version: str) -> dict | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rule_id or "") or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", rule_version or ""):
            return None
        sop_path = self.project_dir / "sop" / f"{rule_id}_{rule_version}.json"
        if not sop_path.is_file():
            return None
        try:
            return json.loads(sop_path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _lookup_sop_condition(self, rule_id: str, rule_version: str, reason_code: str | None) -> dict | None:
        if not isinstance(reason_code, str) or not reason_code.strip():
            return None
        doc = self._load_sop_doc(rule_id, rule_version)
        if not doc:
            return None
        label_conditions = (doc.get("sop") or {}).get("label_conditions") or {}
        for bucket in ("pass", "reject", "ambiguous"):
            for entry in label_conditions.get(bucket) or []:
                if isinstance(entry, dict) and entry.get("reason_code") == reason_code:
                    return {
                        "reason_code": reason_code,
                        "bucket": bucket,
                        "condition": entry.get("condition") or "",
                        "verdicts": entry.get("verdicts") or [bucket],
                        "sop_file": f"sop/{rule_id}_{rule_version}.json",
                    }
        return None

    def _load_team_handlers(self) -> tuple[set[str], dict[str, tuple[str, ...]]]:
        team_a_path = self.project_dir / "team_a.py"
        if not team_a_path.is_file():
            return set(), {}
        try:
            if str(self.project_dir) not in sys.path:
                sys.path.insert(0, str(self.project_dir))
            import importlib
            mod = importlib.import_module("team_a")
            handlers = set(getattr(mod, "HANDLERS", {}).keys())
            versions = {
                k: tuple(v)
                for k, v in getattr(mod, "VERSION_SUPPORT", {}).items()
            }
            return handlers, versions
        except Exception:
            return set(), {}

    def get_coverage_ledger(self) -> dict:
        handlers, version_support = self._load_team_handlers()
        with self._connect() as conn:
            imported_rows = {
                r["rule_key"]: dict(r)
                for r in conn.execute("SELECT rule_key, title, rule_family_id, rule_family, updated_at FROM rules").fetchall()
            }
            audit_runs = [
                dict(r) for r in conn.execute("SELECT run_id, predictions_path FROM audit_runs ORDER BY created_at DESC").fetchall()
            ]

        built_by_key: dict[tuple[str, str], dict] = {}
        builds_db = self.builds_dir / "builds.sqlite3"
        if builds_db.is_file():
            bconn = sqlite3.connect(builds_db, timeout=30)
            bconn.row_factory = sqlite3.Row
            try:
                attempt_sec_by_job: dict[str, float] = {}
                for arow in bconn.execute(
                    "SELECT job_id, SUM(COALESCE(latency_ms, 0)) AS total_ms FROM attempts GROUP BY job_id"
                ).fetchall():
                    attempt_sec_by_job[arow["job_id"]] = round(float(arow["total_ms"] or 0.0) / 1000.0, 6)
                for row in bconn.execute(
                    "SELECT job_id, rule_id, rule_version, status FROM jobs ORDER BY rowid DESC"
                ).fetchall():
                    key = (row["rule_id"], row["rule_version"])
                    existing = built_by_key.get(key)
                    if existing is None or (existing["status"] != "completed" and row["status"] == "completed"):
                        built_by_key[key] = {
                            "job_id": row["job_id"],
                            "status": row["status"],
                            "artifact_version": f"sha256-{row['job_id']}" if row["status"] == "completed" else None,
                            "build_seconds": attempt_sec_by_job.get(row["job_id"]),
                        }
            finally:
                bconn.close()

        infer_stats: dict[tuple[str, str], dict] = {}
        with self._connect() as conn:
            run_traces = {
                r["run_id"]: r["trace_path"]
                for r in conn.execute("SELECT run_id, trace_path FROM audit_runs").fetchall()
            }
            eval_rows = [
                dict(r) for r in conn.execute("SELECT report_path FROM evaluations ORDER BY created_at DESC").fetchall()
            ]
        for run in audit_runs:
            pred_path = Path(run["predictions_path"])
            if not pred_path.is_file():
                continue
            try:
                rows = self._helpers["read_rows"](pred_path, missing_ok=True)
            except Exception:
                continue
            tr_path = run_traces.get(run["run_id"], "")
            for pred in rows:
                if not isinstance(pred, dict):
                    continue
                key = (pred.get("rule_id"), pred.get("rule_version"))
                if not key[0] or not key[1]:
                    continue
                bucket = infer_stats.setdefault(key, {"units": 0, "completed": 0, "errors": 0, "trace_path": tr_path})
                if not bucket.get("trace_path") and tr_path:
                    bucket["trace_path"] = tr_path
                bucket["units"] += 1
                if pred.get("execution_status") == "completed":
                    bucket["completed"] += 1
                else:
                    bucket["errors"] += 1

        eval_metrics_by_key: dict[tuple[str, str], dict] = {}
        for ev_row in eval_rows:
            rp = Path(ev_row["report_path"])
            if not rp.is_file():
                continue
            try:
                raw_rep = json.loads(rp.read_text(encoding="utf-8"))
                rep_list = raw_rep["reports"] if isinstance(raw_rep, dict) and "reports" in raw_rep else [raw_rep]
                q_rep = next((x for x in rep_list if isinstance(x, dict) and x.get("plugin_id") == "quality" and not x.get("errors")), None)
                if not q_rep:
                    continue
                grouped: dict[tuple[str, str], list[dict]] = {}
                for diag in q_rep.get("diagnostics") or []:
                    if isinstance(diag, dict) and diag.get("rule_id") and diag.get("rule_version"):
                        grouped.setdefault((diag["rule_id"], diag["rule_version"]), []).append(diag)
                for key, items in grouped.items():
                    if key in eval_metrics_by_key or not items:
                        continue
                    total_n = len(items)
                    correct_n = sum(1 for x in items if x.get("correct"))
                    machine_n = sum(1 for x in items if x.get("outcome") in ("pass", "reject"))
                    eval_metrics_by_key[key] = {
                        "accuracy": round(correct_n / total_n, 6),
                        "machine_review_rate": round(machine_n / total_n, 6),
                    }
            except Exception:
                continue

        def build_entry(rule_id: str, rule_version: str, category: str) -> dict:
            rule_key = f"{rule_id}@{rule_version}"
            sop_file = self.project_dir / "sop" / f"{rule_id}_{rule_version}.json"
            sop_ready = sop_file.is_file()
            supported_versions = version_support.get(rule_id)
            handler_ready = (rule_id in handlers) and (supported_versions is None or rule_version in supported_versions)
            imp = imported_rows.get(rule_key)
            built = built_by_key.get((rule_id, rule_version))
            build_status = built["status"] if built else "not_built"
            inf = infer_stats.get((rule_id, rule_version), {"units": 0, "completed": 0, "errors": 0, "trace_path": ""})
            evm = eval_metrics_by_key.get((rule_id, rule_version), {})
            shared_caps = list(rule_capabilities(rule_id, team_a_path=self.project_dir / "team_a.py"))
            if build_status == "completed" and inf["completed"] > 0 and inf["errors"] == 0:
                overall = "verified"
            elif build_status == "completed":
                overall = "built"
            elif handler_ready and imp is not None:
                overall = "imported"
            elif handler_ready:
                overall = "handler_ready"
            else:
                overall = "not_started"
            return {
                "rule_key": rule_key,
                "rule_id": rule_id,
                "rule_version": rule_version,
                "category": category,
                "title": imp["title"] if imp else "",
                "rule_family_id": imp["rule_family_id"] if imp else "",
                "sop_ready": sop_ready,
                "sop_file": f"sop/{rule_id}_{rule_version}.json" if sop_ready else None,
                "handler_ready": handler_ready,
                "imported": imp is not None,
                "build_status": build_status,
                "job_id": built["job_id"] if built else None,
                "artifact_version": built["artifact_version"] if built else None,
                "artifact_sha256": built["job_id"] if built and built["status"] == "completed" else None,
                "build_seconds": built.get("build_seconds") if built else None,
                "trace_path": inf.get("trace_path") or None,
                "shared_capabilities": ";".join(shared_caps),
                "manual_edit_count": 0,
                "accuracy": evm.get("accuracy"),
                "machine_review_rate": evm.get("machine_review_rate"),
                "infer_units": inf["units"],
                "infer_completed": inf["completed"],
                "infer_errors": inf["errors"],
                "status": overall,
            }

        base_rules = [build_entry("B001", "3.0", "base"), build_entry("B001", "3.1", "base")]
        advanced_rules = [build_entry(f"R{i:03d}", "3.0", "advanced") for i in range(1, 61)]
        summary = {
            "total_base": len(base_rules),
            "total_advanced": len(advanced_rules),
            "sop_ready_count": sum(1 for r in advanced_rules if r["sop_ready"]),
            "handler_ready_count": sum(1 for r in advanced_rules if r["handler_ready"]),
            "imported_count": sum(1 for r in advanced_rules if r["imported"]),
            "built_completed_count": sum(1 for r in advanced_rules if r["build_status"] == "completed"),
            "inferred_completed_count": sum(1 for r in advanced_rules if r["infer_completed"] > 0),
        }
        return {
            "summary": summary,
            "base_rules": base_rules,
            "advanced_rules": advanced_rules,
        }

    def export_coverage_ledger(self, *, fmt: str = "json") -> tuple[bytes, str, str]:
        ledger = self.get_coverage_ledger()
        if fmt == "json":
            encoded = (json.dumps(ledger, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
            return encoded, "application/json; charset=utf-8", "o2_rule_ledger.json"
        if fmt == "official_csv":
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=list(OFFICIAL_LEDGER_COLUMNS), lineterminator="\n")
            writer.writeheader()
            for r in ledger["advanced_rules"]:
                writer.writerow({
                    "rule_id": r["rule_id"],
                    "rule_version": r["rule_version"],
                    "build_status": r["build_status"],
                    "artifact_version": r.get("artifact_version") or "",
                    "artifact_sha256": r.get("artifact_sha256") or "",
                    "trace_path": r.get("trace_path") or "",
                    "shared_capabilities": r.get("shared_capabilities") or "",
                    "build_seconds": "" if r.get("build_seconds") is None else r["build_seconds"],
                    "manual_edit_count": r.get("manual_edit_count", 0),
                    "accuracy": "" if r.get("accuracy") is None else r["accuracy"],
                    "machine_review_rate": "" if r.get("machine_review_rate") is None else r["machine_review_rate"],
                })
            return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", "official_60_ledger.csv"
        if fmt == "csv":
            rows = ledger["base_rules"] + ledger["advanced_rules"]
            buf = io.StringIO()
            fields = [
                "category", "rule_id", "rule_version", "status", "sop_ready", "handler_ready",
                "imported", "build_status", "artifact_version", "shared_capabilities",
                "manual_edit_count", "infer_units", "infer_completed", "infer_errors",
            ]
            writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            for r in rows:
                writer.writerow({k: r.get(k) for k in fields})
            return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", "o2_rule_ledger.csv"
        raise ProductError(f"不支持的台账导出格式: {fmt}", code="invalid_export_format", target="规则台账")

    def analyze_build_impact(
        self,
        *,
        before_config: dict | None = None,
        after_config: dict | None = None,
        rule_keys: list[str] | None = None,
    ) -> dict:
        default_cfg_path = self.project_dir / "config" / "team.json"
        default_cfg = json.loads(default_cfg_path.read_text(encoding="utf-8")) if default_cfg_path.is_file() else {"mode": "mock"}
        before_cfg = before_config if isinstance(before_config, dict) else default_cfg
        if not isinstance(after_config, dict):
            raise ProductError("请提供 after_config JSON 对象", code="missing_after_config", target="变更影响分析")

        if rule_keys:
            pairs = []
            for rk in rule_keys:
                if "@" not in str(rk):
                    raise ProductError(f"非法规则标识: {rk}", code="invalid_rule_key", target=str(rk))
                rid, ver = str(rk).split("@", 1)
                pairs.append((rid.strip(), ver.strip()))
        else:
            with self._connect() as conn:
                rows = conn.execute("SELECT rule_id, rule_version FROM rules").fetchall()
            if rows:
                pairs = sorted(((r["rule_id"], r["rule_version"]) for r in rows), key=lambda x: _rule_sort_key(*x))
            else:
                pairs = [("B001", "3.0"), ("B001", "3.1")] + [(f"R{i:03d}", "3.0") for i in range(1, 61)]

        try:
            report = analyze_config_impact(
                pairs,
                before_cfg,
                after_config,
                effective_config_fn=rule_config,
                team_a_path=self.project_dir / "team_a.py",
            )
        except ValueError as exc:
            raise ProductError(str(exc), code="invalid_config", target="变更影响分析") from exc
        return {"ok": True, **report}
