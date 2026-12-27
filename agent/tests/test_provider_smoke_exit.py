"""provider_smoke exit codes: FAIL must dominate NOT_MEASURED."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from provider_smoke import exit_code_for  # noqa: E402


class TestExitCodeFor(unittest.TestCase):
    def test_all_ready_or_pass_is_zero(self):
        self.assertEqual(exit_code_for(
            {"a": {"status": "READY"}, "b": {"status": "PASS"}}), 0)

    def test_not_measured_is_two(self):
        self.assertEqual(exit_code_for(
            {"a": {"status": "PASS"}, "b": {"status": "NOT_MEASURED"}}), 2)

    def test_fail_dominates_not_measured_any_order(self):
        self.assertEqual(exit_code_for(
            {"a": {"status": "FAIL"}, "b": {"status": "NOT_MEASURED"}}), 1)
        self.assertEqual(exit_code_for(
            {"a": {"status": "NOT_MEASURED"}, "b": {"status": "FAIL"}}), 1)


if __name__ == "__main__":
    unittest.main()
