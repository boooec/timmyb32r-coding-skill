"""Verify the archive checks, private reporting and replay recovery without a model."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from benchmark.full import diagnostics
from benchmark.full import diagnostics_archives as archives
from benchmark.full import diagnostics_behavior as behavior
from benchmark.full import diagnostics_replay as replay


class ArchiveTest(unittest.TestCase):
    def test_only_retained_judgments_are_recounted(self):
        practice = archives.practice_sets()["details"]
        self.assertEqual(practice["tasks"], {"synthetic": 936, "history": 936, "regressions": 11, "losses": 43})
        self.assertEqual(practice["losses"]["source"], "bench/losses.md")
        self.assertNotIn("passed", practice)
        pairs = archives.example_pairs()["details"]
        self.assertEqual(pairs["examples"], 472)
        self.assertIn("163/170", pairs["archived_votes"]["initial"][0])
        self.assertIn("165/170", pairs["archived_votes"]["final"][0])
        decisions = archives.decisions()["details"]
        self.assertEqual(len(decisions), 30)
        self.assertEqual(decisions["current_answers.json"]["total"], 207)
        self.assertEqual(decisions["current_answers.json"]["missed"], [])
        repair = archives.repairs()["details"]
        self.assertEqual([len(panel) for panel in repair["scores"]["run207"]], [207, 207])
        self.assertEqual([len(panel) for panel in repair["scores"]["focused"]], [10, 10])
        self.assertEqual([len(panel) for panel in repair["comparisons"]["retest"]], [170, 170])
        self.assertEqual(len(archives.rubric()["details"]["scores"]), 9)

    def test_review_uses_the_archived_arms_and_marks_published_numbers(self):
        scores = archives.review()["details"]
        self.assertEqual(set(scores), {"published", "current", "hard", "protocol"})
        self.assertEqual(scores["protocol"]["with"]["true_positives"], 15)
        self.assertEqual(set(scores["protocol"]), {"with"})
        self.assertEqual(scores["hard"]["without"]["duplicate_findings"], 3)
        cases = archives.review_tasks()["details"]
        self.assertEqual(cases["tasks"], {"quality": 16, "diagnostic": 36, "steps": 14, "plans": 6})
        self.assertEqual([item["source"] for item in cases["published"]], ["TESTS.md", "docs/review-steps.md"])


class BehaviorTest(unittest.TestCase):
    def test_go_and_cpp_answers_are_only_supplied_as_container_data(self):
        def go(image, files, package, required, **options):
            self.assertEqual(package, ".")
            self.assertIn("contract_test.go", files)
            self.assertNotIn(b"// INSERT", files["contract_test.go"])
            return {"passed": True, "cases": dict.fromkeys(required, True)}

        def cpp(image, files, command, **options):
            self.assertEqual(set(files), {"Hike.h", "check.cpp"})
            self.assertIn(b"GetStops", files["Hike.h"])
            self.assertIn("c++ -std=c++17", command[-1])
            self.assertNotIn("GetStops", command[-1])
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with patch.object(behavior.catalog, "image", return_value="go-image"), \
                patch.object(behavior.catalog_checks, "image_id", return_value="cpp-image"), \
                patch.object(behavior.catalog_checks, "go_tests", side_effect=go) as go_tests, \
                patch.object(behavior.catalog_checks, "run", side_effect=cpp) as cpp_tests:
            rules = behavior.rules()
            self.assertEqual(len(rules["details"]["tests"]["cases"]), 3)
            for task in ("lime", "amber", "cobalt"):
                result = behavior.answers(task)
                self.assertEqual(set(result["details"]["results"]), {"baseline", "core", "routed", "revised"})
                self.assertEqual(result["status"], "passed")
            self.assertEqual(go_tests.call_count, 9)
            self.assertEqual(cpp_tests.call_count, 4)


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name).resolve()
        self.directory = self.output / "diagnostics"
        self.capture = self.directory / "replay/capture"
        self.calls = []
        self.blocked = False
        self.grade_interrupted = False
        self.report = {
            "quality_gate": "diagnostic", "drafts": 189, "rows": 200,
            "observed_signals_on_drafts": {"base": {"red": 4, "green": 1}, "full": {"red": 7, "green": 2}},
            "blocked": {},
        }
        self.grades = {
            "quality_gate": "diagnostic", "drafts": 189, "green": 69, "red": 120,
            "passed": 15253, "total": 16569, "mismatches": [{"draft": "one"}], "group_changes": [],
        }
        for module, name, value in (
            (replay, "_command", self._command),
            (behavior, "rules", lambda: {"details": {}, "summary": "Go"}),
            (behavior, "answers", lambda task: {"details": {}, "summary": task}),
        ):
            change = patch.object(module, name, side_effect=value)
            self.addCleanup(change.stop)
            change.start()

    def _command(self, script, *args):
        self.calls.append((script, *args))
        if "--register-public" in args:
            (self.directory / "replay/plan.json").write_text("plan")
            return 0, []
        if "--capture-only" in args:
            if self.blocked:
                return 1, [{"status": "BLOCKED", "drafts": 17}]
            self.capture.mkdir()
            (self.capture / "observations.json").write_text("observations")
            return 0, [{"status": "awaiting_assessment", "drafts": 189}]
        if "--summarize" in args:
            return 0, [{**self.report, "contributions": {"check": {"observed": {"red": 2, "green": 0}}}}]
        if "--capture" in args:
            if self.grade_interrupted:
                return 1, [self.report]
            return int(bool(self.grades["group_changes"])), [self.report, self.grades]
        self.fail(f"Unexpected command: {args}")

    def test_capture_is_shared_and_reused_with_its_official_grades(self):
        pending = diagnostics.pending()
        self.assertTrue(all(result["status"] == "pending" for result in pending.values()))
        finished = diagnostics.run(self.output)
        self.assertEqual(finished.keys(), pending.keys())
        self.assertEqual([name for name, result in finished.items() if result["status"] != "passed"], [])
        for result in finished.values():
            self.assertEqual(set(result), {"status", "summary", "artifacts"})
            for path in result["artifacts"].values():
                self.assertTrue((self.output / path).is_file())
        plan = self.directory / "replay/plan.json"
        self.assertEqual(self.calls, [
            ("gate_replay.py", "--register-public", "--plan", plan, "--jobs", "2"),
            ("gate_replay.py", "--plan", plan, "--output", self.capture, "--capture-only"),
            ("public189.py", "--summarize", self.capture, "--contributions"),
            ("public189.py", "--capture", self.capture, "--jobs", "2", "--compare-groups"),
        ])
        self.assertEqual(json.loads((self.directory / "official.json").read_text())["report"]["details"], self.grades)
        self.calls.clear()
        with patch.object(archives, "practice_sets", side_effect=AssertionError):
            self.assertEqual(diagnostics.run(self.output), finished)
        self.assertEqual(self.calls, [])
        (self.capture / "observations.json").write_text("changed")
        with self.assertRaisesRegex(ValueError, "материалы"):
            diagnostics.run(self.output)

    def test_interruption_resumes_the_plan_and_group_changes_are_visible(self):
        self.blocked = True
        first = diagnostics.run(self.output)
        self.assertEqual([row["status"] for row in first.values()].count("pending"), 2)
        self.assertFalse((self.directory / "gate.json").exists())
        self.assertEqual(len(self.calls), 2)
        self.blocked = False
        self.grades["group_changes"] = ["one"]
        self.report["blocked"] = {"historical": "calibration gap"}
        self.calls.clear()
        second = diagnostics.run(self.output)
        self.assertEqual([row["status"] for row in second.values()].count("failed"), 2)
        self.assertEqual(len(self.calls), 3)
        self.assertIn("--capture-only", self.calls[0])
        self.calls.clear()
        self.assertEqual(diagnostics.run(self.output), second)
        self.assertFalse(self.calls)

    def test_unverified_or_incomplete_capture_cannot_be_a_success(self):
        self.report["drafts"] = 188
        result = diagnostics.run(self.output)
        self.assertEqual([row["status"] for row in result.values()].count("failed"), 2)
        receipt = self.directory / "gate.json"
        record = json.loads(receipt.read_text())
        record["report"]["status"] = "passed"
        receipt.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "сохранённая диагностика"):
            diagnostics.run(self.output)

    def test_interrupted_regrade_does_not_repeat_the_capture(self):
        self.grade_interrupted = True
        rows = diagnostics.run(self.output)
        self.assertEqual([row["status"] for row in rows.values()].count("pending"), 1)
        self.assertFalse((self.directory / "official.json").exists())
        self.assertTrue((self.directory / "gate.json").is_file())
        self.grade_interrupted = False
        self.calls.clear()
        rows = diagnostics.run(self.output)
        self.assertTrue(all(row["status"] == "passed" for row in rows.values()))
        self.assertEqual(self.calls, [("public189.py", "--capture", self.capture, "--jobs", "2", "--compare-groups")])


class ReplayCommandTest(unittest.TestCase):
    def test_replay_does_not_change_live_conditions(self):
        settings = {"TIMMY_SCB_CLARIFICATIONS": "v4", "TIMMY_SCB_PILOT_NATIVE": "native",
                    "TIMMY_CLIENT": "model", "TIMMY_SCB_SOURCE": "source"}
        with patch.dict(os.environ, settings), patch.object(replay.subprocess, "run") as process:
            process.return_value = subprocess.CompletedProcess([], 0, "", "Quality Gate: diagnostic")
            self.assertEqual(replay._command("gate_replay.py", "--register-public"), (0, []))
            child = process.call_args.kwargs["env"]
            self.assertEqual(child["TIMMY_SCB_SOURCE"], "source")
            for key, value in settings.items():
                self.assertEqual(os.environ[key], value)
                if key != "TIMMY_SCB_SOURCE":
                    self.assertNotIn(key, child)
