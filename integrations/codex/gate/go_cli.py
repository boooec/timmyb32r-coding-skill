"""Go package builds, named test evidence and the compiled CLI."""
import re
from pathlib import Path

from .contracts import decode, observation, test_outcome

TEST_FILES = "*_test.go"
_BINARY = "/binary/out/report"
CLIENT_COMMAND = ["/binary/out/client"]
_CLIENT_PACKAGE = "./.timmy-client"
_CLIENT_OVERLAY = "-overlay=/client/overlay.json"


def command(entry):
    return [_BINARY]


def _target(entry):
    return "." if entry == "." else "./" + entry.removeprefix("./")


def build(sandbox, entry):
    commands = [["go", "build", "-o", "/scratch/build/", "./..."], ["go", "build", "-o", _BINARY, _target(entry)]]
    for invocation in commands:
        result = sandbox.execute(invocation, build=invocation == commands[-1])
        if result.returncode:
            return _failure("build", invocation, result)
    if sandbox.execute(["test", "-x", _BINARY], built=True).returncode:
        return observation("build", "FAIL", {"reason": "missing executable CLI", "command": commands[-1]})
    return observation("build", "PASS", {"commands": commands, "reason": "module and CLI built"})


def build_project(sandbox, entry):
    invocation = ["go", "build", "-o", "/scratch/package", _target(entry)]
    result = sandbox.execute(invocation)
    if result.returncode:
        return _failure("build", invocation, result)
    return observation("build", "PASS", {"command": invocation, "reason": "package built"})


def prepare_client(sandbox, entry, source):
    """Compile the tester's program separately so a compiler exit cannot satisfy an expectation."""
    # Go restricts internal imports to clients inside the parent module.
    client = sandbox.stage_client("main.go", source, package=_CLIENT_PACKAGE)
    invocation = ["go", "list", _CLIENT_OVERLAY, "-deps", "-f", "{{.Dir}}", _CLIENT_PACKAGE]
    result = sandbox.execute(invocation, client=client)
    if result.returncode:
        return _failure("build", invocation, result)
    if str(Path("/project") / entry).encode() not in result.stdout.splitlines():
        return observation("build", "BLOCKED", {"reason": "client does not import the project package"})
    invocation = ["go", "build", _CLIENT_OVERLAY, "-o", CLIENT_COMMAND[0], _CLIENT_PACKAGE]
    result = sandbox.execute(invocation, build=True, client=client)
    if result.returncode:
        failure = _failure("build", invocation, result)
        missing = _client_declarations(result.stderr)
        if missing:
            failure["evidence"]["missing_symbols"] = missing
        return failure
    return None


def tests(sandbox, required, *, entry=None, replay=False):
    invocation = ["go", "test", "-count=1", "-json", _target(entry) if entry else "./..."]
    result = sandbox.execute(invocation)
    status, evidence = test_report(result.stdout, required)
    if "discovered" in evidence and result.returncode != int(bool(evidence["failures"])):
        return observation("tests", "BLOCKED", {
            "reason": "inconsistent Go test exit", "command": invocation, "exit": result.returncode,
            "observed_tests": evidence["discovered"], "failures": evidence["failures"],
            "skipped": evidence["skipped"], "incomplete_test_run": True,
        })
    if result.returncode and status != "FAIL":
        failure = _failure("tests", invocation, result)
        if replay and entry and result.returncode == 1 and not result.stderr:
            missing = _missing_declarations(result.stdout, sandbox.project, entry, required)
            if missing:
                evidence.update(failed=sorted(missing), missing_declarations=missing, unrelated_failures=[])
        failure["evidence"] = {**evidence, **failure["evidence"]}
        failure["evidence"]["observed_tests"] = evidence.get("observed_tests", evidence.get("discovered", []))
        failure["evidence"]["incomplete_test_run"] = bool(failure["evidence"]["observed_tests"])
        return failure
    return observation("tests", status, {"command": invocation, **evidence})


def observed_directories(sandbox, names, *, entry=None):
    """Use Go's own package mapping. Unknown ownership keeps the conservative default."""
    result = sandbox.execute(["go", "list", "-e", "-f", "{{.ImportPath}}\t{{.Dir}}",
                              _target(entry) if entry else "./..."])
    if result.returncode:
        return None
    packages = {name.partition(":")[0] for name in names}
    paths = {}
    for line in result.stdout.splitlines():
        package, _, directory = line.decode("utf-8", "replace").partition("\t")
        if directory == "/project":
            paths[package] = "."
        elif directory.startswith("/project/"):
            paths[package] = directory.removeprefix("/project/")
    if packages <= paths.keys():
        return sorted({paths[name] for name in packages})
    return None


def _failure(check, invocation, result):
    diagnostic = result.stderr + result.stdout
    if any(marker in diagnostic for marker in (
        b"module lookup disabled", b"no required module provides", b"missing go.sum",
        b"no space left", b"requires go >=", b"resource temporarily unavailable",
    )):
        status, reason = "BLOCKED", "Go dependency or resource unavailable"
    else:
        status, reason = "FAIL", "Go compilation or test failed"
    return observation(check, status, {"command": invocation, "exit": result.returncode, "reason": reason})


_UNDEFINED = re.compile(
    r"(?P<file>[^\s:]+\.go):(?P<line>[1-9]\d*):[1-9]\d*: "
    r"(?:undefined: (?:\w+\.)?(?P<symbol>[A-Z]\w*)"
    r"|\w+\.(?P<method>[A-Z]\w*) undefined \(type .+ has no field or method (?P=method)\))"
)


