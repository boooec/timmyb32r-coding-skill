"""G01, G03, G05 and G06 on a Python CLI with unittest discovery."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gate import python_cli, runner
from gate.contracts import canonical

IMAGE = os.environ.get("TIMMY_GATE_PYTHON_IMAGE")
PROFILE = {
    "language": "python",
    "entry": "report.py",
    "image": IMAGE,
    "required_tests": ["test_report.Export.test_default"],
}
CASE = {
    "case": "rare",
    "args": ["rare"],
    "expect": {"exit": 0, "stdout": {"op": "exact", "value": "7\n"}},
}


class ReportTests(unittest.TestCase):
    def run_unittest(self, source, *arguments):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "test_a.py").write_text(source)
            command = [sys.executable, "-I", "-B", "-c", python_cli._TESTS, *arguments]
            return subprocess.run(command, cwd=directory, capture_output=True, timeout=5)

    def assert_incomplete(self, rows, result, required, **evidence):
        stdout = b"\n".join(map(canonical, rows))
        status, proof = python_cli.test_report(stdout, required)
        self.assertEqual(status, "BLOCKED", proof)
        self.assertTrue(proof["incomplete_test_run"])
        self.assertNotIn("passed", proof)
        self.assertNotIn("failed", proof)
        self.assertNotIn("discovered", proof)
        for field, names in evidence.items():
            self.assertEqual(proof[field], names)

        output = subprocess.CompletedProcess(result.args, result.returncode, stdout, result.stderr)
        sandbox = SimpleNamespace(execute=lambda _: output)
        report = python_cli.tests(sandbox, required, entry="test_a.py", replay=True)
        self.assertEqual(report["status"], "BLOCKED", report)
        if result.returncode:
            proof["exit"] = result.returncode
        self.assertEqual(report["evidence"], proof)

    def test_start_events_match_the_unittest_summary(self):
        result = self.run_unittest("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n")
        name = "test_a.T.test_ok"
        start, report = map(json.loads, result.stdout.splitlines())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(python_cli.test_report(result.stdout, [name])[0], "PASS")

        without_started = dict(report)
        del without_started["started"]
        foreign = "test_a.T.test_other"
        for mutation, rows, observed in (
            ("lost", [report], [name]),
            ("duplicated", [start, start, report], [name]),
            ("wrong name", [{"start": foreign}, report], [name, foreign]),
            ("no summary order", [start, without_started], [name]),
        ):
            with self.subTest(mutation=mutation):
                self.assert_incomplete(rows, result, [name], observed_tests=observed)

    def test_failure_events_match_the_unittest_summary_in_replay(self):
        for statement, action, field in (("self.fail()", "fail", "failures"),
                                         ("raise RuntimeError", "error", "errors")):
            with self.subTest(action=action):
                result = self.run_unittest("import unittest\nclass T(unittest.TestCase):\n"
                                           "    def test_ok(self): pass\n"
                                           f"    def test_red(self): {statement}\n", "--project")
                ok, red = ["test_a.T.test_ok", "test_a.T.test_red"]
                start_ok, start_red, outcome, report = map(json.loads, result.stdout.splitlines())
                self.assertEqual(result.returncode, 1)
                self.assertEqual(python_cli.test_report(result.stdout, [red])[0], "FAIL")

                for mutation, events, failures in (
                    ("lost", [start_ok, start_red], [red]),
                    ("duplicated", [start_ok, start_red, outcome, outcome], [red]),
                    ("reordered starts", [start_red, outcome, start_ok], [red]),
                    ("wrong name", [start_ok, start_red, {action: ok}], [ok, red]),
                    ("outcome before start", [start_ok, outcome, start_red], [red]),
                ):
                    with self.subTest(mutation=mutation):
                        self.assert_incomplete([*events, report], result, [red], observed_tests=[ok, red],
                                               **{field: failures})

                other = {"error": red} if action == "fail" else {"fail": red}
                self.assert_incomplete([start_ok, start_red, other, report], result, [red],
                                       observed_tests=[ok, red], failures=[red], errors=[red])
                duplicate = (dict(report, failed=[red, red]) if action == "fail"
                             else dict(report, errors=2, errored=[red, red]))
                self.assert_incomplete([start_ok, start_red, outcome, duplicate], result, [red],
                                       observed_tests=[ok, red], **{field: [red]})

    def test_project_subtest_failures_keep_a_single_failed_parent(self):
        result = self.run_unittest("""
import unittest

