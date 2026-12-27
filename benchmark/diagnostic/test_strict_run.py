"""Strict admission and repair with no provider calls."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import leaderboard
import strict_run as strict


class StrictRepairTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(directory)
        self.task = {"name": "sample", "id": "scb-sample", "stages": 1}
        self.stage = {"contract": {"requirements": ["Print the sum."]}}
        self.bank = {self.task["id"]: {"1": self.stage}}
        self.draft = {"main.py": "draft", "test_sum.py": "test"}
        self.changes = {"main.py": "fixed"}
        self.enterContext(patch.object(strict.slop, "_assets", return_value=[]))
        self.enterContext(patch.object(strict, "environment", return_value="Python 3.12 with PyYAML"))
        self.actual_observe = strict.observe
        self.check = self.enterContext(patch.object(strict, "observe", side_effect=self.observe))
        self.sample = self.enterContext(patch.object(strict.run, "sample", side_effect=self.answer))

    def observe(self, folder, pair, bank, **kwargs):
        files = pair["input"]["draft_files"]
        return {"self_tests": {"status": "caught" if files == self.draft else "ok",
                               "evidence": "sum mismatch"}}

    def answer(self, folder, name, prompt):
        files = self.draft if name == "author" else self.changes
        return {"answer": {"files": [{"path": k, "contents": v} for k, v in files.items()]},
                "seconds": 1, "usage": {}}

    def solve(self, bank, improved=True):
        return strict.solve_stage(self.folder, self.task, "author", "rules", self.stage, {}, bank,
                                  improved=improved)

    def test_self_test_failure_triggers_a_patch_and_final_check(self):
        self.assertTrue(self.solve(self.bank))
        self.assertEqual(self.check.call_count, 2)
        prompt = self.sample.call_args.args[-1]
        self.assertIn("sum mismatch", prompt)
        self.assertIn("public contract", prompt)
        self.assertEqual(strict.d.read(self.folder / "final.json")["files"],
                         {**self.draft, **self.changes})

    def test_missing_entry_is_a_blocked_attempt_without_stopping_the_board(self):
        self.draft = {"helper.py": "pass"}
        self.assertFalse(self.solve(self.bank))
        self.check.assert_not_called()
        self.assertEqual(self.sample.call_count, 1)
        self.assertFalse(strict.d.read(self.folder / "revision-decision.json")["accepted"])

    def test_missing_entry_after_full_repair_counts_both_attempts(self):
        self.changes = {"helper.py": "pass"}

        def sample(folder, name, prompt):
            result = self.answer(folder, name, prompt)
            result["usage"] = {"input_tokens": 10, "output_tokens": 4}
            strict.d.record(folder / f"{name}.json", result)
            return result

        self.sample.side_effect = sample
        row = leaderboard.run_trial(self.folder, self.task, "rules", "rules", self.bank, {}, pilot=True)
        self.assertEqual(self.check.call_count, 1)
        self.assertEqual(strict.d.read(self.folder / "revision-decision.json"),
                         {"accepted": False, "reason": "missing main.py"})
        self.assertFalse((self.folder / "final.json").exists())
        summary = leaderboard.summarize([row])["rules"]
        self.assertEqual((summary["blocked"], summary["total"]), (1, 0))
        self.assertEqual((summary["input_tokens"], summary["output_tokens"]), (20, 8))

    def test_unobservable_self_tests_block_only_that_submission(self):
        self.check.side_effect = self.actual_observe
        self.stage.update(unavailable_commands=[], extras={"independent": [
            {"check": "sum", "required_labels": ["sum"]}]})
        ordinary = {"entry": "present", "submission": {"valid": True}, "syntax": {"status": "ok"},
                    "import": {"status": "ok"}, "static": [{"file": "main.py", "status": "ok"}]}
        rows = [{"component": "public", "status": "ok", "attempts": [{"public": ordinary}]},
                {"check": "sum", "admitted": True, "properties": {"sum": "compared"}, "status": "ok"}]
        self.enterContext(patch.object(strict.gate_replay, "capture_population", return_value=(rows, rows)))
        self.enterContext(patch.object(strict.run.fi, "draft_context", return_value={}))

        for status in ("timeout", "inconclusive"):
            with self.subTest(status=status):
                folder = self.folder / status
                missing = {"status": status, "evidence": "No complete report", "passed_ids": []}
                passing = {"status": "ok", "passed_ids": ["one"]}
                with patch.object(strict.self_test_feedback, "evaluate", side_effect=[missing, passing]):
                    accepted = strict.solve_stage(folder, self.task, "timmy", "rules", self.stage, {}, self.bank)
                self.assertFalse(accepted)
                self.assertFalse((folder / "final.json").exists())
                self.assertFalse(strict.d.read(folder / "revision-decision.json")["accepted"])

    def test_repair_cannot_drop_a_passing_test(self):
        self.check.side_effect = [
            {"syntax": {"status": "caught"}, "self_tests": {"status": "ok", "passed_ids": ["one", "two"]}},
            {"syntax": {"status": "ok"}, "self_tests": {"status": "ok", "passed_ids": ["two"]}},
        ]
        self.assertFalse(self.solve(self.bank))
        self.assertFalse((self.folder / "final.json").exists())

    def test_repair_cannot_drop_the_whole_suite(self):
        self.check.side_effect = [
            {"syntax": {"status": "caught"}, "self_tests": {"status": "ok", "passed_ids": ["one"]}},
            {"syntax": {"status": "ok"}, "self_tests": {"status": "missing", "passed_ids": []}},
        ]
        self.assertFalse(self.solve(self.bank))

    def test_unresolved_failure_blocks_promotion(self):
        self.check.side_effect = None
        self.check.return_value = {"self_tests": {"status": "caught"}}
        self.assertFalse(self.solve(self.bank))
        self.assertFalse((self.folder / "final.json").exists())

    def test_invalid_patch_cannot_escape_or_discard_tests(self):
        self.changes = {"../main.py": "fixed"}
        self.assertFalse(self.solve(self.bank))
        self.assertFalse((self.folder / "final.json").exists())

    def test_accepted_draft_does_not_consume_a_repair_call(self):
        self.check.side_effect = None
        self.check.return_value = {"self_tests": {"status": "ok"}}
        self.assertTrue(self.solve(self.bank))
        self.assertEqual(self.sample.call_count, 1)
        self.assertEqual(strict.d.read(self.folder / "final.json")["files"], self.draft)

    def test_rivals_use_same_environment_without_gate_feedback(self):
        self.assertTrue(self.solve(None))
        self.check.assert_not_called()
        self.assertEqual(self.sample.call_count, 2)
        for call in self.sample.call_args_list:
            self.assertIn("Python 3.12 with PyYAML", call.args[-1])
            self.assertNotIn("public_feedback", call.args[-1])

    def test_control_uses_full_revision_even_when_no_signal(self):
        self.check.side_effect = None
        self.check.return_value = {}
        self.assertTrue(self.solve(self.bank, improved=False))
        self.assertEqual(self.sample.call_count, 2)
        self.assertEqual(strict.d.read(self.folder / "final.json")["files"], self.changes)
