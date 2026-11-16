"""Create a local R014 run directory with synthetic or public inputs."""

import argparse
import json
import shutil
from pathlib import Path

from src.protocol import Protocol


FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures" / "contracts"


def _write_rows(path, rows):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def prepare(official, out, mode):
    protocol = Protocol(official)
    data = official / "03_公开开发集" / "inputs"
    rules = protocol.read_rows(official / "01_规则包" / "进阶规则60条.jsonl", missing_ok=False)
    rules = [rule for rule in rules if rule["rule_id"] == "R014"]
    if not rules:
        raise ValueError("No R014 rules found")
    if mode == "mock":
        rules.extend(
            rule
            for rule in protocol.read_rows(official / "01_规则包" / "基础规则版本.jsonl", missing_ok=False)
            if rule["version"] == "3.0"
        )
        fixture_files = (FIXTURES / "r014" / "cases.json", FIXTURES / "states.json")
        cases = [case for path in fixture_files for case in json.loads(path.read_text(encoding="utf-8"))]
        contexts = [case["context"] for case in cases]
        asset_root = FIXTURES / "r014"
        config = {"mode": "mock"}
    else:
        tasks = protocol.read_rows(data / "audit_inputs.jsonl", missing_ok=False)
        contexts = [task for task in tasks if task["rule_id"] == "R014"]
        if len(contexts) != 4:
            raise ValueError("Expected the four R014 inputs from official protocol 1.3.1")
        asset_root = data
        config = {
            "mode": "team",
            "extractor": "src.evidence.ocr_extractor:extract",
            "judge": "team_a:judge",
        }

    for context in contexts:
        issues = protocol.input_errors(context)
        if issues:
            raise ValueError(f"Invalid prepared input: {issues}")

    out.mkdir(parents=True)
    try:
        paths = {material["relative_path"] for context in contexts for material in context["materials"]}
        for relative in sorted(paths):
            source = asset_root / relative
            destination = out / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        _write_rows(out / "audit_inputs.jsonl", contexts)
        _write_rows(out / "rules.jsonl", rules)
        (out / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        shutil.rmtree(out)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("mock", "public"), required=True)
    args = parser.parse_args()
    try:
        prepare(args.official_dir, args.out, args.mode)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"prepare_r014: {exc}\n")
    print(args.out)


if __name__ == "__main__":
    main()
