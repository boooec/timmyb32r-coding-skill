"""Adapters for the pinned exercises, SlopCodeBench checkpoints and Python holdouts."""

import ast
import json
import os
from pathlib import Path
import re
import textwrap

import exercises
import slop
from benchmark import holdout_integrity
from benchmark.full import catalog_checks as checks, catalog_fx, go_suite

BENCHMARK = Path(__file__).resolve().parents[1]
FX = BENCHMARK / "try01/fx"
_SMOKE = """import unittest
from pathlib import Path


class PublicProject(unittest.TestCase):
    def test_syntax(self):
        source = Path({entry!r})
        compile(source.read_bytes(), str(source), "exec")
"""


def _original(task):
    family = task["family"]
    item = dict(id=task["id"], group=family, lang=task["language"], stages=task["stages"])
    if family in exercises.TRACKS:
        item.update(slug=task["source"]["name"], revision=task["source"]["revision"])
    elif family == "slop":
        item.update(name=task["source"]["name"], source_revision=task["source"]["revision"])
    return item


def _holdout_stages(task, number):
    path = BENCHMARK / task["suite"] / "tasks.json"
    item = next(row for row in json.loads(path.read_bytes()) if row["id"] == task["id"])
    return item.get("stages", [item])[:number]


def _specification(task, number):
    family = task["family"]
    if family == "holdout":
        return "solution.py", [stage["requirement"] for stage in _holdout_stages(task, number)]
    original = _original(task)
    if family == "slop":
        requirements = []
        for n in range(1, number + 1):
            # The older text-only response instructions precede the public specification.
            body = slop.stage(original, n)["requirement"].split("\n\n", 1)[1]
            requirements.append(f"Checkpoint {n}\n\n{body}")
        return slop.ENTRY_FILE, requirements
    stage = exercises.stage(original, number)
    entry = "implementation.go" if family == "fx" else exercises._files(exercises._exercise(original))["solution"][0]
    return entry, [stage["requirement"]]


def public(task, number):
    """Only current and still active prior requirements enter the shared prompt."""
    entry, requirements = _specification(task, number)
    prose = "\n\n".join(requirements)
    if task["family"] == "slop":
        assets = slop._assets(task["source"]["name"])
        header = "Use python3 main.py in an offline Python 3.12 environment. You may add helper files."
        if assets:
            header += " Keep the supplied assets unchanged: " + ", ".join(assets) + "."
        prose = header + "\n\n" + prose
    elif task["family"] in exercises.TRACKS:
        # The independent tester gets only public files, including the original API.
        original = exercises.stage(_original(task), 1)["files"]
        prose += "\n\n" + "\n\n".join(f"{name}\n{body}" for name, body in original.items())
    if task["language"] == "python":
        return dict(entry=entry, requirement=prose, test_file="test_main.py")
    starter = _starter(task)
    module = starter["go.mod"].decode().splitlines()[0].split()[1]
    source = starter["contract.go" if task["family"] == "fx" else entry].decode()
    package = re.search(r"(?m)^\s*package\s+(\w+)", source)[1]
    test = "implementation_test.go" if task["family"] == "fx" else "diagnostic_test.go"
    return dict(entry=".", requirement=prose, package=package, module=module, test_file=test)


def _starter(task):
    family = task["family"]
    if family == "slop":
        return {slop.ENTRY_FILE: b"", **slop.read_assets(task["source"]["name"])}
    if family == "holdout":
        return {"solution.py": b""}
    original = _original(task)
    source = exercises.stage(original, 1)
    files = {path: value.encode() for path, value in source["files"].items()}
    if family == "ex-go":
        files["go.mod"] = (exercises._exercise(original) / "go.mod").read_bytes()
    return files


def starter(task, spec):
    files = _starter(task)
    if task["language"] == "python":
        files["test_public.py"] = _SMOKE.format(entry=spec["entry"]).encode()
    else:
        files["public_test.go"] = checks.go_smoke(spec["package"], ".")
    return files


def _reference_holdout(task):
    directory = BENCHMARK / task["suite"]
    path = directory / ("verify.py" if directory.name == "selection" else "reference.py")
    source = path.read_text()
    # Remove the fixture generator, the driver and its assertions. The reference
    # is data until the evaluator imports it inside the disposable container.
    code = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and node.module == "build":
            continue
        if isinstance(node, ast.FunctionDef) and node.name in ("load_frozen_tasks", "expect_error"):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.ClassDef)):
            code.append(ast.get_source_segment(source, node))
    return "\n\n".join(code).encode()


