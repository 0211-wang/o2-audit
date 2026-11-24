"""Build feedback candidates without changing the frozen baseline."""

from copy import deepcopy
import shutil

from .artifacts import (
    _artifact_version, _check_config, _inspect_path, _json_bytes, _read_bytes,
    load_artifacts, write_artifact_companions,
)
from .pipeline import _import_adapter


def _validate_decisions(result, feedback, contexts, artifacts):
    if not isinstance(result, dict) or set(result) != {"decisions", "updates"}:
        raise ValueError("Iteration adapter must return decisions and updates")
    if not isinstance(result["decisions"], list) or not isinstance(result["updates"], list):
        raise ValueError("decisions and updates must be arrays")
    packets = {item["packet_id"]: item for item in feedback["items"]}
    decisions = {}
    for decision in result["decisions"]:
        if not isinstance(decision, dict):
            raise ValueError("Invalid iteration decision")
        packet_id = decision.get("packet_id")
        if not isinstance(packet_id, str) or packet_id not in packets or packet_id in decisions:
            raise ValueError("Unknown or duplicate decision packet_id")
        if decision.get("decision") not in ("accept", "reject", "defer"):
            raise ValueError("Invalid feedback decision")
        reason = decision.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Each feedback decision needs a reason")
        task = contexts[packets[packet_id]["audit_unit_id"]]
        key = task["rule_id"], task["rule_version"]
        citations = decision.get("rule_citations")
        if not isinstance(citations, list) or not citations:
            raise ValueError("Each feedback decision needs rule citations")
        for citation in citations:
            if not isinstance(citation, dict) or (citation.get("rule_id"), citation.get("rule_version")) != key:
                raise ValueError("Citation rule/version differs from the feedback task")
            quote = citation.get("quote")
            if not isinstance(quote, str) or not quote.strip() or quote not in artifacts[key]["rule"]["rule_text"]:
                raise ValueError("Citation quote must occur in the frozen rule text")
        decisions[packet_id] = decision
    if set(decisions) != set(packets):
        raise ValueError("Every feedback packet requires exactly one decision")

    updates = {}
    for update in result["updates"]:
        if not isinstance(update, dict) or set(update) != {"rule_id", "rule_version", "config", "packet_ids"}:
            raise ValueError("Invalid candidate config update")
        key = update["rule_id"], update["rule_version"]
        if not all(isinstance(part, str) for part in key) or key not in artifacts or key in updates:
            raise ValueError("Unknown or duplicate candidate rule/version")
        _check_config(update["config"])
        ids = update["packet_ids"]
        if not isinstance(ids, list) or not ids or any(not isinstance(pid, str) for pid in ids):
            raise ValueError("Candidate update must identify its accepted feedback")
        for pid in ids:
            if pid not in decisions or decisions[pid]["decision"] != "accept":
                raise ValueError("Candidate changes require accepted feedback")
            task = contexts[packets[pid]["audit_unit_id"]]
            if (task["rule_id"], task["rule_version"]) != key:
                raise ValueError("Candidate change belongs to a different feedback rule")
        updates[key] = update
    return decisions, updates