def _client_declarations(raw):
    symbols = []
    for line in raw.decode("utf-8", "replace").splitlines():
        if line.startswith("# "):
            continue
        match = _UNDEFINED.fullmatch(line)
        if not match or match["file"] != "/client/main.go":
            return []
        symbols.append(match["symbol"] or match["method"])
    return symbols


def _missing_declarations(raw, tree, entry, required):
    """Only direct references from the required tests can explain a failed baseline build."""
    events, _, invalid = _events(raw, include_build=True)
    if invalid or not required:
        return {}
    packages = {name.partition(":")[0] for name in required}
    if len(packages) != 1:
        return {}
    target, = packages
    if any("Test" in event or event.get("Package", target) != target for event in events):
        return {}
    build_end = next((index for index, event in enumerate(events) if event["Action"] != "build-output"), len(events))
    if len(events) < build_end + 3:
        return {}
    build, start, *outputs, fail = events[build_end:]
    import_path = build.get("ImportPath")
    if (import_path not in (f"{target} [{target}.test]", f"{target}_test [{target}.test]")
            or build["Action"] != "build-fail" or start["Action"] != "start" or fail["Action"] != "fail"
            or fail.get("FailedBuild") != import_path or any(event["Action"] != "output" for event in outputs)
            or any("Package" not in event for event in events[build_end + 1:])):
        return {}
    missing = {}
    for event in events[:build_end]:
        output = event.get("Output")
        if not isinstance(output, str) or event.get("ImportPath") != import_path:
            return {}
        output = output.rstrip("\n")
        if output == "# " + import_path:
            continue
        match = _UNDEFINED.fullmatch(output)
        if not match:
            return {}
        path = Path(match["file"])
        if not path.name.endswith("_test.go") or path.parent not in (Path("."), Path(entry)):
            return {}
        lines = (tree / entry / path.name).read_text().splitlines()
        line = int(match["line"])
        if line > len(lines):
            return {}
        # A top-level declaration between the test and the diagnostic is not part of the test.
        statement = next((text for text in reversed(lines[:line]) if text and not text[0].isspace()), "")
        test = re.match(r"func (Test\w+)\s*\(", statement)
        if not test or f"{target}:{test[1]}" not in required:
            return {}
        name = f"{target}:{test[1]}"
        symbol = match["symbol"] or match["method"]
        missing.setdefault(name, []).append(symbol)
    return missing if set(missing) == set(required) else {}


def test_report(raw, required):
    """Require paired test and package events, including named regressions."""
    packages = {}
    tested_packages = set()
    passed = set()
    failed = set()
    skipped = set()
    failed_packages = set()
    events, partial, invalid = _events(raw)
    try:
        for event in events:
            action = event["Action"]
            package = event["Package"]
            name = event.get("Test")
            if "FailedBuild" in event:
                raise ValueError("unexpected build failure")
            if not isinstance(package, str) or not package:
                raise ValueError("invalid package name")
            if "Test" in event and (not isinstance(name, str) or not name):
                raise ValueError("invalid test name")
            if action == "start" and name is None and package not in packages:
                packages[package] = set()
                continue
            running = packages.get(package)
            if running is None:
                raise ValueError("unexpected package")
            test = (package, name)
            if action == "run" and name:
                if name in running or any(test in outcomes for outcomes in (passed, failed, skipped)):
                    raise ValueError("unexpected test run")
                running.add(name)
                tested_packages.add(package)
            elif action in ("pass", "fail", "skip") and name:
                running.remove(name)
                if action == "fail":
                    failed.add(test)
                    failed_packages.add(package)
                elif action == "skip":
                    skipped.add(test)
                else:
                    passed.add(test)
            elif action in ("pass", "skip", "fail"):
                if running or (action == "skip" and package in tested_packages):
                    raise ValueError("unexpected package result")
                if (action == "fail") != (package in failed_packages):
                    raise ValueError("unexpected package result")
                packages[package] = None
            elif action not in ("output", "pause", "cont"):
                raise ValueError("unexpected event")
    except (KeyError, TypeError, ValueError, RecursionError):
        invalid = True
    if invalid or any(running is not None for running in packages.values()) or not (passed or failed or skipped):
        return "BLOCKED", {"reason": "incomplete or invalid Go test report",
                           "incomplete_test_run": True, **partial}

    def names(group):
        return {f"{package}:{name}" for package, name in group}

    failures = names(failed)
    status, evidence = test_outcome(names(passed), failures, names(skipped), [], required)
    if "failed" in evidence:
        matched = set(evidence["failed"])
        subtests = tuple(name + "/" for name in matched)
        evidence["unrelated_failures"] = sorted(name for name in failures - matched if not name.startswith(subtests))
    return status, evidence


def _events(raw, *, include_build=False):
    """Retain test starts across interleaved build failures and incomplete packages."""
    events = []
    observed = set()
    failures = set()
    skipped = set()
    invalid = False
    for line in raw.splitlines():
        try:
            event = decode(line)
            if event["Action"] == "build-output" and not include_build:
                continue
            if event["Action"] in ("run", "fail", "skip") and event.get("Test"):
                package, name = event["Package"], event["Test"]
                if not all(isinstance(value, str) and value for value in (package, name)):
                    raise ValueError("invalid test name")
                observed.add(f"{package}:{name}")
                if event["Action"] == "fail":
                    failures.add(f"{package}:{name}")
                elif event["Action"] == "skip":
                    skipped.add(f"{package}:{name}")
            events.append(event)
        except (KeyError, TypeError, ValueError, RecursionError):
            invalid = True
    return events, {"observed_tests": sorted(observed), "failures": sorted(failures),
                    "skipped": sorted(skipped)}, invalid