class T(unittest.TestCase):
    def test_red(self):
        for value in (1, 2):
            with self.subTest(value=value):
                self.fail()
""", "--project")
        red = "test_a.T.test_red"
        status, evidence = python_cli.test_report(result.stdout, [red])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["failed"], [red])
        self.assertEqual(evidence["failure_count"], 1)
        self.assertEqual(evidence["subtests"], {red: ["fail", "fail"]})

        start, first_subtest, first_failure, second_subtest, second_failure, report = map(
            json.loads, result.stdout.splitlines())
        for rows in ([start, first_subtest, second_subtest, second_failure, report],
                     [start, first_failure, first_subtest, second_subtest, second_failure, report]):
            with self.subTest(rows=rows):
                self.assert_incomplete(rows, result, [red], observed_tests=[red], failures=[red])

    def test_test_and_cleanup_failures_keep_a_single_failed_parent(self):
        result = self.run_unittest("import unittest\nclass T(unittest.TestCase):\n"
                                   "    def test_red(self):\n"
                                   "        self.addCleanup(self.fail)\n"
                                   "        self.fail()\n", "--project")
        red = "test_a.T.test_red"
        status, evidence = python_cli.test_report(result.stdout, [red])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["failed"], [red])
        self.assertEqual(evidence["failure_count"], 1)

    def test_project_subtest_failure_and_error_are_not_replay_proof(self):
        result = self.run_unittest("import unittest\nclass T(unittest.TestCase):\n"
                                   "    def test_red(self):\n"
                                   "        with self.subTest(value=1): self.fail()\n"
                                   "        with self.subTest(value=2): raise RuntimeError\n", "--project")
        red = "test_a.T.test_red"
        sandbox = SimpleNamespace(execute=lambda _: result)
        report = python_cli.tests(sandbox, [red], entry="test_a.py", replay=True)
        self.assertEqual(report["status"], "FAIL", report)
        self.assertEqual(report["evidence"]["failures"], [red])
        self.assertEqual(report["evidence"]["errors"], [red])
        self.assertNotIn("failed", report["evidence"])

    def test_nonproject_successful_subtest_does_not_count_as_a_pass(self):
        result = self.run_unittest("import unittest\nclass T(unittest.TestCase):\n"
                                   "    def test_ok(self):\n"
                                   "        with self.subTest(value=1): pass\n")
        name = "test_a.T.test_ok"
        sandbox = SimpleNamespace(execute=lambda _: result)
        report = python_cli.tests(sandbox, [name])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(report["status"], "BLOCKED", report)
        self.assertEqual(report["evidence"]["observed_tests"], [name])
        self.assertNotIn("passed", report["evidence"])

    def test_nonproject_repeated_subtest_skips_keep_the_parent(self):
        name = "test_a.T.test_skips"
        for final_step, exit_code, status, failures in (
            ("self.fail()", 1, "FAIL", [name]),
            ("pass", 0, "BLOCKED", []),
            ("os._exit(1)", 1, "BLOCKED", []),
        ):
            with self.subTest(final_step=final_step):
                result = self.run_unittest("import os, unittest\nclass T(unittest.TestCase):\n"
                                           "    def test_skips(self):\n"
                                           "        for value in (1, 2):\n"
                                           "            with self.subTest(value=value): self.skipTest('disabled')\n"
                                           f"        {final_step}\n")
                events = list(map(json.loads, result.stdout.splitlines()))
                self.assertEqual(events.count({"subskip": name}), 2)
                self.assertEqual(result.returncode, exit_code)
                sandbox = SimpleNamespace(execute=lambda _: result)
                report = python_cli.tests(sandbox, [name])
                self.assertEqual(report["status"], status, report)
                self.assertEqual(report["evidence"].get("skipped"), [name])
                self.assertEqual(report["evidence"]["failures"], failures)
                self.assertNotIn("failed", report["evidence"])
                self.assertNotIn("failure_count", report["evidence"])

    def test_interrupted_run_preserves_observed_failures(self):
        result = self.run_unittest("import os, unittest\nclass T(unittest.TestCase):\n"
                                   "    def test_red(self): self.fail()\n"
                                   "    def test_stop(self): os._exit(1)\n", "--project")
        self.assertEqual(result.returncode, 1)
        red, stop = "test_a.T.test_red", "test_a.T.test_stop"
        self.assert_incomplete(list(map(json.loads, result.stdout.splitlines())), result, [red],
                               observed_tests=[red, stop], failures=[red])

    def test_process_exit_must_agree_with_the_complete_report(self):
        result = self.run_unittest("import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n")
        name = "test_a.T.test_ok"
        result.returncode = 1
        sandbox = SimpleNamespace(execute=lambda _: result)
        observation = python_cli.tests(sandbox, [name])
        self.assertEqual(observation["status"], "BLOCKED")
        self.assertEqual(observation["evidence"]["reason"], "inconsistent unittest exit")
        self.assertEqual(observation["evidence"]["observed_tests"], [name])
        self.assertNotIn("passed", observation["evidence"])

    def test_valid_discovery_error_and_unexpected_success_are_failures(self):
        for source, field, name in (
            ("raise RuntimeError\n", "errors", "unittest.loader._FailedTest.test_a"),
            ("import unittest\nclass T(unittest.TestCase):\n"
             "    @classmethod\n    def setUpClass(cls): raise RuntimeError\n"
             "    def test_ok(self): pass\n", "errors", "setUpClass (test_a.T)"),
            ("import unittest\nclass T(unittest.TestCase):\n    @unittest.expectedFailure\n"
             "    def test_ok(self): pass\n", "unexpected_successes", "test_a.T.test_ok"),
        ):
            with self.subTest(field=field, name=name):
                result = self.run_unittest(source, "--project")
                sandbox = SimpleNamespace(execute=lambda _: result)
                observation = python_cli.tests(sandbox, [name], entry="test_a.py", replay=True)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(observation["status"], "FAIL", observation)
                self.assertEqual(observation["evidence"][field], [name])
                self.assertNotIn("failed", observation["evidence"])

    def test_missing_dependency_is_blocked_with_named_failures_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            def invoke(command):
                return subprocess.run([sys.executable, *command[1:]], cwd=directory, capture_output=True, timeout=5)

            sandbox = SimpleNamespace(execute=invoke)
            path = Path(directory) / "test_extra.py"
            for source in (
                    "import unavailable_dependency",
                    "import unittest\nclass Test(unittest.TestCase):\n"
                    "    def test_missing(self): import unavailable_dependency",
                    "import unittest\nclass Test(unittest.TestCase):\n"
                    "    def test_missing(self):\n"
                    "        try: import unavailable_dependency\n"
                    "        except ImportError: raise RuntimeError from None\n"
                    "    def test_bad(self): self.fail()"):
                with self.subTest(source=source):
                    path.write_text(source)
                    result = python_cli.tests(sandbox, [])
                    self.assertEqual(result["status"], "BLOCKED")
                    proof = result["evidence"]
                    self.assertEqual(proof["reason"], "Python dependency unavailable")
                    self.assertEqual(len(proof["missing_dependencies"]), 1)
                    self.assertEqual(proof["failures"], ["test_extra.Test.test_bad"] if "test_bad" in source else [])

    def test_passed_includes_all_modules(self):
        raw = (b'{"start":"test_report.Export.test_default"}\n{"start":"test_other.Export.test_default"}\n'
               b'{"passed":["test_report.Export.test_default","test_other.Export.test_default"],'
               b'"started":["test_report.Export.test_default","test_other.Export.test_default"],'
               b'"count":2,"errors":0,"failed":[],"skips":0}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "PASS")
        self.assertEqual(evidence["passed"], ["test_other.Export.test_default", "test_report.Export.test_default"])
        self.assertEqual(evidence["discovered"], evidence["passed"])

    def test_skip_preserves_successes_only_for_complete_report(self):
        raw = (b'{"start":"test_report.Export.test_default"}\n{"start":"test_report.Export.test_yaml"}\n'
               b'{"passed":["test_report.Export.test_default"],'
               b'"started":["test_report.Export.test_default","test_report.Export.test_yaml"],'
               b'"failed":[],"count":2,"errors":0,"skips":1,"skipped":["test_report.Export.test_yaml"]}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(evidence["passed"], PROFILE["required_tests"])
        self.assertEqual(evidence["discovered"], ["test_report.Export.test_default", "test_report.Export.test_yaml"])
        status, evidence = python_cli.test_report(raw.replace(b'"count":2', b'"count":3'), PROFILE["required_tests"])
        self.assertEqual(status, "BLOCKED")
        self.assertNotIn("passed", evidence)
        self.assertNotIn("discovered", evidence)

    def test_failed_report_keeps_passing_tests(self):
        raw = (b'{"start":"test_report.Export.test_default"}\n{"start":"test_report.Export.test_yaml"}\n'
               b'{"fail":"test_report.Export.test_yaml"}\n{"passed":["test_report.Export.test_default"],'
               b'"started":["test_report.Export.test_default","test_report.Export.test_yaml"],'
               b'"failed":["test_report.Export.test_yaml"],"count":2,"errors":0,"skips":0}')
        status, evidence = python_cli.test_report(raw, ["test_report.Export.test_yaml"])
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["failed"], ["test_report.Export.test_yaml"])
        self.assertEqual(evidence["passed"], ["test_report.Export.test_default"])
        self.assertEqual(evidence["discovered"], ["test_report.Export.test_default", "test_report.Export.test_yaml"])

    def test_incomplete_report_is_blocked(self):
        for raw in (b"", b"PASS", b"Ran 1 test\nOK", b"{}", b'{"passed":[],"skips":0}'):
            with self.subTest(raw=raw):
                self.assertEqual(python_cli.test_report(raw, [])[0], "BLOCKED")

    def test_execution_error_keeps_successes_but_is_not_an_assertion_failure(self):
        raw = (b'{"start":"test_report.Export.test_default"}\n{"start":"test_extra.Example.test_error"}\n'
               b'{"error":"test_extra.Example.test_error"}\n{"passed":["test_report.Export.test_default"],'
               b'"started":["test_report.Export.test_default","test_extra.Example.test_error"],'
               b'"failed":[],"count":2,"errors":1,"errored":["test_extra.Example.test_error"],"skips":0}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["passed"], PROFILE["required_tests"])
        self.assertNotIn("failed", evidence)
        self.assertEqual(evidence["errors"], ["test_extra.Example.test_error"])
        self.assertEqual(evidence["discovered"], ["test_extra.Example.test_error", *PROFILE["required_tests"]])
        self.assertEqual(python_cli.test_report(raw.replace(b'"errors":1', b'"errors":2'), [])[0], "BLOCKED")

    def test_subtest_report_is_incomplete(self):
        raw = (b'{"start":"test_report.Export.test_default"}\n{"passed":["test_report.Export.test_default"],'
               b'"started":["test_report.Export.test_default"],'
               b'"failed":[],"count":1,"errors":0,"skips":0,"subtests":true}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "BLOCKED")
        self.assertNotIn("discovered", evidence)


@unittest.skipUnless(IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
class PythonIntegrationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.tree = Path(workspace.name) / "project"
        self.tree.mkdir()
        self.source = self.tree / "report.py"
        self.test = self.tree / "test_report.py"
        self.test.write_text("""
