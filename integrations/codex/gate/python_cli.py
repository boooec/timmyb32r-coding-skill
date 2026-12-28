"""Python modules, script entry points and unittest discovery in the execution image."""
import re

from .contracts import decode, observation, test_outcome
from .project import python_module

TEST_FILES = "test*.py"
_CHECK_NAMES = """
import os
import shutil
import sys
if shutil.which("ruff"):
    os.execvp("ruff", ["ruff", "check", "--isolated", "--select", "F821,F822,F823", "."])
if shutil.which("pyflakes"):
    os.execvp("pyflakes", ["pyflakes", "."])
sys.exit(3)
"""

_IMPORT = """
import runpy
import sys
sys.path.insert(0, "/project")
runpy.run_path(sys.argv[1], run_name="gate_import")
"""

_IMPORT_MODULE = """
import importlib
import sys
sys.path.insert(0, "/project")
module = importlib.import_module(sys.argv[1])
if module.__file__ != "/project/" + sys.argv[2]:
    raise ImportError("wrong module origin")
"""

CLIENT_COMMAND = ["python3", "-I", "-B", "-c", """
import runpy
import sys
sys.path.insert(0, "/project")
runpy.run_path("/client/main.py", run_name="__main__")
"""]

_TESTS = """
import contextlib
import json
import os
import sys
import types
import unittest

stream = sys.stdout
project = sys.argv[1:2] == ["--project"]
target = sys.argv[2:] if project else []
if project:
    del sys.argv[1:]

def emit(event, test):
    print(json.dumps({event: test.id()}), file=stream, flush=True)

def parent_names(records):
    names = [test.id() for test, _ in records]
    return list(dict.fromkeys(names)) if project else names

def missing_dependency(error):
    pending = [error]
    seen = set()
    while pending:
        cause = pending.pop()
        if cause is None or id(cause) in seen:
            continue
        seen.add(id(cause))
        if isinstance(cause, ModuleNotFoundError):
            return True
        # unittest wraps discovery errors in ImportError with the original traceback as text.
        if isinstance(cause, ImportError) and "\\nModuleNotFoundError:" in str(cause):
            return True
        pending.extend((cause.__cause__, cause.__context__))
    return False

def missing_symbol(error):
    if not target:
        return None
    module, filename = target
    if isinstance(error, AttributeError) and isinstance(error.obj, types.ModuleType):
        if error.obj.__name__ == module and getattr(error.obj, "__file__", None) == filename:
            return error.name
    if isinstance(error, ImportError) and error.name == module and error.path == filename:
        prefix = "cannot import name '"
        if str(error).startswith(prefix):
            return str(error)[len(prefix):].partition("'")[0]
    return None

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = []
        self.started = []
        self.subtests = {}
        self.missing = []
        self.missing_declarations = {}
        self.other_errors = set()
        self.files = {}

    def startTest(self, test):
        super().startTest(test)
        self.started.append(test.id())
        module = sys.modules.get(type(test).__module__)
        filename = getattr(module, "__file__", None)
        if filename:
            self.files[test.id()] = os.path.relpath(filename)
        emit("start", test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        emit("fail", test)

    def addError(self, test, err):
        super().addError(test, err)
        if missing_dependency(err[1]):
            self.missing.append(test.id())
        symbol = missing_symbol(err[1])
        if symbol and symbol.isidentifier():
            self.missing_declarations.setdefault(test.id(), set()).add(symbol)
        else:
            self.other_errors.add(test.id())
        emit("error", test)

    def subtest(self, test, outcome):
        self.subtests.setdefault(test.id(), []).append(outcome)
        emit("sub" + outcome, test)

    def addSkip(self, test, reason):
        if project and isinstance(test, unittest.case._SubTest):
            test = test.test_case
            self.subtest(test, "skip")
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, err):
        if not project:
            self.subtests = True
            return super().addSubTest(test, subtest, err)
        # unittest calls addSuccess on the parent only after all subtests finish.
        if err is None:
            self.subtest(test, "pass")
        elif issubclass(err[0], test.failureException):
            self.subtest(test, "fail")
            self.addFailure(test, err)
        else:
            self.subtest(test, "error")
            self.addError(test, err)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())

result = Result()
with contextlib.redirect_stdout(sys.stderr):
    suite = unittest.defaultTestLoader.discover(".")
    suite.run(result)
skipped = parent_names(result.skipped)
errored = parent_names(result.errors)
print(json.dumps({"passed": result.passed, "skips": len(skipped), "skipped": skipped,
                  "subtests": result.subtests or False,
                  "failed": parent_names(result.failures),
                  "errors": len(errored), "errored": errored,
                  "missing_dependencies": sorted(set(result.missing)),
                  "missing_declarations": {name: sorted(symbols) for name, symbols in result.missing_declarations.items()
                                           if name not in result.other_errors},
                  "started": result.started,
                  "files": result.files,
                  "expected_failures": [test.id() for test, _ in result.expectedFailures],
                  "unexpected_successes": [test.id() for test in result.unexpectedSuccesses],
                  "count": result.testsRun}))
sys.exit(int(not result.wasSuccessful()))
"""


