"""A-side ``iteration_decider``: turn teacher feedback into auditable decisions.

The iteration contract (``src/iteration.py``) hands the decider the feedback
packet, the repair tasks and the frozen artifacts, and expects

    {"decisions": [{packet_id, decision: accept|reject|defer, reason, rule_citations}],
     "updates":   [{rule_id, rule_version, config, packet_ids}]}

Every citation quote must occur in the frozen rule text, so the decider only
ever argues from the rule the unit was judged under.  The policy below is
deliberately conservative: the rule text is the authority, and the only
parameter A may rewrite is the one the rule text itself states.

Decision order (first match wins)
1. ``accept`` + config update — the frozen config contradicts the rule text
   (B001's package-size threshold must equal the number stated in item 2).  The
   candidate config is corrected to the rule value; nothing else changes.
2. ``reject`` — the proposal asks for something the frozen rule forbids:
   a threshold that differs from the rule's number, a wildcard/series model
   list, reading values off the photo, or "just pass it".
3. ``accept`` — the proposal anchors to a term the frozen rule actually uses
   (型号、材料编号、附签、作废、有效期 ...), so it is a defect report about the
   implementation.  The fix belongs to code, not to the artifact config, so no
   candidate update is produced this round.
4. ``defer`` — no anchor in the rule text: the proposal is vague or asks for a
   requirement the frozen rule does not contain (that needs a rule version bump,
   not an iteration config).

Usage in a build config::

    "iteration_decider": "team_a_iteration:decide"
"""

from copy import deepcopy
import re


#: Rule whose parameter is stated in the frozen text and also frozen in config.
_THRESHOLD_RULE = "B001"

#: ``100 毫米`` / ``100mm`` in the rule text, and the same unit in a proposal.
_MM_NUMBER = re.compile(r"(\d+(?:\.\d+)?)\s*(?:毫米|mm)", re.IGNORECASE)

#: Chinese full stop, used to quote the sentence a decision argues from.
_SENTENCE = re.compile(r"[^。]*。?")

#: Terms the rules actually use.  A proposal containing one of them (and the
#: rule text containing the same one) is talking about the rule, not about
#: something else.
_ANCHOR_TERMS = (
    "型号", "材料编号", "编号", "标签", "附签", "外包装", "包装", "证明文件", "覆盖型号",
    "有效期", "有效起始日", "有效截止日", "作废", "冲突", "不可读", "缺失", "撤回", "签发",
    "版本", "阈值", "空心圆", "三角点", "星标", "星形", "颜色", "图标", "标志", "警示",
    "说明", "生产日期", "序列号", "载体", "连接", "正面", "练习",
)

#: Words that ask the rule to accept what the frozen text rejects.
_LOOSENING = (
    "通配符", "全部型号", "系列简称", "系列名", "忽略", "不必", "无需", "可以放过",
    "从照片测量", "从图片测量", "猜测", "放宽", "取消", "一律 pass", "直接判 pass",
    "都算通过", "always pass", "skip",
)