def reference_files(task, number, spec):
    files = starter(task, spec)
    family = task["family"]
    if family == "holdout":
        files["solution.py"] = _reference_holdout(task)
    elif family == "slop":
        from public_witness_bank import reference_files as scb_reference

        files.update({path: value.encode() for path, value in scb_reference(_original(task), number).items()})
    elif family == "fx":
        files["implementation.go"] = catalog_fx.REFERENCE
    else:
        exercise = exercises._exercise(_original(task))
        meta = exercises._files(exercise)
        solution, = meta["solution"]
        example, = meta["example"]
        files[solution] = (exercise / example).read_bytes()
    return files


def accept(task, number, spec, files, image, *, reference):
    family = task["family"]
    baseline = starter(task, spec)
    entry = spec["entry"]
    if family in exercises.TRACKS:
        entry, = exercises._files(exercises._exercise(_original(task)))["solution"]
    elif family == "fx":
        entry = "implementation.go"
    editable = {entry, *spec["test_files"], "timmy_regressions.json"}
    checks.preserve(files, {path: value for path, value in baseline.items() if path not in editable})
    if family != "slop" and files.keys() - baseline.keys() - editable:
        raise checks.InvalidCandidate("Unexpected files outside the solution and its tests")
    if not files.get(entry, b"").strip():
        raise checks.InvalidCandidate(f"Empty or missing {entry}")

    own = False
    if not reference and all(files.get(path) for path in spec["test_files"]):
        if task["language"] == "python":
            own = checks.python_tests(image, files, spec["required_tests"])
        else:
            names = [name.split(":")[1] for name in spec["required_tests"]]
            own = checks.go_tests(image, files, ".", names)["passed"]

    # Never compile participant tests or the public smoke alongside the hidden suite.
    solution = {path: value for path, value in files.items() if path not in (
        *spec["test_files"], "test_public.py", "public_test.go", "timmy_regressions.json"
    )}
    if family == "holdout":
        cases = _holdout(task, number, solution, image)
        details = {}
    elif family == "slop":
        cases, details = _slop(task, number, solution, baseline, image)
    elif family == "ex-python":
        cases = _python_exercise(task, solution, image)
        details = {}
    else:
        cases, details = _go_exercise(task, solution, image)
    return dict(cases=cases, own=own, details=details)


def _holdout(task, number, files, image):
    cases = {}
    for n, stage in enumerate(_holdout_stages(task, number), 1):
        for index, code in enumerate(stage["checks"], 1):
            cases[f"{n:02}.{index:02}"] = code
    # Checks within a task may share state. Each stage reruns its entire history.
    source = (BENCHMARK / "diagnostic_hard_holdout/reference.py").read_text()
    helper = next(node for node in ast.parse(source).body
                  if isinstance(node, ast.FunctionDef) and node.name == "reference_fair")
    driver = textwrap.dedent("""\
        import json
        from contextlib import contextmanager
        from fractions import Fraction
        from solution import *

        @contextmanager
        def expected(exception):
            try:
                yield
            except exception:
                return
            raise AssertionError("Expected exception")

        def expect_error(operation):
            if isinstance(operation, type) and issubclass(operation, BaseException):
                return expected(operation)
            with expected(ValueError):
                operation()
    """) + "\n" + ast.get_source_segment(source, helper) + "\n" + textwrap.dedent("""\
        for case in __checks:
            try:
                exec(case, globals())
            except Exception:
                passed = False
            else:
                passed = True
            print("CHECK=" + json.dumps({"pass": passed}), flush=True)
    """)
    result = checks.run(image, files, ["python3", "-B", "-c", f"__checks = {list(cases.values())!r}\n" + driver])
    rows = holdout_integrity.streamed_results(
        result.stdout.decode("utf-8", "replace"), len(cases), allow_partial=result.returncode != 0
    )
    if result.returncode and len(rows) == len(cases):
        raise checks.Blocked("The holdout process ended after emitting its report")
    return {name: index < len(rows) and rows[index]["pass"] for index, name in enumerate(cases)}


def _python_exercise(task, files, image):
    exercise = exercises._exercise(_original(task))
    metadata = exercises._files(exercise)
    implementation, = metadata["solution"]
    official = exercise / f"{Path(implementation).stem}_test.py"
    expected = exercises._python_expected(official)
    for name in metadata["test"]:
        files[name] = (exercise / name).read_bytes()
    result = checks.run(image, files, [
        "python3", "-I", "-B", "-c", exercises._PYTHON_TEST_RUNNER, implementation, official.stem,
    ])
    outcomes = set(result.stdout.decode("utf-8", "replace").splitlines())
    return {name: result.returncode == 0 and name in outcomes for name in sorted(expected)}


