"""End-to-end check of the official public development set (64 units).

When the official package is available (``O2_OFFICIAL_DIR``), the full chain
(``build`` -> ``infer`` with real OCR -> package metric -> reference comparison)
must reproduce every reference prediction: 64/64 units correct, Q == 1.0, no
execution errors.  This is the regression net for judgment/OCR changes that
public-case unit tests cannot see end to end.

Without the package the test skips, exactly like the other public-set tests.
"""

import importlib.util
import os
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEV = pathlib.Path("03_公开开发集")


def _load_tool():
    spec = importlib.util.spec_from_file_location("check_devset", ROOT / "tools" / "check_devset.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DevsetEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.official = pathlib.Path(os.environ.get("O2_OFFICIAL_DIR", "")).expanduser()
        if not (cls.official / DEV / "inputs" / "audit_inputs.jsonl").exists():
            raise unittest.SkipTest(
                "Set O2_OFFICIAL_DIR to the extracted official package to run the public dev-set check"
            )

    def test_devset_quality_is_one_and_matches_reference(self):
        report = _load_tool().run_check(self.official)
        self.assertEqual(report["units"], 64)
        self.assertEqual(report["correct"], report["units"])
        self.assertEqual(report["accuracy"], 1.0)
        self.assertEqual(report["quality"], 1.0)
        self.assertEqual(report["error"], 0)
        self.assertEqual(report["invalid"], 0)
        self.assertEqual(report["missing"], 0)
        self.assertEqual(report["reference_label_diffs"], 0)


if __name__ == "__main__":
    unittest.main()