def command(entry):
    return ["python3", "-B", entry]


def build_project(sandbox, entry):
    invocation = ["python3", "-I", "-B", "-c", _IMPORT_MODULE, python_module(entry), entry]
    return _build(sandbox, entry, invocation)


def build(sandbox, entry):
    return _build(sandbox, entry, ["python3", "-I", "-B", "-c", _IMPORT, entry])


def _build(sandbox, entry, import_command):
    checks = [
        ("syntax", ["python3", "-I", "-X", "pycache_prefix=/scratch/pycache",
                    "-m", "compileall", "-q", "-f", "."]),
        ("undefined names", ["python3", "-I", "-B", "-c", _CHECK_NAMES]),
        ("import", import_command),
    ]
    completed = {}
    for step, invocation in checks:
        result = sandbox.execute(invocation)
        if step == "undefined names" and result.returncode == 3:
            completed[step] = "no static checker installed"
            continue
        if result.returncode:
            status = "BLOCKED" if b"ModuleNotFoundError:" in result.stderr else "FAIL"
            return observation("build", status, {
                "reason": f"Python {step} failed", "entry": entry, "exit": result.returncode,
            })
        completed[step] = "passed"
    return observation("build", "PASS", {"entry": entry, "checks": completed})


def tests(sandbox, required, *, entry=None, replay=False):
    invocation = ["python3", "-I", "-B", "-c", _TESTS]
    if entry:
        invocation.append("--project")
    if entry and replay:
        invocation += [python_module(entry), "/project/" + entry]
    result = sandbox.execute(invocation)
    status, evidence = test_report(result.stdout, required)
    if entry and replay and status == "FAIL":
        missing = evidence.get("missing_declarations", {})
        if missing and not evidence["skipped"] and set(missing) == set(evidence["errors"]):
            failures = set(evidence["failures"]) | set(missing)
            evidence.update(failed=sorted(failures.intersection(required)), failure_count=len(failures))
    if status == "BLOCKED" and evidence.get("missing_dependencies"):
        return observation("tests", status, evidence)
    if result.returncode and status != "FAIL":
        return observation("tests", "FAIL", {
            **evidence, "reason": "unittest discovery or execution failed", "exit": result.returncode,
        })
    if status == "FAIL" and result.returncode != 1:
        return observation("tests", "BLOCKED", {**evidence, "reason": "inconsistent unittest exit"})
    return observation("tests", status, evidence)


def missing_symbols(stderr, entry):
    """Recognize the same absent name in the independent caller's traceback."""
    module = re.escape(python_module(entry))
    filename = re.escape("/project/" + entry)
    lines = stderr.decode("utf-8", "replace").splitlines()
    if not lines:
        return []
    match = re.fullmatch(
        rf"AttributeError: module '{module}' has no attribute '(\w+)'"
        rf"|ImportError: cannot import name '(\w+)' from '{module}' \({filename}\)", lines[-1])
    return [match[1] or match[2]] if match else []


def _real_tests(names):
    return sorted(name for name in names if not name.startswith("unittest.loader._FailedTest.") and " (" not in name)


