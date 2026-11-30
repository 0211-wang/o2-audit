"""Run the same R014 checks locally and in GitHub Actions."""

import argparse
import os
import subprocess
import sys
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-team", action="store_true", help="Fail if the A/B/C chain is not available"
    )
    args = parser.parse_args()

    has_judge = (PROJECT / "team_a.py").is_file()
    if args.require_team and not has_judge:
        parser.exit(1, "R014 team check requires team_a.py. Test on the A/B/C merge candidate.\n")

    scope = "A/B/C chain (simulated OCR)." if has_judge else "components only (team_a.py is absent)."
    print(f"R014 scope: {scope}", flush=True)
    patterns = [
        "test_offline.py", "test_r014_contract.py", "test_b001_contract.py",
        "test_evaluation.py", "test_output_mapping.py", "test_ocr_fields.py",
        "test_annotate_extractor.py", "test_evidence_plugin.py",
        "test_standalone_protocol.py", "test_pipeline.py",
        "test_annotation.py", "test_iteration.py", "test_batch.py",
        "test_product.py", "test_ledger_60.py", "test_devset.py",
    ]
    if has_judge:
        tests = PROJECT / "tests"
        if not (tests / "test_r014_team_chain.py").is_file() or not any(tests.glob("test_team_a*.py")):
            parser.exit(1, "R014 judge or team chain tests are missing.\n")
        patterns.extend(["test_team_a*.py", "test_r014_team_chain.py", "test_b001_full_chain.py"])
    if not os.environ.get("O2_OFFICIAL_DIR"):
        print("Using bundled protocol 1.3.1 (set O2_OFFICIAL_DIR for public dev-set vectors).", flush=True)

    commands = [
        ["-m", "unittest", "discover", "-s", "tests", "-p", name, "-v"]
        for name in patterns
    ]
    commands.extend([["test_stage1.py"], ["test_stage4_facts.py", "-v"], ["test_pipeline.py"]])
    for command in commands:
        result = subprocess.run([sys.executable, "-B", *command], cwd=PROJECT,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
