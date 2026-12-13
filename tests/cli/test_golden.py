"""unittest wrapper for the golden CLI snapshots: one subTest per case in golden/cases.toml.

    python3 -m unittest discover -s tests/cli -q
"""
import importlib.util
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("golden", _HERE / "golden.py")
golden = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(golden)


class GoldenCli(unittest.TestCase):
    def test_cases(self):
        for case in golden.load_cases():
            with self.subTest(case=case["name"]):
                if golden.too_old(case):
                    continue
                ok, message = golden.check_case(case)
                self.assertTrue(ok, message)


if __name__ == "__main__":
    unittest.main()