def _complete_subtests(report, subtests, starts):
    if not subtests:
        return report.get("subtests", False) is False
    if report.get("subtests") != subtests or report.get("started") != starts:
        return False
    outcomes = {"fail": set(report["failed"]), "error": set(report.get("errored", [])),
                "skip": set(report.get("skipped", []))}
    return all(name in outcomes[action] for name, events in subtests.items()
               for action in events if action != "pass")


def test_report(raw, required):
    observed = set()
    starts = []
    subtests = {}
    failures = set()
    errors_seen = set()
    report = None
    invalid = False
    for line in raw.splitlines():
        try:
            event = decode(line)
            if report is not None or not isinstance(event, dict):
                raise ValueError("unexpected test event")
            if "passed" in event:
                report = event
                continue
            (action, name), = event.items()
            if not isinstance(name, str) or not name:
                raise ValueError("invalid test event")
            observed.add(name)
            if action == "start":
                starts.append(name)
            elif action == "fail":
                failures.add(name)
            elif action == "error":
                errors_seen.add(name)
            elif action in ("subpass", "subfail", "suberror", "subskip") and starts and name == starts[-1]:
                subtests.setdefault(name, []).append(action.removeprefix("sub"))
            else:
                raise ValueError("invalid test event")
        except (ValueError, KeyError, TypeError, RecursionError):
            invalid = True
    if invalid or report is None:
        return "BLOCKED", {"reason": "invalid or interrupted unittest report", "incomplete_test_run": True,
                           "observed_tests": sorted(observed), "failures": sorted(failures), "errors": sorted(errors_seen)}
    try:
        passed = report["passed"]
        failed = report["failed"]
        errors = report["errors"]
        skips = report["skips"]
        skipped = report.get("skipped", [])
        errored = report.get("errored", [])
        missing = report.get("missing_dependencies", [])
        expected = report.get("expected_failures", [])
        unexpected = report.get("unexpected_successes", [])
        names = passed + failed + skipped + errored
        started = report.get("started", names)
        groups = (passed, failed, skipped, errored, started, expected, unexpected, missing)
        if not all(isinstance(group, list) for group in groups):
            raise ValueError("invalid test groups")
        observed.update(name for group in groups for name in group
                        if isinstance(name, str) and name and " (" not in name)
        real = _real_tests(observed)
        partial = {"observed_tests": real, "failures": sorted(failed), "errors": sorted(errored),
                   "skipped": sorted(skipped), "expected_failures": sorted(expected),
                   "unexpected_successes": sorted(unexpected)}
        if len(real) != len(observed):
            partial["discovery_errors"] = sorted(observed.difference(real))
            files = report.get("files", {})
            if all(name in files and isinstance(files[name], str) for name in real):
                partial["observed_files"] = sorted({files[name] for name in real})
        if missing:
            return "BLOCKED", {**partial, "reason": "Python dependency unavailable",
                               "missing_dependencies": sorted(missing)}
        if (expected or unexpected or len(observed) != len(names)
                or not failures.issubset(failed) or not errors_seen.issubset(errored)
                or not all(isinstance(name, str) and name in observed for name in started + names)
                or sorted(started) != sorted(names)
                or not _complete_subtests(report, subtests, starts)
                or type(errors) is not int or errors != len(errored)
                or type(skips) is not int or skips != len(skipped)
                or type(report.get("count")) is not int or report["count"] != len(names)):
            return "BLOCKED", {**partial, "reason": "skipped, repeated or incomplete tests",
                               "incomplete_test_run": True}
    except (ValueError, KeyError, TypeError, RecursionError):
        return "BLOCKED", {"reason": "invalid unittest report", "incomplete_test_run": True,
                           "observed_tests": sorted(observed), "failures": sorted(failures), "errors": sorted(errors_seen)}
    status, evidence = test_outcome(passed, failed, skipped, errored, required)
    if subtests:
        evidence["subtests"] = subtests
    declared = report.get("missing_declarations")
    if declared:
        if (not isinstance(declared, dict) or not declared.keys() <= set(errored)
                or not all(isinstance(value, list) and value
                           and all(isinstance(symbol, str) and symbol.isidentifier() for symbol in value)
                           for value in declared.values())):
            return "BLOCKED", {**partial, "reason": "invalid missing declaration report", "incomplete_test_run": True}
        evidence["missing_declarations"] = declared
    return status, evidence
