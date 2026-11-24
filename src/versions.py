"""Persist artifact snapshots, active selection and rollback history."""

import shutil
import sqlite3
import tempfile
from pathlib import Path

from .artifacts import _inspect_path, load_artifacts


_DATABASE = "versions.sqlite3"


def _connection(store, *, create=False):
    if create:
        store.mkdir(parents=True, exist_ok=True)
    _inspect_path(store, missing_ok=create)
    _inspect_path(store / _DATABASE, missing_ok=create, base=store)
    if create:
        connection = sqlite3.connect(store / _DATABASE, timeout=30)
        connection.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS versions (sha256 TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS active (id INTEGER PRIMARY KEY CHECK(id=1), sha256 TEXT REFERENCES versions);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, action TEXT NOT NULL, previous_sha256 TEXT, sha256 TEXT NOT NULL,
                created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            );
        """)
    else:
        database = (store / _DATABASE).resolve().as_uri() + "?mode=rw"
        connection = sqlite3.connect(database, uri=True, timeout=30)
    return connection


def _snapshot(store, sha256, protocol):
    if not isinstance(sha256, str) or len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
        raise ValueError("Expected an artifact root SHA-256")
    snapshot = store / "artifacts" / sha256
    _inspect_path(snapshot, base=store)
    if protocol.path_digest(snapshot) != sha256:
        raise ValueError("Stored artifact root SHA-256 mismatch")
    load_artifacts(snapshot, protocol)
    return snapshot


def resolve_artifacts(root, protocol):
    if (root / "artifact_manifest.json").exists():
        return root
    connection = _connection(root)
    try:
        row = connection.execute("SELECT sha256 FROM active WHERE id=1").fetchone()
        if row is None:
            raise ValueError("Version store has no active artifact")
        return _snapshot(root, row[0], protocol)
    finally:
        connection.close()


def _register(store, artifacts, protocol):
    source = resolve_artifacts(artifacts, protocol)
    _inspect_path(source)
    load_artifacts(source, protocol)
    sha256 = protocol.path_digest(source)
    if store.resolve().is_relative_to(source.resolve()):
        raise ValueError("Version store must be outside the registered artifact")
    connection = _connection(store, create=True)
    try:
        directory = store / "artifacts"
        directory.mkdir(exist_ok=True)
        _inspect_path(directory, base=store)
        destination = directory / sha256
        if not destination.exists():
            temporary = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=directory))
            try:
                shutil.copytree(source, temporary, dirs_exist_ok=True)
                if protocol.path_digest(temporary) != sha256 or protocol.path_digest(source) != sha256:
                    raise ValueError("Artifact changed while taking the snapshot")
                try:
                    temporary.rename(destination)
                except OSError:
                    if not destination.exists():
                        raise
                    _snapshot(store, sha256, protocol)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
        _snapshot(store, sha256, protocol)
        with connection:
            connection.execute("INSERT OR IGNORE INTO versions VALUES (?)", (sha256,))
        return {"sha256": sha256, "artifacts": str(destination)}
    finally:
        connection.close()


def version_command(args, protocol):
    store = args.store.absolute()
    if args.action == "register":
        return _register(store, args.artifacts, protocol)
    connection = _connection(store)
    try:
        if args.action == "list":
            active = connection.execute("SELECT sha256 FROM active WHERE id=1").fetchone()
            return {
                "active_sha256": active[0] if active else None,
                "versions": [row[0] for row in connection.execute("SELECT sha256 FROM versions ORDER BY sha256")],
                "history": [
                    dict(zip(("id", "action", "previous_sha256", "sha256", "created_at"), row))
                    for row in connection.execute("SELECT * FROM events ORDER BY id")
                ],
            }
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute("SELECT sha256 FROM active WHERE id=1").fetchone()
            previous = current[0] if current else None
            if args.expected_active is not None and previous != args.expected_active:
                raise ValueError("Active version changed since the caller last read it")
            if not connection.execute("SELECT 1 FROM versions WHERE sha256=?", (args.sha256,)).fetchone():
                raise ValueError("Version is not registered")
            snapshot = _snapshot(store, args.sha256, protocol)
            if previous != args.sha256:
                connection.execute("INSERT OR REPLACE INTO active VALUES (1,?)", (args.sha256,))
                connection.execute(
                    "INSERT INTO events(action, previous_sha256, sha256) VALUES (?,?,?)",
                    (args.action, previous, args.sha256),
                )
        return {"active_sha256": args.sha256, "previous_sha256": previous, "artifacts": str(snapshot)}
    finally:
        connection.close()