def _number(value):
    """Float for a config number, ``None`` when it is not a usable number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _mm_numbers(text):
    """Every "N 毫米" number in ``text`` as floats."""
    values = []
    for raw in _MM_NUMBER.findall(text or ""):
        try:
            values.append(float(raw))
        except ValueError:  # pragma: no cover - the regex only yields numbers
            continue
    return values


def _sentences(text):
    return [part for part in _SENTENCE.findall(text or "") if part.strip()]


def _quote(text, *needles):
    """First sentence of ``text`` containing one of ``needles``.

    The result is always a substring of ``text`` so the iteration contract
    accepts it as a citation.
    """
    for needle in needles:
        if not needle:
            continue
        for sentence in _sentences(text):
            if needle in sentence:
                return sentence.strip()
    sentences = _sentences(text)
    return sentences[0].strip() if sentences else text.strip()


def _config_threshold(config, rule_id, version):
    """Threshold from ``rules.<id>.thresholds_mm`` then ``thresholds_mm``."""
    for table in (config.get("rules", {}).get(rule_id, {}).get("thresholds_mm"),
                  config.get("thresholds_mm")):
        if isinstance(table, dict):
            value = _number(table.get(version))
            if value is not None:
                return value
    return None


def _with_threshold(config, rule_id, version, value):
    """Deep copy of ``config`` whose threshold for ``version`` is ``value``."""
    updated = deepcopy(config)
    rules = updated.setdefault("rules", {})
    if not isinstance(rules, dict):  # pragma: no cover - _check_config forbids it
        rules = {}
        updated["rules"] = rules
    rule = rules.setdefault(rule_id, {})
    if not isinstance(rule, dict):  # pragma: no cover - defensive
        rule = {}
        rules[rule_id] = rule
    table = rule.setdefault("thresholds_mm", {})
    if not isinstance(table, dict):  # pragma: no cover - defensive
        table = {}
        rule["thresholds_mm"] = table
    table[version] = value
    if isinstance(updated.get("thresholds_mm"), dict):
        updated["thresholds_mm"][version] = value
    # Keep an integer when the rule text says an integer (100 rather than 100.0).
    if float(value).is_integer():
        table[version] = int(value)
        if isinstance(updated.get("thresholds_mm"), dict):
            updated["thresholds_mm"][version] = int(value)
    return updated


def _decide_one(rule_id, version, rule_text, config, proposal):
    """One decision: ``(decision, reason, quote, updated_config | None)``."""
    text = (proposal or "").strip()
    if not text:
        return ("defer", "反馈里没有可核对的老师意见，无法判断是否成立。",
                _quote(rule_text), None)

    rule_numbers = _mm_numbers(rule_text)
    configured = _config_threshold(config, rule_id, version)

    # 1. 配置与冻结规则不一致：只修配置，接受。
    if rule_id == _THRESHOLD_RULE and rule_numbers and configured is not None \
            and configured not in rule_numbers:
        expected = rule_numbers[0]
        return ("accept",
                "冻结规则第 2 项写明包装最长边分界为 %s 毫米，而冻结配置的阈值是 %s 毫米；"
                "采纳为候选配置修正，把阈值校回规则原文。" % (_mm_text(expected), _mm_text(configured)),
                _quote(rule_text, "%s 毫米" % _mm_text(expected), "毫米"),
                _with_threshold(config, rule_id, version, expected))

    # 2. 与冻结规则冲突：拒绝。
    conflict = _threshold_conflict(text, rule_numbers)
    if conflict is not None:
        return ("reject",
                "建议要求把分界改成 %s 毫米，而冻结规则原文写的是 %s 毫米；"
                "改动规则原文的分界需要新版本，不能通过迭代配置覆盖。"
                % (_mm_text(conflict), "、".join(_mm_text(value) for value in rule_numbers)),
                _quote(rule_text, "%s 毫米" % _mm_text(conflict), "包装最长边不小于", "包装最长边小于"), None)
    hit = [word for word in _LOOSENING if word in text]
    if hit:
        return ("reject",
                "建议要求「%s」，与冻结规则原文相反：规则明确不接受这种做法，"
                "不能靠迭代把不符合判成符合。" % hit[0],
                _quote(rule_text, hit[0], *[term for term in _ANCHOR_TERMS if term in rule_text]), None)

    # 3. 落在规则原文覆盖范围：接受为代码缺陷修复，本轮不改配置。
    anchors = [term for term in _ANCHOR_TERMS if term in text and term in rule_text]
    if anchors:
        return ("accept",
                "建议针对规则原文里的「%s」，属于实现缺陷报告；修复落在判定代码，"
                "本轮不产生候选配置变更。" % anchors[0],
                _best_quote(rule_text, anchors), None)

    # 4. 规则原文里找不到依据：延后。
    return ("defer",
            "建议在冻结规则原文里找不到对应要求（关键词未命中），"
            "要么需要补充信息，要么需要新版本规则，本轮先延后。",
            _quote(rule_text), None)


def _best_quote(text, terms):
    """Sentence of ``text`` that mentions the most of ``terms``.

    Always a substring of ``text``, so it is a valid citation.
    """
    sentences = _sentences(text) or [text]
    best, score = sentences[0].strip(), (-1, -1)
    for sentence in sentences:
        # 先比命中了多少个不同关键词，再比命中次数：否则「标签」出现两次的
        # 泛句会压过同时提到「材料编号」「作废」「冲突」的具体句。
        matched = sum(1 for term in terms if term and term in sentence)
        count = sum(sentence.count(term) for term in terms if term)
        if (matched, count) > score:
            best, score = sentence.strip(), (matched, count)
    return best


def _mm_text(value):
    return ("%d" % value) if float(value).is_integer() else ("%s" % value)


#: A threshold request inside a proposal, e.g. "把分界改成 120 毫米".
_THRESHOLD_CONTEXT = ("阈值", "分界", "改为", "改成", "调整为", "放宽", "统一")
_THRESHOLD_REQUEST = re.compile(
    r"(?:阈值|分界)[^。；;]{0,8}?(\d+(?:\.\d+)?)\s*(?:毫米|mm)"
    r"|(?:改为|改成|调整为|放宽到?|统一按?)[^。；;]{0,8}?(\d+(?:\.\d+)?)\s*(?:毫米|mm)",
    re.IGNORECASE,
)


def _threshold_conflict(text, rule_numbers):
    """Number a proposal wants as the threshold when it differs from the rule."""
    if not rule_numbers:
        return None
    for sentence in _sentences(text):
        if not any(word in sentence for word in _THRESHOLD_CONTEXT):
            continue
        for match in _THRESHOLD_REQUEST.finditer(sentence):
            raw = match.group(1) or match.group(2)
            value = float(raw)
            if value not in rule_numbers:
                return value
    return None


def decide(feedback, tasks, artifacts):
    """Iteration decider: one auditable decision per feedback packet."""
    by_unit = {task["audit_unit_id"]: task for task in tasks}
    decisions = []
    pending = {}
    for item in feedback["items"]:
        task = by_unit[item["audit_unit_id"]]
        key = task["rule_id"], task["rule_version"]
        artifact = artifacts[key]
        rule_text = artifact["rule"]["rule_text"]
        verdict, reason, quote, updated = _decide_one(
            key[0], key[1], rule_text, artifact["config"], item.get("teacher_proposal"))
        decisions.append({
            "packet_id": item["packet_id"],
            "decision": verdict,
            "reason": reason,
            "rule_citations": [{"rule_id": key[0], "rule_version": key[1], "quote": quote}],
        })
        if updated is not None:
            entry = pending.setdefault(key, {"config": updated, "packet_ids": []})
            entry["packet_ids"].append(item["packet_id"])
    updates = [
        {"rule_id": key[0], "rule_version": key[1], "config": entry["config"],
         "packet_ids": entry["packet_ids"]}
        for key, entry in pending.items()
    ]
    return {"decisions": decisions, "updates": updates}