def _go_exercise(task, files, image):
    from gates import test_names

    if task["family"] == "fx":
        files["behavior_test.go"] = (FX / "behavior_test.go").read_bytes()
        names = test_names(files["behavior_test.go"].decode())
        report = checks.go_tests(image, files, ".", names, selected=True, timeout=15)
        return report["cases"], {"skipped": report["skipped"], "failed_packages": ["."] if report["exit_code"] else []}
    exercise = exercises._exercise(_original(task))
    metadata = exercises._files(exercise)
    names = set()
    disabled = set()
    for path in exercises._go_official_names(exercise, metadata):
        files[path] = (exercise / path).read_bytes()
        source = files[path].decode()
        names.update(test_names(source))
        disabled.update(go_suite.disabled_tests(source))
    excluded = exercises.GO_OFFICIAL_EXCLUDED_TESTS.get(exercise.name)
    skip = [excluded] if excluded else []
    report = checks.go_tests(image, files, ".", names - set(skip), skip=skip, timeout=15)
    return _exercise_cases(report, disabled, skip)


def _exercise_cases(report, disabled, excluded):
    """Keep distinct assertions, including failures, and document inactive official branches."""
    cases = checks.leaf_cases(report)
    inactive = {}
    skipped = []
    for name in report["skipped"]:
        parent, _, label = name.partition("/")
        sibling = [key for key, passed in cases.items()
                   if label and key != name and key.partition("/")[2] == label and passed]
        if parent in disabled and not label:
            inactive[name] = "disabled by the published suite"
        elif len(sibling) == 1:
            # Some tables exercise two methods. A row is applicable to exactly one.
            inactive[name] = sibling[0]
        else:
            skipped.append(name)
            continue
        cases.pop(name, None)
    return cases, {"excluded": excluded, "inactive": inactive, "skipped": skipped,
                   "failed_packages": ["."] if report.get("exit_code") else []}


def _inactive_check(source, test):
    """Only declarations about the checkpoint or a missing upstream input are inactive."""
    for node in ast.walk(source):
        if not isinstance(node, ast.FunctionDef) or node.name != test:
            continue
        for item in node.body:
            if not isinstance(item, ast.If) or not item.body or not isinstance(item.body[0], ast.Expr):
                continue
            call = item.body[0].value
            if not isinstance(call, ast.Call) or ast.unparse(call.func) != "pytest.skip":
                continue
            names = {part.id for part in ast.walk(item.test) if isinstance(part, ast.Name)}
            if "checkpoint_name" in names and not names - {"checkpoint_name", "_skip_for_new_dsl"}:
                return ast.unparse(item.test)
            if names and names <= {"solutions", "broken_solutions", "solution_key", "_solution_key", "lang"}:
                return ast.unparse(item.test)
    return None


def _scb_cases(name, outcomes):
    cases = {}
    skipped = []
    inactive = {}
    sources = {}
    for key, status in outcomes.items():
        if status == "skipped":
            path, _, test = json.loads(key)
            module = Path(path).name
            if module not in sources:
                sources[module] = ast.parse((slop.UPSTREAM / name / "tests" / module).read_bytes())
            condition = _inactive_check(sources[module], test.partition("[")[0])
            if condition:
                inactive[key] = condition
                continue
            skipped.append(key)
        cases[key] = status == "pass"
    return cases, {"skipped": sorted(skipped), "inactive": inactive}


def _slop(task, number, files, baseline, image):
    if os.environ.get("TIMMY_SCB_PILOT_NATIVE"):
        raise checks.Blocked("The full benchmark needs the offline SCB containers")
    name = task["source"]["name"]
    if image != slop.resolve_image(name):
        raise checks.Blocked("SlopCodeBench image was not pinned")
    try:
        submitted = {path: value.decode() for path, value in files.items() if path not in baseline or path == "main.py"}
    except UnicodeDecodeError as error:
        raise checks.InvalidCandidate("SlopCodeBench requires UTF-8 solution files") from error
    report = slop.grade(_original(task), number, submitted, include_cases=True)
    if report.get("status") == "invalid_submission":
        raise checks.InvalidCandidate("Invalid SlopCodeBench submission")
    cases, details = _scb_cases(name, report["cases"])
    return cases, {**details, "startup_errors": report["startup_errors"], "test_isolation": report["test_isolation"]}
