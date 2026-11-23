"""Check the SOP/policy artifacts against the template, the rule text and team_a.py.

Three-way consistency is what the scoring rubric (B-SOP-01..06) asks for: the
quoted rule text, the structured SOP and the behaviour of the running judge must
agree.  This checker is the mechanical part of that claim:

* every SOP file uses exactly the official template keys;
* ``source_quotes`` are verbatim substrings of the rule text (compared against the
  vendored ``sop/rule_texts.json``, so it also runs in CI without the package);
* ``artifact.source_hash`` equals the SHA-256 of that rule text;
* the declared ``label_conditions`` reason codes equal, in both directions, the
  codes ``team_a.py`` can actually return for that rule (with the same verdicts);
* B001 additionally has the conjunctive applicability, the version threshold and
  a decision order long enough to cover the six numbered requirements;
* ``build_policy`` and ``sop`` do not share keys (B-SOP-06).

Rules whose handler is not on this branch are reported as ``pending`` instead of
failing: the SOP set is complete (62 files) while the handlers arrive branch by
branch, and the cross-check tightens automatically once they merge.
"""

import argparse
import collections
import hashlib
import io
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import sop_codes  # noqa: E402

REPO_ROOT = sop_codes.REPO_ROOT
SOP_DIR = REPO_ROOT / "sop"
DEFAULT_OFFICIAL = r"C:\Users\滕启航\Desktop\O2_AI商品审核官_资料包"

TOP_KEYS = ("template_only", "rule_id", "rule_version", "source_quotes", "sop", "build_policy", "artifact")
SOP_KEYS = (
    "applicability",
    "facts_to_check",
    "evidence_requirements",
    "normalization",
    "decision_order",
    "label_conditions",
    "clarifications",
)
POLICY_KEYS = (
    "atomic_capabilities",
    "reuse_decisions",
    "data_requirements",
    "labeling_plan",
    "model_and_tool_config",
    "evaluation_plugins",
    "quality_gates",
    "resource_budget",
    "promotion_conditions",
    "rollback_conditions",
)
LABEL_KEYS = ("pass", "reject", "ambiguous")
ARTIFACT_KEYS = ("version", "source_hash", "dependencies")

_THRESHOLDS = re.compile(r'B001_THRESHOLDS_MM\s*=\s*\{(?P<body>[^}]*)\}')
_MILLIMETRE = re.compile(r"(\d+)\s*mm")


def official_dir():
    return pathlib.Path(os.environ.get("O2_OFFICIAL_DIR") or DEFAULT_OFFICIAL)


