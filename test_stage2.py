"""Run the stage-two material and error-handling checks."""

import unittest
from pathlib import Path


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent / "tests"
    suite = unittest.defaultTestLoader.discover(str(directory), pattern="test_r014_contract.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
