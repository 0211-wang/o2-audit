"""Extract the reason codes and fact keys a rule actually declares in team_a.py.

The SOP artifacts must stay consistent with the running judge: every code a rule
can return has to appear in that rule's SOP, and every code the SOP promises has
to exist in the implementation.  Both directions read this module, so
``tools/build_sop.py`` and ``tools/check_sop.py`` cannot drift apart.

Nothing here imports ``team_a``: the file is only read as text, so the tools also
run in CI where the OCR dependencies are absent.
"""

import io
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
TEAM_A_PATH = REPO_ROOT / "team_a.py"

_FUNCTION_START = re.compile(r"(?m)^def (?P<name>[A-Za-z_][A-Za-z0-9_]*)\(")

# _decision("<verdict>", "<applicability>", "<code>", ...)
_DECISION = re.compile(
    r'_decision\(\s*"(?P<verdict>pass|reject|ambiguous)"\s*,\s*"[a-z_]+"\s*,\s*"(?P<code>[a-z0-9_]+)"'
)
# _b001_result(_ITEM_REJECT, "<code>", ...)
_ITEM_RESULT = re.compile(
    r'_b001_result\(\s*_ITEM_(?P<verdict>PASS|REJECT|UNKNOWN)\s*,\s*"(?P<code>[a-z0-9_]+)"'
)
# _field_block(field, "<stem>", ..., absent_verdict="<verdict>")
_FIELD_BLOCK = re.compile(
    r'_field_block\(\s*[^,]+,\s*"(?P<stem>[a-z0-9_]+)"\s*,(?P<rest>[^)]*)\)'
)
_ABSENT_VERDICT = re.compile(r'absent_verdict="(?P<verdict>pass|reject|ambiguous)"')
_FIELD_BLOCK_SUFFIX = (
    ("_unreadable", "ambiguous"),
    ("_conflict", "ambiguous"),
    ("_unknown", "ambiguous"),
)

_SNAKE = re.compile(r'"([a-z][a-z0-9]*(?:_[a-z0-9]+)+)"')
_SINGLE_FACTS = ("model", "carrier", "marker")

# Protocol bookkeeping and adapter names that are not facts.
_NOT_FACTS = {
    "evidence_refs",
    "evidence_id",
    "evidence_text",
    "evidence_items",
    "material_id",
    "material_role",
    "object_id",
    "to_object_id",
    "from_object_id",
    "reason_code",
    "page_index",
    "rule_version",
    "rule_id",
    "unit_id",
    "execution_status",
    "artifact_version",
    "not_applicable",
    "not_submitted",
    "rule_not_applicable",
    "rule_not_implemented",
    "invalid_evidence_id",
    "team_a",
    "team_a_graphics",
    "evidence_basis",
    "opening_cut_lines",
    "opening_edges",
    "opening_face",
    "material_context",
    "relative_path",
    "declared_metadata",
    "package_photos",
    "tag_photos",
    "product_photos",
    "instruction_photos",
    "certificate_pages",
    "video_frames",
    "human_review",
    "graphics_evidence_unavailable",
}


def load_source():
    return TEAM_A_PATH.read_text(encoding="utf-8")


def function_spans(source=None):
    """Map every top-level function name to its source span, in file order."""
    text = source if source is not None else load_source()
    matches = list(_FUNCTION_START.finditer(text))
    spans = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        spans[match.group("name")] = text[match.start():end]
    return spans


def rule_of(handler_name):
    """``_judge_r013`` -> ``R013``; ``_judge_b001`` -> ``B001``."""
    return handler_name[len("_judge_"):].upper()


# Generic plumbing: following it would drag protocol bookkeeping into the fact
# list of every rule.
_INFRA = {
    "judge",
    "_error_result",
    "_ar_result",
    "_decision",
    "_field_block",
    "_b001_result",
    "_item",
    "_evidence_refs",
    "_evidence_sort_key",
    "_reference_id",
    "_has_status",
    "_nonblank",
    "_first",
    "_metadata_value",
}


def rule_functions(rule_id, spans):
    """The handler plus the fact-reading helpers it calls (transitively).

    Helpers are named by concern (``_component_pair_facts``, ``_field_boxes``),
    not only by rule, so the closure follows local functions; other rules'
    ``_judge_*`` entry points and the generic plumbing in ``_INFRA`` are skipped.
    """
    handler = "_judge_" + rule_id.lower()
    chosen = {}
    queue = [handler]
    while queue:
        name = queue.pop(0)
        if name in chosen or name not in spans or name in _INFRA:
            continue
        chosen[name] = spans[name]
        for called in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", spans[name]):
            if called == name or (called.startswith("_judge_") and called != handler):
                continue
            queue.append(called)
    return list(chosen.items())


def codes_in(span):
    """Reason codes declared in one function body, as ``{code: set(verdicts)}``."""
    found = {}

    def add(code, verdict):
        found.setdefault(code, set()).add(verdict)

    for match in _DECISION.finditer(span):
        add(match.group("code"), match.group("verdict"))
    for match in _ITEM_RESULT.finditer(span):
        add(match.group("code"), match.group("verdict").lower())
    for match in _FIELD_BLOCK.finditer(span):
        stem = match.group("stem")
        absent = _ABSENT_VERDICT.search(match.group("rest"))
        absent_verdict = absent.group("verdict") if absent else "reject"
        for suffix, verdict in _FIELD_BLOCK_SUFFIX:
            add(stem + suffix, verdict)
        add(stem + "_missing", absent_verdict)
    return found


def facts_in(span, codes):
    names = {match.group(1) for match in _SNAKE.finditer(span)}
    for single in _SINGLE_FACTS:
        if '"%s"' % single in span:
            names.add(single)
    return {name for name in names if name not in _NOT_FACTS and name not in codes}


def declared_codes(rule_id, spans=None, source=None):
    """Sorted ``[{code, verdicts}]`` for one rule, across its whole function group."""
    spans = spans if spans is not None else function_spans(source)
    merged = {}
    for _, span in rule_functions(rule_id, spans):
        for code, verdicts in codes_in(span).items():
            merged.setdefault(code, set()).update(verdicts)
    return [{"code": code, "verdicts": sorted(verdicts)} for code, verdicts in sorted(merged.items())]


def extract(source=None):
    """Return ``{rule_id: {"functions", "codes", "facts"}}`` for every rule with a handler."""
    text = source if source is not None else load_source()
    spans = function_spans(text)
    rules = {}
    for name in spans:
        if not name.startswith("_judge_"):
            continue
        rules[rule_of(name)] = name
    # Every reason code declared anywhere, so facts never include one.
    all_codes = set()
    for name, span in spans.items():
        all_codes.update(codes_in(span))
    result = {}
    for rule_id, handler in sorted(rules.items()):
        functions = rule_functions(rule_id, spans)
        codes = declared_codes(rule_id, spans)
        facts = set()
        for _, span in functions:
            facts.update(facts_in(span, all_codes))
        result[rule_id] = {
            "handler": handler,
            "functions": [name for name, _ in functions],
            "codes": codes,
            "facts": sorted(facts),
        }
    return result


def main():
    data = extract()
    print("rules with handlers:", len(data))
    for rule_id in sorted(data):
        entry = data[rule_id]
        codes = ", ".join(item["code"] for item in entry["codes"])
        print("%s %-14s codes=%2d" % (rule_id, entry["handler"], len(entry["codes"])))
        print("    codes:", codes)
        print("    facts:", ", ".join(entry["facts"]) or "(none)")


if __name__ == "__main__":
    main()