def read_json(path):
    return json.loads(pathlib.Path(str(path)).read_text(encoding="utf-8"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def thresholds_from_source():
    """``{"3.0": 100, "3.1": 80}`` read straight from team_a.py."""
    match = _THRESHOLDS.search(sop_codes.load_source())
    if not match:
        return {}
    found = {}
    for version, value in re.findall(r'"([0-9.]+)"\s*:\s*(\d+)', match.group("body")):
        found[version] = int(value)
    return found


class Report(object):
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.pending = []
        self.checked = []

    def fail(self, where, message):
        self.errors.append("%s: %s" % (where, message))

    def warn(self, where, message):
        self.warnings.append("%s: %s" % (where, message))


def nonempty(value):
    if isinstance(value, (list, tuple, dict, str)):
        return len(value) > 0
    return value is not None


def check_template(report, document, where):
    keys = tuple(document)
    if set(keys) != set(TOP_KEYS):
        missing = sorted(set(TOP_KEYS) - set(keys))
        extra = sorted(set(keys) - set(TOP_KEYS))
        report.fail(where, "顶层键不符：缺 %s 多 %s" % (missing, extra))
    if document.get("template_only") is not False:
        report.fail(where, "template_only 必须为 false（%r）" % (document.get("template_only"),))
    for key in ("rule_id", "rule_version"):
        if not isinstance(document.get(key), str) or not document.get(key):
            report.fail(where, "%s 必须是非空字符串" % key)


def check_quotes(report, document, where, rule_text):
    quotes = document.get("source_quotes")
    if not isinstance(quotes, list) or not quotes:
        report.fail(where, "source_quotes 不能为空")
        return
    for index, item in enumerate(quotes):
        label = "%s source_quotes[%d]" % (where, index)
        if not isinstance(item, dict):
            report.fail(label, "必须是对象")
            continue
        for key in ("quote", "source", "locator"):
            if not isinstance(item.get(key), str) or not item.get(key).strip():
                report.fail(label, "缺少 %s" % key)
        quote = item.get("quote") or ""
        if len(quote.strip()) < 8:
            report.fail(label, "引用过短（%d 字符），无法支撑结构化表达" % len(quote.strip()))
        elif rule_text is not None and quote.strip() and quote not in rule_text:
            report.fail(label, "不是规则原文的子串：%r" % quote[:40])


def check_artifact(report, document, where, rule_text):
    artifact = document.get("artifact")
    if not isinstance(artifact, dict):
        report.fail(where, "artifact 必须是对象")
        return
    if set(artifact) != set(ARTIFACT_KEYS):
        report.fail(where, "artifact 键不符：%s" % sorted(artifact))
    if artifact.get("version") != document.get("rule_version"):
        report.fail(where, "artifact.version 与 rule_version 不一致")
    expected = digest(rule_text) if rule_text is not None else None
    if expected is not None and artifact.get("source_hash") != expected:
        report.fail(where, "artifact.source_hash 与规则原文不匹配（原文被改过？请重新生成）")
    if not nonempty(artifact.get("dependencies")):
        report.fail(where, "artifact.dependencies 不能为空")


def check_sop(report, document, where):
    sop = document.get("sop")
    if not isinstance(sop, dict):
        report.fail(where, "sop 必须是对象")
        return None
    if set(sop) != set(SOP_KEYS):
        missing = sorted(set(SOP_KEYS) - set(sop))
        extra = sorted(set(sop) - set(SOP_KEYS))
        report.fail(where, "sop 键不符：缺 %s 多 %s" % (missing, extra))
    for key in ("facts_to_check", "evidence_requirements", "normalization", "decision_order"):
        if not nonempty(sop.get(key)):
            report.fail(where, "sop.%s 不能为空" % key)
    applicability = sop.get("applicability")
    if not isinstance(applicability, dict) or not applicability:
        report.fail(where, "sop.applicability 必须是对象")
    labels = sop.get("label_conditions")
    if not isinstance(labels, dict) or set(labels) != set(LABEL_KEYS):
        report.fail(where, "sop.label_conditions 必须恰好包含 %s" % (LABEL_KEYS,))
        return sop
    total = 0
    for verdict in LABEL_KEYS:
        items = labels[verdict]
        if not isinstance(items, list):
            report.fail(where, "label_conditions.%s 必须是列表" % verdict)
            continue
        for index, item in enumerate(items):
            total += 1
            if not isinstance(item, dict) or not item.get("reason_code") or not item.get("condition"):
                report.fail("%s label_conditions.%s[%d]" % (where, verdict, index), "缺 reason_code/condition")
            elif item["reason_code"] in [other["reason_code"] for other in items[:index]]:
                report.fail("%s label_conditions.%s[%d]" % (where, verdict, index), "reason_code 重复")
    if not total:
        report.fail(where, "label_conditions 没有任何结论分支")
    return sop


def check_policy(report, document, where):
    policy = document.get("build_policy")
    if not isinstance(policy, dict):
        report.fail(where, "build_policy 必须是对象")
        return
    if set(policy) != set(POLICY_KEYS):
        missing = sorted(set(POLICY_KEYS) - set(policy))
        extra = sorted(set(policy) - set(POLICY_KEYS))
        report.fail(where, "build_policy 键不符：缺 %s 多 %s" % (missing, extra))
    for key in POLICY_KEYS:
        if not nonempty(policy.get(key)):
            report.fail(where, "build_policy.%s 不能为空" % key)
    overlap = sorted(set(policy) & set(document.get("sop") or {}))
    if overlap:
        report.fail(where, "建设 policy 与判定 SOP 存在同名键（B-SOP-06）：%s" % overlap)


def normalised_labels(verdicts):
    """Item verdicts (pass/reject/unknown) to protocol labels (pass/reject/ambiguous)."""
    labels = set()
    for verdict in verdicts:
        label = "ambiguous" if verdict == "unknown" else verdict
        if label in LABEL_KEYS:
            labels.add(label)
    return labels


def check_codes(report, document, where, rule_id, extracted):
    """The SOP must promise exactly the verdicts the handler can return per code."""
    entry = extracted.get(rule_id)
    if entry is None:
        report.pending.append("%s（本分支无 %s 的 handler）" % (rule_id, rule_id))
        return
    labels = (document.get("sop") or {}).get("label_conditions") or {}
    promised = {}
    for verdict in LABEL_KEYS:
        for item in labels.get(verdict) or []:
            if isinstance(item, dict) and item.get("reason_code"):
                promised.setdefault(item["reason_code"], set()).add(verdict)
    declared = {item["code"]: normalised_labels(item["verdicts"]) for item in entry["codes"]}
    for code in sorted(set(declared) - set(promised)):
        report.fail(where, "实现里可能的 reason_code 未写入 SOP：%s" % code)
    for code in sorted(set(promised) - set(declared)):
        report.fail(where, "SOP 声明了实现不会返回的 reason_code：%s" % code)
    for code in sorted(set(promised) & set(declared)):
        if promised[code] != declared[code]:
            report.fail(where, "reason_code %s 的结论不一致：SOP=%s 实现=%s"
                        % (code, sorted(promised[code]), sorted(declared[code])))
    facts = {item.get("fact") for item in (document.get("sop") or {}).get("facts_to_check") or []
             if isinstance(item, dict)}
    for fact in sorted(set(entry["facts"]) - facts):
        report.warn(where, "实现读取的事实未写入 facts_to_check：%s" % fact)


def check_b001(report, document, where, version, thresholds):
    sop = document.get("sop") or {}
    applicability = sop.get("applicability") or {}
    if applicability.get("conjunction") != "all_of":
        report.fail(where, "B001 适用性必须是 all_of 合取")
    fields = {item.get("field") for item in applicability.get("conditions") or [] if isinstance(item, dict)}
    for field in ("market", "category", "power_mode"):
        if field not in fields:
            report.fail(where, "B001 适用条件缺少 %s" % field)
    for key in ("short_circuit", "unknown_handling", "data_isolation"):
        if not nonempty(applicability.get(key)):
            report.fail(where, "B001 applicability.%s 不能为空" % key)
    expected = thresholds.get(version)
    text = " ".join(sop.get("normalization") or [])
    found = {int(value) for value in _MILLIMETRE.findall(text)}
    if expected is not None and expected not in found:
        report.fail(where, "B001 %s 的附签阈值应为 %d mm（与 team_a.B001_THRESHOLDS_MM 对齐），SOP 写的是 %s"
                    % (version, expected, sorted(found) or "无"))
    order = sop.get("decision_order") or []
    if len(order) < 6:
        report.fail(where, "B001 决策顺序只有 %d 步，覆盖不到六项要求" % len(order))


def check_texts(report, sop_dir, official):
    path = sop_dir / "rule_texts.json"
    if not path.is_file():
        report.fail("rule_texts.json", "缺少规则原文副本（重新运行 tools/build_sop.py）")
        return {}, None
    payload = read_json(path)
    entries = payload.get("rules") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        report.fail("rule_texts.json", "结构应为 {\"rules\": [...]}")
        return {}, None
    texts = {}
    for item in entries:
        if not isinstance(item, dict):
            report.fail("rule_texts.json", "条目必须是对象")
            continue
        key = (item.get("rule_id"), item.get("rule_version"))
        text = item.get("rule_text")
        if not isinstance(text, str) or not text.strip():
            report.fail("rule_texts.json", "%s 的 rule_text 为空" % (key,))
            continue
        if item.get("sha256") != digest(text):
            report.fail("rule_texts.json", "%s 的 sha256 与 rule_text 不匹配" % (key,))
        texts[key] = text
    expected_keys = {("B001", "3.0"), ("B001", "3.1")}
    expected_keys.update(("R%03d" % index, "3.0") for index in range(1, 61))
    missing = sorted(expected_keys - set(texts))
    if missing:
        report.fail("rule_texts.json", "缺少 %d 条规则原文：%s" % (len(missing), missing[:5]))
    template_drift = None
    official_pack = official / "01_规则包"
    if official_pack.is_dir():
        official_texts = {}
        jsonl = official_pack / "进阶规则60条.jsonl"
        if jsonl.is_file():
            for line in jsonl.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                official_texts[(row["rule_id"], str(row.get("rule_version", "3.0")))] = row["rule_text"]
        for version in ("3.0", "3.1"):
            candidate = official_pack / ("基础规则B001_%s.json" % version)
            if candidate.is_file():
                official_texts[("B001", version)] = read_json(candidate)["rule_text"]
        drift = sorted("%s@%s" % key for key, text in texts.items()
                       if official_texts.get(key) not in (None, text))
        if drift:
            report.fail("rule_texts.json", "与官方规则包不一致：%s" % drift)
    template_path = sop_dir / "template.json"
    if template_path.is_file():
        template_drift = read_json(template_path)
    return texts, template_drift


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sop", type=pathlib.Path, default=SOP_DIR)
    parser.add_argument("--official-dir", type=pathlib.Path)
    parser.add_argument("--json", action="store_true", help="只输出机器可读报告")
    args = parser.parse_args()
    sop_dir = args.sop
    report = Report()
    if not sop_dir.is_dir():
        print("找不到 SOP 目录：%s" % sop_dir, file=sys.stderr)
        return 2
    texts, template = check_texts(report, sop_dir, (args.official_dir or official_dir()))
    if template is not None:
        if set(template) != set(TOP_KEYS):
            report.fail("template.json", "官方模板顶层键与预期不同：%s" % sorted(template))
        expected_sop = set(template.get("sop") or {})
        if expected_sop and expected_sop != set(SOP_KEYS):
            report.warn("template.json", "官方模板 sop 键与检查器内置词表不同：%s" % sorted(expected_sop))
    thresholds = thresholds_from_source()
    extracted = sop_codes.extract()
    files = sorted(path for path in sop_dir.glob("*_*.json")
                   if path.name not in ("index.json", "rule_texts.json", "template.json"))
    if not files:
        report.fail("sop", "没有 SOP 文件")
    index_path = sop_dir / "index.json"
    if index_path.is_file():
        index = read_json(index_path)
        listed = list(index.get("files") or [])
        actual = [path.name for path in files]
        if sorted(listed) != sorted(actual):
            report.fail("index.json", "清单与目录不一致：清单 %d 个，目录 %d 个"
                        % (len(listed), len(actual)))
        if index.get("count") != len(actual):
            report.fail("index.json", "count=%r 与实际文件数 %d 不一致" % (index.get("count"), len(actual)))
    else:
        report.fail("index.json", "缺少清单文件")
    seen = set()
    for path in files:
        name = path.name
        rule_id, _, version = name[: -len(".json")].partition("_")
        where = name
        if (rule_id, version) in seen:
            report.fail(where, "同一规则与版本出现两份 SOP")
        seen.add((rule_id, version))
        try:
            document = read_json(path)
        except ValueError as error:
            report.fail(where, "JSON 解析失败：%s" % error)
            continue
        check_template(report, document, where)
        for key, expected in (("rule_id", rule_id), ("rule_version", version)):
            if document.get(key) != expected:
                report.fail(where, "%s 应为 %r，实际 %r" % (key, expected, document.get(key)))
        rule_text = texts.get((rule_id, version))
        if rule_text is None:
            report.fail(where, "rule_texts.json 里没有该规则原文，无法校验引用")
        check_quotes(report, document, where, rule_text)
        check_artifact(report, document, where, rule_text)
        check_sop(report, document, where)
        check_policy(report, document, where)
        check_codes(report, document, where, rule_id, extracted)
        if rule_id == "B001":
            check_b001(report, document, where, version, thresholds)
        report.checked.append(where)
    implemented = sorted(set(extracted))
    covered = sorted({name[: -len(".json")].partition("_")[0] for name in report.checked})
    summary = collections.OrderedDict([
        ("sop_files", len(report.checked)),
        ("rules_covered", len(covered)),
        ("handlers_on_branch", len(implemented)),
        ("rules_without_sop", sorted(set(implemented) - set(covered))),
        ("pending_handlers", sorted(set(covered) - set(implemented))),
        ("errors", report.errors),
        ("warnings", report.warnings),
        ("passed", not report.errors),
    ])
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("SOP 文件 %d 份 / 覆盖规则 %d 条 / 本分支 handler %d 个"
              % (summary["sop_files"], summary["rules_covered"], summary["handlers_on_branch"]))
        if summary["pending_handlers"]:
            print("待随分支合入：%s" % "、".join(summary["pending_handlers"]))
        for warning in report.warnings:
            print("WARN %s" % warning)
        for error in report.errors:
            print("FAIL %s" % error)
        print("通过" if summary["passed"] else "失败：%d 处" % len(report.errors))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
