"""Admission checks for upstream Exercism subtests."""

import ast
import unittest
from unittest.mock import patch

from . import catalog
from .catalog import diagnostic
from .go_suite import disabled_tests


class OfficialTests(unittest.TestCase):
    def test_only_statically_inactive_checkpoints_and_fixtures_may_be_skipped(self):
        tree = ast.parse("""
def test_old(checkpoint_name):
    if checkpoint_name not in ("checkpoint_1", "checkpoint_2"):
        pytest.skip("old version")

def test_fixture(lang, solutions):
    if not solutions.get(lang):
        pytest.skip("no fixture")

def test_runtime(available):
    if not available:
        pytest.skip("unavailable")

def test_candidate(entrypoint, checkpoint_name):
    if checkpoint_name == "checkpoint_3" and not entrypoint:
        pytest.skip("no program")
""")
        for name in ("test_old", "test_fixture"):
            self.assertTrue(diagnostic._inactive_check(tree, name))
        for name in ("test_runtime", "test_candidate", "test_unknown"):
            self.assertIsNone(diagnostic._inactive_check(tree, name))

    def test_upstream_solution_failure_does_not_change_active_checks(self):
        trial = {"passed": False, "cases": {"old": False, "new": True},
                 "details": {"startup_errors": 0, "incomplete": False}}
        task = {"family": "slop"}
        self.assertTrue(catalog.usable_reference(task, trial))
        self.assertFalse(catalog.usable_reference({"family": "holdout"}, trial))
        for error in ({"incomplete": True}, {"startup_errors": 1}):
            current = {**trial, "details": {**trial["details"], **error}}
            self.assertFalse(catalog.usable_reference(task, current))
        self.assertFalse(catalog.usable_reference(task, {**trial, "cases": {"old": False}}))

    def test_go_packaging_failure_is_preserved_in_both_exercise_adapters(self):
        report = {"exit_code": 1, "observed": {"TestAPI": "pass"}, "cases": {"TestAPI": True}, "skipped": []}
        with patch.object(diagnostic.checks, "go_tests", return_value=report):
            _, details = diagnostic._go_exercise({"family": "fx"}, {}, "go")
        self.assertEqual(details["failed_packages"], ["."])
        _, details = diagnostic._exercise_cases(report, set(), [])
        self.assertEqual(details["failed_packages"], ["."])

    def test_only_a_first_statement_skip_is_inactive(self):
        source = """func TestDisabled(t *testing.T) {
    // The upstream suite disables the entire test.
    t.Skip("disabled")
}
func TestConditional(t *testing.T) {
    if limit == 0 {
        t.Skip("missing setup")
    }
}
func TestLater(t *testing.T) {
    connect(t)
    t.Skip()
}"""
        self.assertEqual(disabled_tests(source), {"TestDisabled"})

    def test_only_active_rows_in_a_shared_table_count(self):
        observed = {
            "TestFirst": "pass", "TestSecond": "pass",
            "TestFirst/row1": "pass", "TestFirst/row2": "skip",
            "TestSecond/row1": "skip", "TestSecond/row2": "pass",
            "TestDisabled": "skip",
        }
        report = {"observed": observed, "skipped": [name for name, value in observed.items() if value == "skip"]}
        cases, details = diagnostic._exercise_cases(report, {"TestDisabled"}, [])
        self.assertEqual(cases, {"TestFirst/row1": True, "TestSecond/row2": True})
        self.assertEqual(set(details["inactive"]), set(report["skipped"]))
        self.assertEqual(details["skipped"], [])
        self.assertEqual(details["inactive"]["TestFirst/row2"], "TestSecond/row2")

    def test_a_missing_counterpart_and_a_conditional_skip_cannot_pass(self):
        observed = {"TestFirst/row1": "skip", "TestSecond/row1": "fail", "TestOther": "skip"}
        cases, details = diagnostic._exercise_cases(
            {"observed": observed, "skipped": ["TestFirst/row1", "TestOther"]}, set(), [])
        self.assertEqual(details["skipped"], ["TestFirst/row1", "TestOther"])
        self.assertFalse(any(cases.values()))