import unittest
import report
class Export(unittest.TestCase):
    def test_default(self):
        self.assertEqual(report.export("default"), 7)
""")

    def check(self, *statuses):
        results = runner.run(self.tree, PROFILE, [CASE])
        self.assertEqual([r["id"] for r in results], ["build", "tests", "rare"])
        self.assertEqual([r["status"] for r in results], list(statuses), results)
        return {r["id"]: r["evidence"] for r in results}

    def test_expected_exit_two_accepts_diagnostics_that_look_like_errors(self):
        case = dict(CASE, expect={"exit": 2, "stdout": {"op": "empty"}})
        for label in ("NameError", "ModuleNotFoundError"):
            with self.subTest(label=label):
                self.source.write_text(
                    "import sys\nif __name__ == '__main__':\n"
                    f"    print('{label}: unsupported format', file=sys.stderr)\n"
                    "    raise SystemExit(2)\n")
                result = runner.run(self.tree, PROFILE, [case])[-1]
                self.assertEqual(result["status"], "PASS", result)

    def test_exit_one_is_only_accepted_without_an_exception(self):
        case = dict(CASE, expect={"exit": 1, "stdout": {"op": "empty"}})
        for statement, expected in (("raise SystemExit(1)", "PASS"), ("missing_name()", "FAIL")):
            with self.subTest(statement=statement):
                self.source.write_text(f"if __name__ == '__main__':\n    {statement}\n")
                result = runner.run(self.tree, PROFILE, [case])[-1]
                self.assertEqual(result["status"], expected, result)
                if expected == "FAIL":
                    self.assertEqual(result["evidence"]["observed"]["error"], "NameError")

    def test_expected_failure_and_unexpected_success_are_observed(self):
        self.source.write_text("def export(mode): return 7\nprint(7)\n")
        for statement, status in (("self.fail()", "BLOCKED"), ("pass", "FAIL")):
            with self.subTest(statement=statement):
                (self.tree / "test_extra.py").write_text(f"""
