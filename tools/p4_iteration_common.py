"""P4 迭代演练的共用件：官方资料包定位、公开开发集读取、CLI 子进程封装。

两个演练脚本（``drill_iteration_no_change`` / ``drill_iteration_threshold``）与
``check_iteration_gate`` 都只通过官方 CLI（``build``/``infer``/``iterate``/
``evaluate``/``version``）行事，不绕过 ``src/iteration.py`` 的契约校验。

没有官方资料包时演练返回 ``status: "skipped"`` 并 exit 0，CI 不设
``O2_OFFICIAL_DIR`` 也能跑。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
APP = PROJECT / "app.py"
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from src.protocol import Protocol, resolve_official_dir  # noqa: E402

#: 公开开发集覆盖的规则与版本（B001 双版本 + 10 条进阶规则）。
ADVANCED_RULES = ("R005", "R010", "R014", "R021", "R026", "R035", "R041", "R048", "R050", "R060")


class DrillFailure(Exception):
    """A drill check that must fail the run."""


def official_dir(given=None):
    """参数 → 环境变量 → 仓库内置，取第一个带 ``01_规则包`` 的目录。

    显式传了参数就以它为准：无效时返回 ``None``，不再回落到环境变量，免得
    ``--official-dir`` 写错时静默用上另一个包。
    """
    candidates = (given,) if given else (os.environ.get("O2_OFFICIAL_DIR"), resolve_official_dir())
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser().resolve()
        if (path / "01_规则包" / "基础规则B001_3.0.json").exists():
            return path
    return None


def public_dev_set(official):
    """公开开发集的三份文件与行内容。"""
    base = Path(official) / "03_公开开发集"
    paths = {
        "inputs": base / "inputs" / "audit_inputs.jsonl",
        "references": base / "references" / "audit_gold.jsonl",
    }
    for key, path in paths.items():
        if not path.is_file():
            raise DrillFailure("缺少公开开发集文件：%s" % path)
    rows = {key: read_rows(path) for key, path in paths.items()}
    return paths, rows


def prepare_inputs(work_inputs, official_inputs, rows):
    """Copy the assets referenced by ``rows`` into a working inputs directory.

    ``infer`` 以输入文件的父目录为材料根，修复集输入若写在别处，每张图都会读不到；
    而 ``src/artifacts.material_reader`` 拒绝符号链接与目录联接（安全校验），所以这里
    按需拷贝样本目录，只复制这些单元真正用到的图片。
    """
    work_inputs = Path(work_inputs)
    work_inputs.mkdir(parents=True, exist_ok=True)
    assets = work_inputs / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    source = Path(official_inputs) / "assets"
    if not source.is_dir():
        raise DrillFailure("官方公开集缺少图片目录：%s" % source)
    for row in rows:
        for material in row.get("materials") or []:
            parts = Path(material.get("relative_path") or "").parts
            if len(parts) < 2 or parts[0] != "assets":
                continue
            sample = parts[1]
            destination = assets / sample
            if destination.exists():
                continue
            origin = source / sample
            if not origin.is_dir():
                raise DrillFailure("缺少样本图片目录：%s" % origin)
            shutil.copytree(origin, destination)
    return work_inputs


def read_rows(path):
    """Read one JSON object per line."""
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def write_rows(path, rows):
    """Write one JSON object per line, UTF-8, no BOM."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    return path


def rule_rows(official, rule_ids=ADVANCED_RULES):
    """Build rows for the rules the public development set needs.

    B001 comes from the per-version JSON files; advanced rules are filtered out
    of ``进阶规则60条.jsonl``.  Each row keeps only what ``build`` consumes.
    """
    package = Path(official) / "01_规则包"
    rows = []
    for name in ("基础规则B001_3.0.json", "基础规则B001_3.1.json"):
        payload = json.loads((package / name).read_text(encoding="utf-8"))
        rows.append({
            "rule_id": payload["rule_id"],
            "version": payload.get("version") or name.rsplit("_", 1)[1].split(".")[0],
            "rule_text": payload["rule_text"],
        })
    advanced = json.loads(
        "[" + ",".join(
            line for line in (package / "进阶规则60条.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()
        ) + "]"
    )
    wanted = set(rule_ids)
    for payload in advanced:
        if payload.get("rule_id") in wanted and payload.get("version") == "3.0":
            rows.append({
                "rule_id": payload["rule_id"],
                "version": payload["version"],
                "rule_text": payload["rule_text"],
            })
    got = {(row["rule_id"], row["version"]) for row in rows}
    missing = {(rule_id, "3.0") for rule_id in wanted} - got
    if missing:
        raise DrillFailure("规则包缺少：%s" % sorted(missing))
    return rows


def write_config(path, drift=None, template=None):
    """Copy the team config, optionally overriding B001 thresholds.

    ``drift`` maps ``{"3.0": 80}`` style values; the base template keeps the
    published thresholds (100 / 80).
    """
    source = template or (PROJECT / "config" / "team.json")
    config = json.loads(Path(source).read_text(encoding="utf-8"))
    if drift:
        table = config.setdefault("rules", {}).setdefault("B001", {}).setdefault("thresholds_mm", {})
        for version, value in drift.items():
            table[version] = value
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_feedback(path, base_sha, feedback_id, items):
    """Write a schema-1.3.1 feedback packet."""
    packet = {
        "schema_version": "1.3.1",
        "feedback_id": feedback_id,
        "base_artifact_sha256": base_sha,
        "items": items,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(packet, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def path_digest(official, path):
    """Official content hash of an artifact directory."""
    return Protocol(official).path_digest(Path(path))


def clean(path):
    """Remove a stale CLI output (and its trace) so the next run can write."""
    import shutil

    path = Path(path)
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()
    trace = Path(str(path) + ".trace.jsonl")
    if trace.exists():
        trace.unlink()


def run_script(script, *args, official, cwd=None, timeout=5400):
    """Run a repository tool in a child process with the official dir pinned."""
    env = dict(os.environ, O2_OFFICIAL_DIR=str(official), PYTHONIOENCODING="utf-8")
    run = subprocess.run(
        [sys.executable, "-B", str(script), *map(str, args)],
        cwd=str(cwd or PROJECT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if run.returncode != 0:
        raise DrillFailure(
            "命令失败：%s %s\n%s%s"
            % (Path(script).name, " ".join(map(str, args)), run.stdout[-2000:], run.stderr[-2000:])
        )
    return run.stdout


def run_cli(*args, official, cwd=None, timeout=5400):
    """Run ``app.py`` in a child process with the official dir pinned."""
    return run_script(APP, *args, official=official, cwd=cwd, timeout=timeout)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def verdict_of(predictions_path):
    """Map ``audit_unit_id -> (label, reason_code)`` from a predictions file."""
    return {
        row["audit_unit_id"]: (row.get("label"), row.get("reason_code"))
        for row in read_rows(predictions_path)
    }
