"""Check blind handoffs offline without starting a model or running a submission."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import leaderboard_change as change


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task = {"id": "scb-env-manager", "name": "env_manager", "stages": 1}
        self.original = {"files": {"main.py": "old", "helper.py": "same"}, "invalid": None}
        self.enterContext(patch.object(change.slop, "stage",
                                       side_effect=lambda task, n: {"requirement": f"stage {n}"}))
        self.enterContext(patch.object(change.slop, "_assets", return_value=[]))
        self.enterContext(patch.object(change.strict_run, "environment", return_value="offline"))
        self.enterContext(patch.object(change.run.wb, "reference_files", return_value={"main.py": "ref"}))
        self.enterContext(patch.object(change.run.fi, "draft_context", return_value={}))
        self.tests = self.enterContext(patch.object(change.self_test_feedback, "evaluate",
                                                    return_value={"status": "ok"}))
        self.sample = self.enterContext(patch.object(change.run, "sample", return_value={
            "answer": {"files": [{"path": "main.py", "contents": "new"},
                                 {"path": "test_main.py", "contents": "tests"}]},
            "usage": {"input_tokens": 30, "output_tokens": 11}, "seconds": 1,
        }))
        self.results = {
            "previous": {"a": "pass", "b": "fail"},
            "reference": {"a": "pass", "b": "pass", "c": "pass"},
            "extended": {"a": "fail", "b": "pass", "c": "pass"},
        }
        self.grade = self.enterContext(patch.object(change.run, "grade", side_effect=self.evaluate))

    def evaluate(self, folder, name, task, number, candidate):
        self.assertEqual(number, 1 if name == "previous" else 2)
        if candidate["invalid"]:
            return {"status": "invalid_submission", "cases": {}}
        return {"status": "tested", "cases": self.results[name]}

    def test_blind_handoff_counts_regressions_and_new_behavior_separately(self):
        result = change.measure(self.folder, self.task, self.original)
        self.sample.assert_called_once()
        prompt = self.sample.call_args.args[2]
        for expected in ("stage 1", "stage 2", "old", "helper.py", "offline"):
            self.assertIn(expected, prompt)
        for private in ("reference", "pass", "fail", "scb-env-manager", "timmy"):
            self.assertNotIn(private, prompt)
        self.assertEqual(result, dict(input_tokens=30, output_tokens=11, changed_files=1, added_files=1,
                                      removed_files=1, previous_passed=1, retained=0, lost=1, new_passed=1,
                                      new_cases=1, own=True, green=False))
        self.tests.assert_called_once()

    def test_reference_failure_or_missing_old_case_prevents_model_call(self):
        for reference in ({"a": "fail", "b": "pass", "c": "pass"}, {"a": "pass", "c": "pass"},
                          {"a": "pass", "b": "pass"}):
            with self.subTest(reference=reference):
                self.results["reference"] = reference
                with self.assertRaises(ValueError):
                    change.measure(self.folder, self.task, self.original)
                self.sample.assert_not_called()

    def test_full_success_requires_both_suites_and_author_tests(self):
        self.results["extended"] = self.results["reference"]
        result = change.measure(self.folder, self.task, self.original)
        self.assertTrue(result["green"])
        self.assertEqual(result["retained"], 1)
        self.assertEqual(result["lost"], 0)
        self.tests.return_value = {"status": "caught"}
        self.assertFalse(change.measure(self.folder / "other", self.task, self.original)["green"])

    def test_incomplete_coverage_and_changed_initial_files_are_rejected(self):
        del self.results["extended"]["c"]
        with self.assertRaises(ValueError):
            change.measure(self.folder, self.task, self.original)
        self.original["files"]["main.py"] = "different"
        with self.assertRaises(ValueError):
            change.measure(self.folder, self.task, self.original)
        self.sample.assert_called_once()

    def test_invalid_submission_keeps_cost_and_records_no_success(self):
        self.sample.return_value.update(invalid="invalid")
        result = change.measure(self.folder, self.task, self.original)
        self.assertEqual((result["lost"], result["new_passed"], result["output_tokens"]), (1, 0, 11))
        self.assertFalse(result["green"])
        self.assertIsNone(result["removed_files"])
        self.tests.assert_not_called()