import unittest
class Example(unittest.TestCase):
    @unittest.expectedFailure
    def test_extra(self):
        {statement}
""")
                evidence = self.check("PASS", status, "PASS")["tests"]
                self.assertIn("test_extra.Example.test_extra", evidence["observed_tests"])

    def test_missing_import_then_dynamic_call(self):
        code = """
import sys
def export(mode):
    if mode == "rare":
        return getattr(math, "floor")(7.1)
    return 7
if __name__ == "__main__":
    print(export(sys.argv[1]))
"""
        self.source.write_text(code)
        evidence = self.check("PASS", "PASS", "FAIL")
        self.assertEqual(evidence["rare"]["observed"]["error"], "NameError")
        self.source.write_text("import math\n" + code)
        self.check("PASS", "PASS", "PASS")

    def test_regression_must_fail_on_baseline(self):
        baseline = self.tree.parent / "baseline"
        baseline.mkdir()
        (baseline / "report.py").write_text("def export(mode): return 9\n")
        self.source.write_text("def export(mode): return 7\n")
        name = PROFILE["required_tests"][0]
        for body, expected in (
            ("self.assertEqual(report.export('default'), 7)", "PASS"),
            ("pass", "BLOCKED"),
            ("report.new_api()", "BLOCKED"),
        ):
            with self.subTest(body=body):
                self.test.write_text("import unittest, report\nclass Export(unittest.TestCase):\n"
                                     f"    def test_default(self): {body}\n")
                if "new_api" in body:
                    self.source.write_text("def new_api(): pass\n")
                result = runner.run(self.tree, PROFILE, [], baseline=baseline, regressions=[name])
                self.assertEqual(result[1]["status"], expected, result)

    def test_syntax_import_and_entry_failure(self):
        for source in ("def broken(:", "raise RuntimeError('private')"):
            with self.subTest(source=source):
                self.source.write_text(source)
                evidence = self.check("FAIL", "FAIL", "BLOCKED")
                self.assertEqual(evidence["rare"]["blocked_by"], "build")
                self.assertNotIn("private", str(evidence))

    def test_no_tests_skip_and_early_exit(self):
        self.source.write_text("print(7)\n")
        for source in (
            'print("PASS")',
            'import os\nos._exit(0)',
            'import unittest\nclass Export(unittest.TestCase):\n'
            '    def test_default(self): self.skipTest("disabled")',
            'import unittest\nclass Export(unittest.TestCase):\n'
            '    def test_default(self):\n        with self.subTest(value=1): pass',
        ):
            with self.subTest(source=source):
                self.test.write_text(source)
                evidence = self.check("PASS", "BLOCKED", "PASS")["tests"]
                if "skipTest" in source:
                    self.assertEqual(evidence["discovered"], PROFILE["required_tests"])
                else:
                    self.assertNotIn("discovered", evidence)

    def test_exception_and_skip_preserve_all_names(self):
        self.source.write_text("def export(mode): return 7\nprint(7)\n")
        (self.tree / "test_extra.py").write_text("""
