"""Joint conclusion quality under the published O2 metric."""

def evaluate(inputs, outputs, references, context):
    from quality import metric

    # metric checks duplicate reference IDs, input membership and rule versions.
    if len(inputs) != len(references):
        raise ValueError("Each scheduled input must have one reference")
    artifact_versions = context.get("artifact_versions") if isinstance(context, dict) else None
    result = metric(references, outputs, inputs, artifact_versions)
    correct = set(result.pop("correct_ids"))
    outcomes = result.pop("outcomes")
    issues = result.pop("issues")
    diagnostics = []
    baseline_correct = None
    if "baseline_outputs" in context:
        baseline = metric(references, context["baseline_outputs"], inputs)
        baseline_correct = set(baseline["correct_ids"])
        result["comparison"] = {"fixed": 0, "new_error": 0, "unchanged": 0}

    for task in inputs:
        uid = task["audit_unit_id"]
        item = {
            "audit_unit_id": uid, "rule_id": task["rule_id"], "rule_version": task["rule_version"],
            "outcome": outcomes[uid], "correct": uid in correct, "issues": issues.get(uid, []),
        }
        if baseline_correct is not None:
            change = "unchanged"
            if uid in correct and uid not in baseline_correct:
                change = "fixed"
            elif uid in baseline_correct and uid not in correct:
                change = "new_error"
            item.update(change=change, baseline_outcome=baseline["outcomes"][uid])
            result["comparison"][change] += 1
        diagnostics.append(item)

    if not inputs:
        diagnostics.append({"code": "empty_evaluation_set"})
    elif result["machine_accuracy"] is None:
        diagnostics.append({"code": "no_machine_decisions", "metric": "machine_accuracy"})
    return {
        "plugin_id": "quality", "plugin_version": "1.0.0", "input_schema_version": "1.3.1",
        "metrics": result, "diagnostics": diagnostics, "errors": [],
    }
