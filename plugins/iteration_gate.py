"""Run the published repair/protected gate on public development outputs."""


def evaluate(inputs, outputs, references, context):
    from quality import gate, index_inputs

    tasks = index_inputs(inputs)
    if len(references) != len(tasks):
        raise ValueError("Each scheduled input must have one reference")
    ids = context.get("repair_unit_ids")
    if not isinstance(ids, list) or any(not isinstance(uid, str) for uid in ids):
        raise ValueError("Provide repair inputs for this comparison")
    repair_ids = set(ids)
    if len(repair_ids) != len(ids) or not repair_ids <= tasks.keys():
        raise ValueError("Repair unit IDs must be unique scheduled units")
    baseline = context.get("baseline_outputs")
    if not isinstance(baseline, list):
        raise ValueError("Provide baseline outputs for this comparison")
    result = gate(
        [row for row in references if row["audit_unit_id"] in repair_ids],
        [task for uid, task in tasks.items() if uid in repair_ids],
        [row for row in references if row["audit_unit_id"] not in repair_ids],
        [task for uid, task in tasks.items() if uid not in repair_ids],
        {"baseline_repair": baseline, "candidate_repair": outputs,
         "baseline_protected": baseline, "candidate_protected": outputs},
    )
    return {
        "plugin_id": "iteration_gate", "plugin_version": "1.0.0", "input_schema_version": "1.3.1",
        "metrics": {key: result[key] for key in ("comparison_inputs_valid", "promotion_eligible")},
        "diagnostics": [
            {"set": name, "new_error_ids": values["new_error_ids"],
             "baseline_accuracy": values["baseline"]["accuracy"],
             "candidate_accuracy": values["candidate"]["accuracy"]}
            for name, values in result["sets"].items()
        ] + [{"new_execution_failure_ids": result["new_execution_failure_ids"]}],
        "errors": [],
    }