import unittest
class Example(unittest.TestCase):
    def test_error(self):
        raise RuntimeError
    def test_skip(self):
        self.skipTest("disabled")
    def test_failure(self):
        self.fail()
""")
        evidence = self.check("PASS", "FAIL", "PASS")["tests"]
        self.assertEqual(evidence["errors"], ["test_extra.Example.test_error"])
        self.assertEqual(evidence["skipped"], ["test_extra.Example.test_skip"])
        self.assertEqual(evidence["failures"], ["test_extra.Example.test_failure"])
        self.assertEqual(evidence["discovered"], [
            "test_extra.Example.test_error", "test_extra.Example.test_failure",
            "test_extra.Example.test_skip", *PROFILE["required_tests"],
        ])

    def test_timeout_and_recovery(self):
        self.source.write_text("""
import time
def export(mode):
    return 7
if __name__ == "__main__":
    time.sleep(10)
""")
        with patch.object(runner, "_TIMEOUT_SECONDS", 2):
            evidence = self.check("PASS", "PASS", "BLOCKED")
        self.assertIn("timeout", evidence["rare"]["reason"])
        self.source.write_text("def export(mode): return 7\nprint(7)\n")
        self.check("PASS", "PASS", "PASS")

    def test_unavailable_image(self):
        results = runner.run(self.tree, {**PROFILE, "image": "sha256:" + "0" * 64}, [CASE])
        self.assertEqual([item["status"] for item in results], ["BLOCKED"] * 3)


if __name__ == "__main__":
    unittest.main()
