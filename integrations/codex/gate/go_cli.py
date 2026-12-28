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
    if result.returncode:
        if result.returncode != 1 or status != "FAIL":
            failure = _failure("tests", invocation, result)
            if replay and entry and result.returncode == 1 and not result.stderr:
                missing = _missing_declarations(result.stdout, sandbox.project, entry, required)
                if missing:
                    evidence.update(failed=sorted(missing), missing_declarations=missing, unrelated_failures=[])
            failure["evidence"] = {**evidence, **failure["evidence"]}
            failure["evidence"]["observed_tests"] = evidence.get("observed_tests", evidence.get("discovered", []))
            failure["evidence"]["incomplete_test_run"] = bool(failure["evidence"]["observed_tests"])
            return failure
    elif status == "FAIL":
        return observation("tests", "BLOCKED", {**evidence, "reason": "inconsistent Go test exit"})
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
    events, partial, invalid = _events(raw, include_build=True)
    if invalid or partial["observed_tests"] or not required:
        return {}
    packages = {name.partition(":")[0] for name in required}
    if len(packages) != 1:
        return {}
    target, = packages
    missing = {}
    diagnostics = set()
    failed_builds = set()
    package_failed = False
    for event in events:
        if event["Action"] == "build-fail":
            name = event.get("ImportPath")
            if not isinstance(name, str) or not name.endswith(f" [{target}.test]"):
                return {}
            failed_builds.add(name)
        if event["Action"] == "fail":
            package_failed = event.get("Package") == target and event.get("FailedBuild") in failed_builds
        if event["Action"] != "build-output":
            continue
        output = event.get("Output")
        name = event.get("ImportPath")
        if not isinstance(output, str) or not isinstance(name, str) or not name.endswith(f" [{target}.test]"):
            return {}
        output = output.rstrip("\n")
        if output == "# " + name:
            continue
        match = _UNDEFINED.fullmatch(output)
        if not match:
            return {}
        diagnostics.add(name)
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
    if not package_failed or diagnostics != failed_builds:
        return {}
    return missing if set(missing) == set(required) else {}


def test_report(raw, required):
    """Require paired test and package events, including named regressions."""
    packages = set()
    running = set()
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
            if action == "start" and not name and package not in packages:
                packages.add(package)
            elif package not in packages:
                raise ValueError("unexpected package")
            elif action == "run" and name and (package, name) not in running | passed | failed | skipped:
                running.add((package, name))
            elif action in ("pass", "fail", "skip") and name:
                if action == "fail":
                    failed.add((package, name))
                    failed_packages.add(package)
                elif action == "skip":
                    skipped.add((package, name))
                else:
                    passed.add((package, name))
                running.remove((package, name))
            elif action in ("pass", "skip", "fail") and not name:
                if (action == "fail") != (package in failed_packages):
                    raise ValueError("unexpected package result")
                packages.remove(package)
            elif action not in ("output", "pause", "cont"):
                raise ValueError("unexpected event")
    except (KeyError, TypeError, ValueError, RecursionError):
        invalid = True
    if invalid or running or packages or not (passed or failed or skipped):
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
