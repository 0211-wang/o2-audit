"""Durable per-rule builds, resumable work and immutable batch exports."""

from collections import Counter
import hashlib
from pathlib import Path
import shutil
import sqlite3
import tempfile
from time import monotonic
from uuid import uuid4

from .artifacts import (
    _check_config, _inspect_path, _json_bytes, _read_bytes, _rule_key,
    build, load_artifacts, rule_config, write_artifact_companions,
)


def _connect(store):
    store.mkdir(parents=True, exist_ok=True)
    _inspect_path(store)
    database = store / "builds.sqlite3"
    _inspect_path(database, missing_ok=True, base=store)
    connection = sqlite3.connect(database, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS batches (
            batch_id TEXT PRIMARY KEY, source_sha256 TEXT NOT NULL, config_sha256 TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
            job_id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, rule_version TEXT NOT NULL,
            policy BLOB NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
        );
        CREATE TABLE IF NOT EXISTS batch_jobs (
            batch_id TEXT NOT NULL, line INTEGER NOT NULL, job_id TEXT NOT NULL,
            PRIMARY KEY(batch_id,line)
        );
        CREATE TABLE IF NOT EXISTS import_errors (
            batch_id TEXT NOT NULL, line INTEGER NOT NULL, code TEXT NOT NULL, detail TEXT NOT NULL,
            PRIMARY KEY(batch_id,line)
        );
        CREATE TABLE IF NOT EXISTS attempts (
            attempt_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, status TEXT NOT NULL,
            code TEXT, detail TEXT, operation TEXT NOT NULL,
            started_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            finished_at TEXT, latency_ms REAL
        );
    """)
    return connection


def _import(args, protocol, connection):
    data = _read_bytes(args.rules, limit=64 * 1024 * 1024)
    config = protocol.strict_loads(_read_bytes(args.config, limit=64 * 1024 * 1024).decode("utf-8"))
    _check_config(config)
    source_hash = hashlib.sha256(data).hexdigest()
    config_hash = hashlib.sha256(_json_bytes(config)).hexdigest()
    batch_id = hashlib.sha256(_json_bytes({"rules": source_hash, "config": config_hash})).hexdigest()
    records, errors = [], []
    for line, text in enumerate(data.decode("utf-8").splitlines(), 1):
        if not text.strip():
            continue
        try:
            if len(text.encode("utf-8")) > 512 * 1024:
                raise ValueError("Rule line exceeds 512 KiB")
            rule = protocol.strict_loads(text)
            key = _rule_key(rule)
            records.append((line, key, rule))
        except (ValueError, TypeError) as exc:
            errors.append((line, "invalid_rule", str(exc)))
    if len(records) + len(errors) > 100000:
        raise ValueError("Too many rule records")
    if not records and not errors:
        raise ValueError("Rules JSONL contains no records")
    counts = Counter(key for _, key, _ in records)
    with connection:
        connection.execute("INSERT OR IGNORE INTO batches VALUES (?,?,?)", (batch_id, source_hash, config_hash))
        for line, key, rule in records:
            if counts[key] > 1:
                errors.append((line, "duplicate_rule", f"{key[0]}@{key[1]}"))
                continue
            try:
                policy = _json_bytes({"rule": rule, "config": rule_config(config, *key)})
            except ValueError as exc:
                errors.append((line, "invalid_config", str(exc)))
                continue
            job_id = hashlib.sha256(policy).hexdigest()
            connection.execute(
                "INSERT OR IGNORE INTO jobs(job_id,rule_id,rule_version,policy) VALUES (?,?,?,?)",
                (job_id, *key, policy),
            )
            connection.execute("INSERT OR IGNORE INTO batch_jobs VALUES (?,?,?)", (batch_id, line, job_id))
        for line, code, detail in errors:
            connection.execute("INSERT OR IGNORE INTO import_errors VALUES (?,?,?,?)",
                               (batch_id, line, code, detail))
    return batch_id


def _cached(store, job, protocol):
    root = store / "objects" / job["job_id"]
    try:
        artifacts = load_artifacts(root, protocol)
        artifact = artifacts[(job["rule_id"], job["rule_version"])]
        return len(artifacts) == 1 and artifact["sha256"] == job["job_id"]
    except (OSError, ValueError, KeyError):
        return False


def _execute(store, job, protocol):
    staging = store / "staging"
    staging.mkdir(exist_ok=True)
    _inspect_path(staging, base=store)
    with tempfile.TemporaryDirectory(prefix="build-", dir=staging) as temporary:
        root = Path(temporary).resolve()
        policy = protocol.strict_loads(bytes(job["policy"]).decode("utf-8"))
        rules_path = root / "rule.jsonl"
        config_path = root / "config.json"
        rules_path.write_bytes(_json_bytes(policy["rule"]))
        config_path.write_bytes(_json_bytes(policy["config"]))
        build(rules_path, config_path, root / "artifact", protocol)
        objects = store / "objects"
        objects.mkdir(exist_ok=True)
        _inspect_path(objects, base=store)
        destination = objects / job["job_id"]
        if destination.exists():
            _inspect_path(destination, base=store)
            shutil.rmtree(destination)
        (root / "artifact").rename(destination)
        if not _cached(store, job, protocol):
            raise ValueError("Built artifact does not match its scheduled policy hash")


def _run(store, batch_id, connection, protocol, *, limit=None, retry=False):
    # The separate database holds the worker lock. OS process termination releases it.
    lock_path = store / "worker.sqlite3"
    _inspect_path(lock_path, missing_ok=True, base=store)
    lock = sqlite3.connect(lock_path, timeout=0)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc):
                raise
            raise ValueError("A batch build worker is already running in this store") from exc
        with connection:
            connection.execute(
                "UPDATE attempts SET status='interrupted',code='worker_interrupted',"
                "finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE status='running'"
            )
            connection.execute("UPDATE jobs SET status='pending' WHERE status='running'")
        staging = store / "staging"
        if staging.exists():
            _inspect_path(staging, base=store)
            for abandoned in staging.iterdir():
                _inspect_path(abandoned, base=store)
                if abandoned.is_dir() and abandoned.name.startswith("build-"):
                    shutil.rmtree(abandoned)
        jobs = connection.execute(
            "SELECT jobs.* FROM jobs JOIN batch_jobs USING(job_id) WHERE batch_id=? ORDER BY line",
            (batch_id,),
        ).fetchall()
        built, reused = 0, 0
        for job in jobs:
            if _cached(store, job, protocol):
                with connection:
                    connection.execute("UPDATE jobs SET status='completed' WHERE job_id=?", (job["job_id"],))
                reused += 1
                continue
            if job["status"] == "completed":
                with connection:
                    connection.execute("UPDATE jobs SET status='pending' WHERE job_id=?", (job["job_id"],))
            if limit is not None and built >= limit:
                continue
            if job["status"] == "error" and not retry:
                continue
            attempt_id = uuid4().hex
            with connection:
                connection.execute(
                    "INSERT INTO attempts(attempt_id,job_id,status,operation) VALUES (?,?,'running','build')",
                    (attempt_id, job["job_id"]),
                )
                connection.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job["job_id"],))
            started = monotonic()
            try:
                _execute(store, job, protocol)
                state, code, detail = "completed", None, None
            except Exception as exc:
                state, code, detail = "error", "build_failed", f"{type(exc).__name__}: {exc}"
            with connection:
                connection.execute(
                    "UPDATE attempts SET status=?,code=?,detail=?,finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),"
                    "latency_ms=? WHERE attempt_id=?",
                    (state, code, detail, (monotonic() - started) * 1000, attempt_id),
                )
                connection.execute("UPDATE jobs SET status=? WHERE job_id=?", (state, job["job_id"]))
            built += 1
        return {"attempted": built, "reused": reused}
    finally:
        lock.rollback()
        lock.close()


def batch_report(connection, batch_id):
    if not connection.execute("SELECT 1 FROM batches WHERE batch_id=?", (batch_id,)).fetchone():
        raise ValueError("Unknown batch ID")
    jobs = [dict(row) for row in connection.execute(
        "SELECT line,job_id,rule_id,rule_version,status FROM batch_jobs JOIN jobs USING(job_id) "
        "WHERE batch_id=? ORDER BY line", (batch_id,),
    )]
    for job in jobs:
        job["attempts"] = [dict(row) for row in connection.execute(
            "SELECT attempt_id,status,code,detail,operation,started_at,finished_at,latency_ms FROM attempts "
            "WHERE job_id=? ORDER BY started_at,rowid", (job["job_id"],),
        )]
    errors = [dict(row) for row in connection.execute(
        "SELECT line,code,detail FROM import_errors WHERE batch_id=? ORDER BY line", (batch_id,),
    )]
    return {
        "batch_id": batch_id, "counts": dict(Counter(job["status"] for job in jobs)),
        "total": len(jobs), "import_errors": errors, "jobs": jobs,
        "complete": bool(jobs) and not errors and all(job["status"] == "completed" for job in jobs),
    }


def _export(out, store, report, protocol):
    if out.resolve().is_relative_to(store.resolve()):
        raise ValueError("Batch export must be outside the build store")
    _inspect_path(out.parent, missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.mkdir()
    try:
        engine = out / "engine"
        engine.mkdir()
        entries = []
        policies = {}
        for job in report["jobs"]:
            if job["status"] != "completed":
                continue
            source = store / "objects" / job["job_id"]
            artifact = load_artifacts(source, protocol)[(job["rule_id"], job["rule_version"])]
            if artifact["sha256"] != job["job_id"]:
                raise ValueError("Cached policy changed before export")
            relative = f"engine/{job['job_id']}.json"
            shutil.copyfile(source / artifact["path"], out / relative)
            entries.append({
                "rule_id": job["rule_id"], "rule_version": job["rule_version"],
                "artifact_version": artifact["artifact_version"], "path": relative, "sha256": artifact["sha256"],
            })
            policies[(job["rule_id"], job["rule_version"])] = {
                "rule": artifact["rule"],
                "config": artifact["config"],
            }
        if entries:
            write_artifact_companions(out, entries, policies)
        (out / "artifact_manifest.json").write_bytes(_json_bytes({"entries": entries}))
        (out / "batch_report.json").write_bytes(_json_bytes(report))
        if entries:
            load_artifacts(out, protocol)
    except BaseException:
        shutil.rmtree(out)
        raise


def batch_build(args, protocol):
    store = args.store.absolute()
    if args.out.exists() or args.out.is_symlink():
        raise ValueError(f"Batch export already exists: {args.out}")
    connection = _connect(store)
    try:
        batch_id = _import(args, protocol, connection)
        stats = _run(store, batch_id, connection, protocol, limit=args.limit, retry=args.retry_failed)
        report = dict(batch_report(connection, batch_id), run=stats)
        _export(args.out, store, report, protocol)
        return report
    finally:
        connection.close()


def batch_status(args):
    if not (args.store / "builds.sqlite3").is_file():
        raise ValueError("Build store does not exist")
    connection = _connect(args.store.absolute())
    try:
        report = batch_report(connection, args.batch_id)
        if args.status:
            report["jobs"] = [job for job in report["jobs"] if job["status"] == args.status]
        return report
    finally:
        connection.close()