def iterate(args, protocol):
    base = args.base.resolve()
    out = args.out.absolute()
    _inspect_path(args.base)
    _inspect_path(out.parent, missing_ok=True)
    if out.resolve().is_relative_to(base):
        raise ValueError("Candidate output must be outside the baseline directory")
    if out.exists() or out.is_symlink():
        raise ValueError(f"Candidate output already exists: {out}")
    base_digest = protocol.path_digest(base)
    artifacts = load_artifacts(base, protocol)
    feedback = protocol.strict_loads(_read_bytes(args.feedback, limit=64 * 1024 * 1024).decode("utf-8"))
    issues = protocol.feedback_errors(feedback)
    if issues:
        raise ValueError(f"Invalid feedback packet: {issues}")
    if feedback["base_artifact_sha256"] != base_digest:
        raise ValueError("Feedback does not match the baseline root SHA-256")

    contexts = {}
    for context in protocol.read_rows(args.input, missing_ok=False):
        issues = protocol.input_errors(context)
        if issues or context["audit_unit_id"] in contexts:
            raise ValueError(f"Invalid or duplicate repair input: {issues}")
        contexts[context["audit_unit_id"]] = context
    packet_ids = set()
    for item in feedback["items"]:
        if item["packet_id"] in packet_ids or item["audit_unit_id"] not in contexts:
            raise ValueError("Duplicate feedback packet or unknown repair unit")
        packet_ids.add(item["packet_id"])
        task = contexts[item["audit_unit_id"]]
        if (task["rule_id"], task["rule_version"]) not in artifacts:
            raise ValueError("Feedback rule/version has no baseline artifact")

    relevant = {(contexts[item["audit_unit_id"]]["rule_id"], contexts[item["audit_unit_id"]]["rule_version"])
                for item in feedback["items"]}
    providers = {artifacts[key]["config"].get("iteration_decider") for key in relevant}
    if len(providers) > 1:
        raise ValueError("Feedback batch must use one iteration_decider")
    provider_name = next(iter(providers), None)
    if provider_name:
        provider = _import_adapter({"iteration_decider": provider_name}, "iteration_decider")
        try:
            result = provider(deepcopy(feedback), deepcopy(list(contexts.values())), deepcopy(artifacts))
        except Exception as exc:
            raise ValueError(f"Iteration decision adapter failed: {type(exc).__name__}: {exc}") from exc
    else:
        decisions = []
        for item in feedback["items"]:
            task = contexts[item["audit_unit_id"]]
            rule = artifacts[(task["rule_id"], task["rule_version"])]["rule"]
            decisions.append({
                "packet_id": item["packet_id"], "decision": "defer",
                "reason": "The rule owner's iteration_decider has not been configured.",
                "rule_citations": [{"rule_id": task["rule_id"], "rule_version": task["rule_version"],
                                    "quote": rule["rule_text"]}],
            })
        result = {"decisions": decisions, "updates": []}
    decisions, updates = _validate_decisions(result, feedback, contexts, artifacts)
    if protocol.path_digest(base) != base_digest:
        raise ValueError("Baseline changed while preparing iteration")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.mkdir()
    try:
        shutil.copytree(base, out, dirs_exist_ok=True)
        manifest_path = out / "artifact_manifest.json"
        manifest = protocol.strict_loads(manifest_path.read_text(encoding="utf-8"))
        changes = []
        updated_policies = {
            key: {"rule": item["rule"], "config": item["config"]}
            for key, item in artifacts.items()
        }
        for entry in manifest["entries"]:
            key = entry["rule_id"], entry["rule_version"]
            if key not in updates or updates[key]["config"] == artifacts[key]["config"]:
                continue
            policy = {"rule": artifacts[key]["rule"], "config": updates[key]["config"]}
            (out / entry["path"]).write_bytes(_json_bytes(policy))
            updated_policies[key] = policy
            previous = entry["sha256"]
            entry["sha256"] = protocol.path_digest(out / entry["path"])
            entry["artifact_version"] = _artifact_version(entry["sha256"])
            changes.append({
                "rule_id": key[0], "rule_version": key[1], "packet_ids": updates[key]["packet_ids"],
                "before_sha256": previous, "after_sha256": entry["sha256"],
                "before_config": artifacts[key]["config"], "after_config": updates[key]["config"],
            })
        if changes:
            write_artifact_companions(out, manifest["entries"], updated_policies)
        manifest_path.write_bytes(_json_bytes(manifest))
        report = {
            "schema_version": "1.3.1", "action": "changed" if changes else "no_change",
            "feedback_id": feedback["feedback_id"], "base_artifact_sha256": base_digest,
            "decisions": [dict(decisions[item["packet_id"]], audit_unit_id=item["audit_unit_id"],
                               teacher_proposal=item["teacher_proposal"], teacher_source=item["teacher_source"])
                          for item in feedback["items"]],
            "changes": changes,
        }
        (out / "iteration_report.json").write_bytes(_json_bytes(report))
        load_artifacts(out, protocol)
        if protocol.path_digest(base) != base_digest:
            raise ValueError("Baseline changed while copying candidate")
    except BaseException:
        shutil.rmtree(out)
        raise
    return report
