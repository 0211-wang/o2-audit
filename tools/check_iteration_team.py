"""A 侧迭代决策器的链路校验：真实规则原文 + 漂移基线 + 结论翻转。

与单元测试不同，这里走真实 CLI：``build`` 一份阈值漂移的基线，用真实 B001
规则原文喂 ``iterate``，再检查候选配置、引用合法性与判定结论是否随之改变。

需要官方资料包（规则原文），没有时返回 ``status: "skipped"`` 并 exit 0，
这样 CI 不设 ``O2_OFFICIAL_DIR`` 也能跑。

用法::

    python -B tools/check_iteration_team.py --json
    python -B tools/check_iteration_team.py --official-dir PATH --json
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from src.artifacts import load_artifacts  # noqa: E402
from src.iteration import _validate_decisions  # noqa: E402
from src.protocol import Protocol, resolve_official_dir  # noqa: E402
import team_a  # noqa: E402
import team_a_iteration  # noqa: E402


RULES = (("3.0", "基础规则B001_3.0.json"), ("3.1", "基础规则B001_3.1.json"))
UNIT_TEMPLATE = {
    "sample_id": "check-iteration-sample",
    "rule_id": "B001",
    "review_date": "2029-07-12",
    "metadata": {"market": "Q", "category": "桌面灯", "power_mode": "可充电",
                 "declared_model": "EDU-753", "package_longest_edge_mm": 90},
    "materials": [{"material_id": "package_front", "role": "package_photos",
                   "relative_path": "assets/package_front.png", "media_type": "image/png",
                   "page_index": 1}],
}


class CheckFailure(Exception):
    """A check that must fail the whole run."""


def official_dir_with_rules(given=None):
    """First directory that actually carries ``01_规则包`` (env var aware).

    ``src.protocol.resolve_official_dir`` 只认显式路径，环境变量由 ``app.py``
    处理；校验器要自己按 参数 → 环境变量 → 仓库内置 的顺序找。
    """
    candidates = [given, os.environ.get("O2_OFFICIAL_DIR"), resolve_official_dir()]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser().resolve()
        if (path / "01_规则包" / "基础规则B001_3.0.json").exists():
            return path
    return None


def note(checks, name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return ok


def run_cli(*args, official, cwd):
    env = dict(os.environ, O2_OFFICIAL_DIR=str(official), PYTHONIOENCODING="utf-8")
    run = subprocess.run([sys.executable, "-B", str(PROJECT / "app.py"), *map(str, args)],
                         cwd=str(cwd), env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=180)
    if run.returncode != 0:
        raise CheckFailure("命令失败：%s\n%s%s" % (" ".join(map(str, args)), run.stdout, run.stderr))
    return run.stdout


def rule_texts(official):
    texts = {}
    for version, name in RULES:
        path = official / "01_规则包" / name
        if not path.exists():
            raise CheckFailure("缺少规则文件：%s" % path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        text = payload.get("rule_text")
        if not isinstance(text, str) or not text.strip():
            raise CheckFailure("规则文件没有 rule_text：%s" % path)
        texts[version] = text
    return texts


def unit(index, version):
    row = json.loads(json.dumps(UNIT_TEMPLATE))
    row["audit_unit_id"] = "check-iteration-unit-%d" % index
    row["rule_version"] = version
    return row


def write_inputs(root, units):
    rows = "\n".join(json.dumps(row, ensure_ascii=False) for row in units) + "\n"
    (root / "input.jsonl").write_text(rows, encoding="utf-8")
    return root / "input.jsonl"


def write_rules(root, texts):
    rows = [{"rule_id": "B001", "version": version, "rule_text": texts[version]}
            for version, _ in RULES]
    (root / "rules.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return root / "rules.jsonl"


def write_config(root, thresholds):
    config = {
        "mode": "team",
        "extractor": "src.evidence.ocr_full:extract",
        "judge": "team_a:judge",
        "annotator": "src.evidence.annotate_extractor:annotate",
        "iteration_decider": "team_a_iteration:decide",
        "rules": {"B001": {"thresholds_mm": {version: value for version, value in thresholds}}},
    }
    path = root / "config.json"
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def build(root, texts, thresholds, official):
    rules = write_rules(root, texts)
    config = write_config(root, thresholds)
    out = root / "baseline"
    run_cli("build", "--rules", rules, "--config", config, "--out", out, official=official, cwd=root)
    return out


def iterate(root, base, digest, units, proposals, official):
    input_path = write_inputs(root, units)
    items = [{"packet_id": "p%d" % (index + 1), "audit_unit_id": row["audit_unit_id"],
              "teacher_proposal": proposals[index], "teacher_source": "teacher"}
             for index, row in enumerate(units)]
    packet = {"schema_version": "1.3.1", "feedback_id": "check-iteration-feedback",
              "base_artifact_sha256": digest, "items": items}
    feedback = root / "feedback.json"
    feedback.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    candidate = root / "candidate"
    run_cli("iterate", "--base", base, "--feedback", feedback, "--input", input_path,
            "--out", candidate, official=official, cwd=root)
    report = json.loads((candidate / "iteration_report.json").read_text(encoding="utf-8"))
    return candidate, report, packet


def drift_check(root, official, protocol, texts, checks):
    """漂移基线 → 反馈修复 → 候选配置回到原文，且基线保持不变。"""
    units = [unit(1, "3.0"), unit(2, "3.1")]
    base = build(root, texts, (("3.0", 120), ("3.1", 100)), official)
    digest = protocol.path_digest(base)
    candidate, report, packet = iterate(
        root, base, digest, units, ["90 mm 的判定不对。", "90 mm 的判定不对。"], official)

    note(checks, "漂移基线产出 changed 候选", report.get("action") == "changed", report.get("action"))
    decisions = report.get("decisions") or []
    note(checks, "两条反馈都被采纳", [row.get("decision") for row in decisions] == ["accept", "accept"],
         [row.get("decision") for row in decisions])
    updates = report.get("changes") or []
    repaired = {}
    for change in updates:
        table = change.get("after_config", {}).get("rules", {}).get("B001", {}).get("thresholds_mm", {})
        repaired[change.get("rule_version")] = table.get(change.get("rule_version"))
    note(checks, "3.0 阈值校回 100", repaired.get("3.0") == 100, repaired.get("3.0"))
    note(checks, "3.1 阈值校回 80", repaired.get("3.1") == 80, repaired.get("3.1"))
    note(checks, "基线目录哈希未变", protocol.path_digest(base) == digest, digest[:12])

    # 契约校验 + 引用必须是原文子串（真实 artifact，而非测试里的合成 dict）。
    artifacts = load_artifacts(base, protocol)
    contexts = {row["audit_unit_id"]: row for row in units}
    _validate_decisions({"decisions": decisions,
                         "updates": [{"rule_id": change["rule_id"], "rule_version": change["rule_version"],
                                      "config": change["after_config"], "packet_ids": change["packet_ids"]}
                                     for change in updates]}, packet, contexts, artifacts)
    citations = [citation for row in decisions for citation in row.get("rule_citations") or []]
    inside = [citation.get("quote") in texts.get(citation.get("rule_version"), "")
              for citation in citations]
    note(checks, "引用逐字来自原文", bool(inside) and all(inside), "%d 条" % len(inside))

    # 结论翻转：90 mm 的附签在 3.1 下，配置 100 判 pass，校回 80 判 reject。
    cases = json.loads((PROJECT / "tests/fixtures/contracts/b001/cases.json").read_text(encoding="utf-8"))
    case = next(row for row in cases if row["name"] == "attached_tag_connection_observed")
    context = json.loads(json.dumps(case["context"]))
    context["rule_version"] = "3.1"
    context["metadata"]["package_longest_edge_mm"] = 90
    before = team_a.judge(json.loads(json.dumps(context)), json.loads(json.dumps(case["b_result"])),
                          artifacts[("B001", "3.1")])
    after_artifact = load_artifacts(candidate, protocol)[("B001", "3.1")]
    after = team_a.judge(json.loads(json.dumps(context)), json.loads(json.dumps(case["b_result"])),
                         after_artifact)
    flip = {"before": [before.get("verdict"), before.get("reason_code")],
            "after": [after.get("verdict"), after.get("reason_code")],
            "candidate_threshold": team_a._b001_thresholds(after_artifact, "3.1")}
    note(checks, "修复后 90 mm 附签由 pass 变 reject",
         flip["before"][0] == "pass" and flip["after"] == ["reject", "tag_not_allowed"], flip)
    note(checks, "候选 3.1 阈值是 80", flip["candidate_threshold"] == 80.0, flip["candidate_threshold"])
    return {"digest": digest, "decisions": decisions, "updates": updates, "flip": flip}


def conflict_check(root, official, protocol, texts, checks):
    """配置正确时提出与原文冲突的阈值改动：必须拒绝且候选不变。"""
    case_root = root / "conflict"
    case_root.mkdir(parents=True, exist_ok=True)
    units = [unit(3, "3.0")]
    base = build(case_root, texts, (("3.0", 100), ("3.1", 80)), official)
    digest = protocol.path_digest(base)
    candidate, report, _ = iterate(case_root, base, digest, units,
                                   ["建议把分界改成 120 毫米。"], official)
    decisions = report.get("decisions") or []
    note(checks, "与原文冲突的建议被拒绝",
         bool(decisions) and decisions[0].get("decision") == "reject",
         decisions[0].get("decision") if decisions else None)
    note(checks, "拒绝不产生配置变更", report.get("changes") == [], report.get("changes"))
    note(checks, "候选为 no_change", report.get("action") == "no_change", report.get("action"))
    same = ((base / "artifact_manifest.json").read_bytes()
            == (candidate / "artifact_manifest.json").read_bytes())
    note(checks, "候选 manifest 与基线逐字节相同", same)
    return {"action": report.get("action"), "decision": decisions[0].get("decision") if decisions else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description="校验 A 侧 iteration_decider 的链路行为")
    parser.add_argument("--official-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    parser.add_argument("--keep", action="store_true", help="保留临时目录")
    args = parser.parse_args(argv)

    try:
        official = official_dir_with_rules(args.official_dir)
    except Exception:
        official = None
    if official is None:
        report = {"status": "skipped", "passed": True,
                  "reason": "找不到官方资料包，无法读取 B001 规则原文",
                  "hint": "设置 O2_OFFICIAL_DIR 或传 --official-dir"}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    protocol = Protocol(official)
    checks = []
    temporary = Path(tempfile.mkdtemp(prefix="check-iteration-"))
    try:
        texts = rule_texts(official)
        drift = drift_check(temporary, official, protocol, texts, checks)
        conflict = conflict_check(temporary, official, protocol, texts, checks)
    except CheckFailure as error:
        report = {"status": "failed", "passed": False, "error": str(error), "checks": checks}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    finally:
        if args.keep:
            print("临时目录：%s" % temporary)
        else:
            shutil.rmtree(temporary, ignore_errors=True)

    failed = [row for row in checks if not row["ok"]]
    report = {"status": "checked", "passed": not failed, "checks": checks,
              "failed": [row["name"] for row in failed], "drift": drift, "conflict": conflict}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for row in checks:
            print("%s  %s%s" % ("[ok]" if row["ok"] else "[!!]", row["name"],
                                "" if row["ok"] else " -> %r" % (row["detail"],)))
        print("\n迭代决策链路：%s" % ("通过" if report["passed"] else "失败"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
