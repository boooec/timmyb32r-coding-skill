"""Entry-point checks with synthetic inputs and no provider calls."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import gate_replay


class ModeTest(unittest.TestCase):
    def test_legacy_generation_stops_before_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "run"
            script = Path(__file__).resolve().parents[1] / "try01/run.py"
            result = subprocess.run([sys.executable, "-IB", script, output, "first"],
                                    capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Quality Gate", result.stderr)
            self.assertIn("strict", result.stderr)
            self.assertFalse(output.exists())

    def test_delta_recovery_rejects_missing_gate_before_opening_run(self):
        import retry_delta

        with patch.object(retry_delta, "recover_run") as recover, \
                patch.object(sys, "argv", ["retry_delta.py", "run", "task", "1"]), \
                self.assertRaisesRegex(SystemExit, "Quality Gate"):
            retry_delta.main()
        recover.assert_not_called()

    def test_conflicting_flags_do_not_disable_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "run"
            script = Path(__file__).resolve().parents[1] / "try01/run.py"
            result = subprocess.run([sys.executable, "-IB", script, output, "prepare",
                                     "--quality-gate", "strict", "--quality-gate", "off"],
                                    capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Quality Gate", result.stderr)
            self.assertFalse(output.exists())

    def test_replay_checks_mode_before_candidate_work(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(gate_replay, "run") as run:
            plan = Path(tmp) / "plan.json"
            plan.write_text("{}")
            args = ["--plan", str(plan), "--output", tmp, "--quality-gate", "strict"]
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                gate_replay.main(args)
            run.assert_not_called()

    def test_public_registration_pins_diagnostic_mode(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()) as log:
            plan = Path(tmp) / "plan.json"
            self.assertEqual(gate_replay.main(["--register-public", "--plan", str(plan)]), 0)
            self.assertIn("Quality Gate", log.getvalue())
            self.assertEqual(json.loads(plan.read_text())["quality_gate"], "diagnostic")


class StrictRunTest(unittest.TestCase):
    def setUp(self):
        import strict_run as strict

        self.strict = strict
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.output = root / "run"
        self.bank = root / "bank.json"
        self.args = ["--output", str(self.output), "--bank", str(self.bank)]
        self.task = {"id": "scb-example", "name": "example", "stages": 1}
        self.requirement = "Print the sum and the count"
        self.witnesses = [
            {"witness": {"id": key, "requirement": self.requirement, "description": key,
                         "code": f"check(run_cli().stdout == '3 2', '3 2', 'wrong', label='{key}')"},
             "required_labels": [key]}
            for key in ("sum", "count")
        ]
        self.write_bank()
        self.calls = []
        self.grades = []
        self.reference = "reference"
        self.revision = "fixed"
        self.enterContext(patch.object(strict.gate_l_stand, "static_tool_receipt", return_value={"version": "test"}))
        self.enterContext(patch.object(strict.slop, "verify_source", return_value="source"))
        self.enterContext(patch.object(strict.slop, "pin_images", return_value={"default": "image"}))
        self.enterContext(patch.object(strict, "environment", return_value="Python 3.12"))
        self.enterContext(patch.object(strict.slop, "load_tasks", return_value=[self.task]))
        self.enterContext(patch.object(strict.slop, "stage", return_value={"requirement": self.requirement}))
        self.enterContext(patch.object(strict.slop, "_assets", return_value=[]))
        self.enterContext(patch.object(strict.slop, "public_context", return_value={}))
        self.profile = strict.run.frozen_profile
        self.enterContext(patch.object(strict.run, "frozen_profile", side_effect=lambda revision, **kw: revision))
        self.enterContext(patch.object(strict.run.wb, "reference_files", side_effect=lambda *_: {"main.py": self.reference}))
        self.enterContext(patch.object(strict.run.fi, "public_feedback", return_value={
            "entry": "present", "submission": {"valid": True}, "syntax": {"status": "ok"},
            "import": {"status": "ok"}, "static": [{"file": "main.py", "status": "ok"}]}))
        self.enterContext(patch.object(gate_replay.public_witness, "evaluate", side_effect=self.evaluate))
        self.guarded_quota = strict.run.quota
        self.enterContext(patch.object(strict.run, "quota"))
        self.enterContext(patch.object(strict.d.model, "sample", side_effect=self.sample))
        self.enterContext(patch.object(strict.run, "grade", side_effect=self.grade))

    def write_bank(self):
        stage = {"public_sha256": gate_replay.feedback_run.fingerprint([self.requirement]), "witnesses": self.witnesses}
        self.bank.write_text(json.dumps({"inputs": {self.task["id"]: {"1": stage}}}))

    def evaluate(self, files, context, witnesses, *, required_labels):
        witness, = witnesses
        key = witness["id"]
        self.assertEqual(required_labels, {key})
        value = files["main.py"]
        passed = (value in ("fixed", "reference") or value == "partial" and key == "sum"
                  or value == "count-only" and key == "count")
        status = "ok" if passed else "caught"
        fact = None if passed else {"phase": "semantic", "expected": 3, "observed": 1,
                                    "complete": True, "label": key}
        return [{"id": key, "status": status, "evidence": "", "assertion_status": status,
                 "missing_labels": [], "fact": fact}]

    def sample(self, path, prompt, schema, timeout, *, allow_invalid):
        self.assertEqual(schema, self.strict.d.WRITER)
        self.assertEqual(timeout, 1200)
        self.assertTrue(allow_invalid)
        name = path.stem
        self.calls.append((path.parent, name, prompt))
        value = "draft" if name == "author" else self.revision
        return {"answer": {"files": [{"path": "main.py", "contents": value}], "requested_rules": []},
                "usage": {}, "seconds": 1}

    def grade(self, folder, name, task, number, candidate):
        self.grades.append(candidate["files"]["main.py"])
        return {"status": "tested", "passed": 1, "total": 1}

    def test_resume_checks_the_static_tool_before_any_model_call(self):
        import gate_l_stand

        with patch.object(self.strict, "run_chain", side_effect=RuntimeError("interrupted")), \
                patch.object(gate_l_stand, "static_tool_receipt", return_value={"version": "initial"}):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.strict.main(self.args)
        with patch.object(gate_l_stand, "static_tool_receipt", side_effect=RuntimeError("Ruff unavailable")):
            with self.assertRaisesRegex(RuntimeError, "Ruff unavailable"):
                self.strict.main(self.args)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.grades, [])

    def test_unavailable_examples_remain_visible_but_cannot_hide_a_lost_command(self):
        feedback = self.strict.run.fi.public_feedback.return_value
        feedback["commands"] = [
            {"argv": ["<file>"], "status": "unrunnable"},
            {"argv": ["missing.csv"], "status": "unrunnable"},
            {"argv": ["--help"], "status": "ok"},
        ]

        def public(pair):
            if pair["input"]["draft_files"]["main.py"] == "fixed":
                return {**feedback, "commands": [
                    *feedback["commands"][:2], {"argv": ["--help"], "status": "unrunnable"}]}
            return feedback

        with patch.object(self.strict.run.fi, "public_feedback", side_effect=public):
            with self.assertRaisesRegex(ValueError, "command"):
                self.strict.main(self.args)
        self.assertTrue(any(name == "revision" and "missing.csv" in prompt for _, name, prompt in self.calls))
        self.assertEqual(self.grades, [])

    def test_ordinary_failure_followed_by_timeout_blocks_repair(self):
        feedback = self.strict.run.fi.public_feedback.return_value
        command = {"argv": ["--help"], "status": "ok", "expect": 0, "exit": 0}
        ok = {**feedback, "commands": [command]}
        failed = {**feedback, "commands": [dict(command, status="caught", exit=1)]}
        timeout = {**feedback, "commands": [dict(command, status="timeout", exit=None)]}
        with patch.object(self.strict.run.fi, "public_feedback", side_effect=[ok, ok, failed, timeout, ok]), \
                self.assertRaisesRegex(ValueError, "inconclusive"):
            self.strict.main(self.args)
        self.assertFalse(any(name == "revision" and folder.parents[1].name == "timmy"
                             for folder, name, _ in self.calls))
        self.assertEqual(self.grades, [])

    def test_timeout_on_reference_blocks_authors(self):
        self.strict.run.fi.public_feedback.return_value["commands"] = [{"argv": ["--help"], "status": "timeout"}]
        with self.assertRaisesRegex(ValueError, "inconclusive"):
            self.strict.main(self.args)
        self.assertEqual(self.calls, [])

    def test_repair_uses_the_registered_input_even_for_a_builtin_name(self):
        code = "check(run_cli('3').stdout == 'ok', 'ok', 'wrong', label='resume-1')"
        self.witnesses = [
            {"witness": {"id": "gate-resume", "requirement": self.requirement,
                         "description": "Resume with buffer 3", "code": code},
             "required_labels": ["resume-1"]}]
        self.write_bank()
        other = self.bank.with_name("external.md")
        other.write_text("external guidance")

        def evaluate(files, context, witnesses, *, required_labels):
            self.assertEqual(witnesses[0]["code"], code)
            self.assertEqual(required_labels, {"resume-1"})
            passed = files["main.py"] in ("reference", "fixed")
            status = "ok" if passed else "caught"
            fact = None if passed else {"phase": "semantic", "expected": "ok", "observed": "wrong",
                                        "complete": True, "label": "resume-1"}
            return [{"id": "gate-resume", "status": status, "evidence": "", "assertion_status": status,
                     "missing_labels": [], "fact": fact}]

        with patch.object(gate_replay.public_witness, "evaluate", side_effect=evaluate) as checks:
            self.assertEqual(self.strict.main(self.args + ["--rival", f"other={other}"]), 0)
        self.assertEqual(checks.call_count, 5)
        for folder, name, prompt in self.calls:
            if folder.parents[1].name == "timmy" and name == "revision":
                feedback = json.loads(prompt.splitlines()[1])["public_feedback"]
                evidence = feedback["semantic_witnesses"][0]["evidence"]
                self.assertIn(code, json.dumps(evidence["input"]))
                self.assertNotIn("training_pairs", evidence["input"])
            else:
                self.assertNotIn(code, prompt)

    def test_reserved_names_cannot_hide_a_mandatory_failure(self):
        for name in ("model-hypothesis-count", "candidate-self-tests"):
            with self.subTest(name=name):
                self.output = self.bank.parent / name
                self.witnesses[1]["witness"]["id"] = name
                self.witnesses[1]["required_labels"] = [name]
                self.witnesses[1]["witness"]["code"] = f"check(run_cli().stdout == '3 2', '3 2', 'wrong', label='{name}')"
                self.write_bank()
                with self.assertRaisesRegex(ValueError, "reserved"):
                    self.strict.main(self.args)
                self.assertEqual(self.calls, [])
                self.assertEqual(self.grades, [])

    def test_identical_inputs_give_identical_profiles(self):
        from argparse import Namespace
        from unittest.mock import Mock

        root = self.strict.run.REPO

        def read_current(args, **kwargs):
            return Mock(returncode=0, stdout=(root / args[-1].split(":", 1)[1]).read_text())

        with patch.object(self.strict.run, "frozen_profile", self.profile), \
                patch.object(self.strict.run.subprocess, "run", side_effect=read_current):
            profiles, _ = self.strict.load_profiles(Namespace(baseline="HEAD"))
        self.assertTrue(profiles["baseline"] == profiles["current"])

    def test_bad_bank_or_failed_reference_blocks_every_author(self):
        self.reference = "partial"
        with self.assertRaisesRegex(ValueError, "admission"):
            self.strict.main(self.args)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.grades, [])

    def test_missing_labels_stop_before_any_model_or_candidate(self):
        self.witnesses[0]["required_labels"] = []
        self.write_bank()
        with self.assertRaisesRegex(ValueError, "admission"):
            self.strict.main(self.args)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.grades, [])

    def test_deepseek_never_reads_codex_quota(self):
        external = self.bank.with_name("external.md")
        external.write_text("external guidance")
        with patch.object(self.strict.run, "quota", self.guarded_quota), \
                patch.object(self.strict.run, "quota_time", 0), \
                patch.object(self.strict.run, "quota_value", None), \
                patch.object(self.strict.d.model, "CLIENT", "dsh"), \
                patch.object(self.strict.d, "weekly_usage", side_effect=AssertionError("Codex quota")):
            self.assertEqual(self.strict.main(self.args + ["--rival", f"other={external}"]), 0)
        self.assertEqual([name for _, name, _ in self.calls], ["author", "revision"] * 3)
        self.assertEqual(self.grades, ["draft", "fixed"] * 3)

    def test_repair_uses_the_same_checks_for_all_profiles(self):
        self.assertEqual(self.strict.main(self.args + ["--baseline", "baseline"]), 0)
        self.assertEqual([name for _, name, _ in self.calls], ["author", "revision"] * 2)
        self.assertEqual(self.grades, ["draft", "fixed"] * 2)
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual(summary["quality_gate"], "strict")
        self.assertEqual(set(summary["profiles"]), {"baseline", "current"})
        for _, name, prompt in self.calls:
            self.assertEqual("public_feedback" in prompt, name == "revision")

    def test_current_profile_contains_scope_and_architecture_instructions(self):
        import tomllib

        rules = tomllib.loads((self.strict.run.REPO / "tools/rules.toml").read_text())
        with patch.object(self.strict.run, "frozen_profile", self.profile):
            self.assertEqual(self.strict.main(self.args), 0)
        profile = next(prompt for folder, name, prompt in self.calls
                       if folder.parents[1].name == "timmy" and name == "author")
        for rule in ("D91", "D01", "D05", "D35", "F01", "F02"):
            with self.subTest(rule=rule):
                self.assertIn(rules[rule]["A"], profile)

    def test_competitors_receive_no_gate_context_and_match_call_budget(self):
        external = self.bank.with_name("external.md")
        external.write_text("external guidance")
        self.assertEqual(self.strict.main(self.args + ["--rival", f"other={external}"]), 0)
        prompts = {}
        for folder, name, prompt in self.calls:
            prompts.setdefault(folder.parents[1].name, {})[name] = prompt
        self.assertEqual(set(prompts), {"vanilla", "other", "timmy"})
        for arm in prompts:
            self.assertEqual(set(prompts[arm]), {"author", "revision"})
        for arm in ("vanilla", "other"):
            for prompt in prompts[arm].values():
                for text in ("run_cli", "semantic_witnesses", "public_feedback", "repair_constraints", "observed"):
                    self.assertNotIn(text, prompt)
        self.assertIn("external guidance", prompts["other"]["author"])
        self.assertNotIn("external guidance", prompts["vanilla"]["author"])
        self.assertIn("public_feedback", prompts["timmy"]["revision"])
        self.assertNotIn("public_feedback", prompts["timmy"]["author"])
        self.assertEqual(self.grades, ["draft", "fixed"] * 3)
        for arm in ("vanilla", "other"):
            self.assertFalse(any((self.output / "runs" / arm).rglob("*-checks")))
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual(summary["profile_modes"], {"timmy": "strict", "vanilla": "off", "other": "off"})

    def test_regression_in_a_passing_check_blocks_promotion(self):
        self.revision = "partial"
        original = self.sample

        def sample(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path.stem == "author":
                result["answer"]["files"][0]["contents"] = "count-only"
            return result

        with patch.object(self.strict.d.model, "sample", side_effect=sample):
            self.assertNotEqual(self.strict.main(self.args), 0)
        self.assertEqual(self.grades, [])
        decision = json.loads(next(self.output.rglob("revision-decision.json")).read_text())
        self.assertEqual(decision["fixed"], ["semantic_witnesses:sum"])
        self.assertEqual(decision["regressions"], ["semantic_witnesses:count"])
        self.assertFalse(decision["accepted"])

    def test_identical_submissions_reuse_the_official_grade(self):
        self.revision = "reference"
        original = self.sample

        def sample(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path.stem == "author":
                result["answer"]["files"][0]["contents"] = self.revision
                result["seconds"] = 2
            return result

        with patch.object(self.strict.d.model, "sample", side_effect=sample):
            self.assertEqual(self.strict.main(self.args), 0)
        self.assertEqual(self.grades, ["reference", "reference"])

    def test_partial_fix_is_rejected_before_hidden_tests(self):
        self.revision = "partial"
        self.assertNotEqual(self.strict.main(self.args), 0)
        self.assertEqual(self.grades, [])
        self.assertFalse(any((self.output / "runs/timmy").rglob("final.json")))
        decision = json.loads(next(self.output.rglob("revision-decision.json")).read_text())
        self.assertEqual(decision["fixed"], ["semantic_witnesses:sum"])
        self.assertFalse(decision["accepted"])
