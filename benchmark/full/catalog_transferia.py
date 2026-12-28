"""Transferia projects and their pinned build inputs."""

import os
from contextlib import nullcontext
from pathlib import Path
import re
import tempfile

import replay
from gates import repair_export, synchronize_fixture
from benchmark.full import go_suite, kind
from benchmark.full import catalog_checks as checks
from benchmark.full import catalog_transferia_probes as probes


_P16_TEST = "TestIntegration_RunPod"
_POSTGRES_PACKAGE = "pkg/providers/postgres/tests"

# These pre-change files either call retired APIs or require a live S3 service.
# The current local checks run separately, from the pinned target revision.
_STARTER_EXCLUSIONS = {
    "P07": {
        "parser_test.go": "The constructor now requires a table name policy.",
        "utils_json_test.go": "JSON conversion now requires a table name policy.",
    },
    "P10": {
        "snapshot_gzip_test.go": "NewSnapshotGzip was replaced by the streaming writer.",
        "snapshot_sink_test.go": "The constructor and object layout changed, and the old tests require S3.",
        "util_test.go": "The snapshot IO holder was replaced by the serializer and writer.",
        "replication_sink_test.go": "Replication requires a live S3 service outside the snapshot contract.",
    },
    "P11": {"discovery_test.go": "The discovery integration requires a live YTsaurus proxy."},
    "P13": {"sharding_storage_test.go": "The sharding integration requires a MongoDB service."},
    "P18": {
        "build_ddl_for_sink_utils_test.go": "The old helper names and replication arguments changed.",
    },
}
_S3_INTEGRATIONS = ("testS3SinkUploadTable", "testS3SinkUploadTableGzip", "testJsonSnapshot")
_LOCAL_TESTS = {
    "P07": ("parser_test.go", "utils_json_test.go"),
    "P10": ("util_test.go",),
    "P12": ("client_test.go",),
    "P18": ("build_ddl_for_sink_utils_test.go",),
}


def repository():
    return Path(os.environ["TIMMY_TRANSFERIA_SOURCE"]).resolve(strict=True)


def verify_history():
    repo = repository()
    for case in replay.catalog().values():
        replay.verify_history(repo, case)
    return replay.TIP


def _module_files(repo, case):
    # Keep one module graph throughout each session. The standalone tasks
    # use the dependency pair accompanying the requested change.
    revision = case["base"] if "steps" in case else case["head"]
    # E02 starts with the same change as P01, which adds the parser dependency.
    if case["id"] == "E02":
        revision = case["steps"][0]["head"]
    files = {name: replay.git(repo, "show", f"{revision}:{name}") for name in ("go.mod", "go.sum")}
    if case["id"] in {"P13", "P14", "P26"}:
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name, content in files.items():
                (root / name).write_bytes(content)
            modfile, _ = replay.build_support(repo, root, case["id"], root)
            files["go.mod"] = modfile.read_bytes()
            files["go.sum"] = modfile.with_suffix(".sum").read_bytes()
        if case["id"] == "P26":
            revision = replay.BUILD_FIX
    # Go reads the manifests of local replacements even before compilation.
    for path in re.findall(rb"(?m)=> (\./\S+)\s*$", files["go.mod"]):
        relative = Path(path.decode())
        if relative.parts[0] != "vendor_patched" or ".." in relative.parts:
            raise ValueError(f"Unexpected Transferia replacement: {relative}")
        for name in ("go.mod", "go.sum"):
            key = (relative / name).as_posix()
            files[key] = replay.git(repo, "show", f"{revision}:{key}")
    return files


def modules(root: Path) -> list[Path]:
    """Export unique dependency graphs for offline preparation. No source or tests."""
    verify_history()
    repo = repository()
    graphs = {}
    for case in replay.catalog().values():
        files = _module_files(repo, case)
        graphs.setdefault(tuple(sorted(files.items())), case["id"])
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Choose an empty directory for Transferia modules")
    folders = []
    for files, name in graphs.items():
        folder = root / name
        for path, content in files:
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        folders.append(folder)
    return folders


def _step(task, number):
    case = replay.catalog()[task["id"]]
    return case, replay.stages(case)[number - 1]


def requires_postgres(task, number):
    _, step = _step(task, number)
    return any(Path(path).parent.as_posix() == _POSTGRES_PACKAGE for path in step["tests"])


def public(task, number):
    case, step = _step(task, number)
    repo = repository()
    module = _module_files(repo, case)["go.mod"].decode().splitlines()[0].split()[1]
    package = step["package"]
    # New packages have no source on the base revision. Only the package
    # declaration is needed to make the public baseline buildable.
    source = replay.git(repo, "show", f"{step['head']}:{step['tests'][0]}")
    name = re.search(rb"(?m)^package\s+(\w+)", source)[1].decode().removesuffix("_test")
    requirements = [stage["prompt"] for stage in replay.stages(case)[:number]]
    prompt = "\n\n".join(requirements)
    if task["id"] == "P02":
        prompt += (
            "\n\nFor the historical replay contract, a batch ending at the saved index zero "
            "acknowledges the skipped offsets immediately. At a positive saved index, retain "
            "the trailing offset group until a later offset establishes completion. If its "
            "remaining items fail, forward the failure before acknowledging that offset."
        )
    prompt += "\n\nKeep the original tests and module files unchanged. Add new tests in new files."
    return dict(entry=package, package=name, module=module, requirement=prompt,
                test_file=f"{package}/diagnostic_test.go")


def _source(repo, revision, case, spec):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "tree"
        replay.extract(repo, revision, root)
        overlay = repair_export(root, Path(work))
        _, support = replay.build_support(repo, root, case["id"], Path(work))
        overlay.update(support)
        files = checks.files(root)
        for path, replacement in overlay.items():
            relative = Path(path).relative_to(root).as_posix()
            if replacement:
                files[relative] = Path(replacement).read_bytes()
            else:
                files.pop(relative)
        files.update(_module_files(repo, case))
    entry = spec["entry"]
    if not any(Path(path).parent.as_posix() == entry and path.endswith(".go")
               and not path.endswith("_test.go") for path in files):
        files[f"{entry}/doc.go"] = f"package {spec['package']}\n".encode()
    files[f"{entry}/public_test.go"] = checks.go_smoke(spec["package"], entry)
    return files


def _client_tests(source):
    """Keep the original file and its helpers. Only upstream-disabled functions leave discovery."""
    for name in sorted(go_suite.disabled_tests(source.decode())):
        declaration = b"func " + name.encode() + b"("
        source = source.replace(declaration, b"func disabled" + name.encode() + b"(")
    return source


def starter(task, spec):
    case, _ = _step(task, 1)
    files = _source(repository(), case["base"], case, spec)
    for name in _STARTER_EXCLUSIONS.get(task["id"], ()):
        files.pop(f"{spec['entry']}/{name}")
    if task["id"] == "P12":
        path = f"{spec['entry']}/client_test.go"
        files[path] = _client_tests(files[path])
    if task["id"] == "P14":
        path = f"{spec['entry']}/snapshot_sink_test.go"
        # Keep the in-memory tests in the same file. Only these calls require a live S3 service.
        for name in _S3_INTEGRATIONS:
            call = f'\tt.Run("{name}", {name})\n'.encode()
            if files[path].count(call) != 1:
                raise checks.Blocked(f"Unexpected S3 integration fixture {name}")
            files[path] = files[path].replace(call, b"")
    return files


def reference_files(task, number, spec):
    """Keep the original visible test tree. Historical checks are installed only for acceptance."""
    case, step = _step(task, number)
    repo = repository()
    result = starter(task, spec)
    if task["id"] == "L01" and number < 8:
        # The logger and its dependencies changed in unrelated commits between
        # the selected requests. Carry just the declared changes on the base.
        for stage in case["steps"][:number]:
            for path in stage["paths"]:
                result[path] = replay.git(repo, "show", f"{stage['head']}:{path}")
        if number >= 3:
            # The public export replaces the private telemetry implementation
            # with a configurable logger. The first three requests use its old name.
            common = "internal/logger/common.go"
            logger = replay.git(repo, "show", f"{replay.LOG_FIX}:{common}")
            result[common] = logger.replace(b"FatalErrorLog", b"OtelLog") if number < 6 else logger
            result.pop("internal/logger/otel_log.go", None)
    else:
        # E02 starts in the doublecloud module. Later upstream commits renamed
        # the module, so only transplant the requested matcher changes.
        revision = case["steps"][0]["head"] if task["id"] == "E02" else step["head"]
        historical = _source(repo, revision, case, spec)
        if task["id"] == "L01":
            # The pinned modules predate the optional OpenTelemetry bridge.
            # Keep their supported logger and carry the later public helpers
            # used by model serialization and the dedicated fatal logger.
            helpers = {"internal/logger/common.go", "internal/logger/log.go",
                       "internal/logger/sanitizer_encoder.go"}
            for path in list(historical):
                if path.startswith("internal/logger/") and path not in helpers:
                    del historical[path]
            historical.update({path: value for path, value in result.items()
                               if path.startswith("internal/logger/") and path not in historical})
        for path in list(result):
            if not path.endswith("_test.go"):
                del result[path]
        result.update({path: content for path, content in historical.items() if not path.endswith("_test.go")})
        if task["id"] == "E02":
            for stage in case["steps"][1:number]:
                for path in stage["paths"]:
                    data = replay.git(repo, "show", f"{stage['head']}:{path}")
                    result[path] = probes.original_imports(data)
    if task["id"] == "P02":
        _offset_reference(result)
    if task["id"] == "P12":
        probes.postgres_reference(result)
    if task["id"] == "E01" and number > 1:
        path = f"{step['package']}/nginx_format.go"
        initial = replay.git(repo, "show", f"{case['steps'][0]['head']}:{path}")
        result[path] = probes.nginx_reference(initial, result[path])
    if task["id"] == "E03" and number >= 3:
        path = f"{step['package']}/parsequeue.go"
        result[path] = probes.kafka_reference(result[path])
    return result


def _offset_reference(files):
    """Keep replay state until a later offset proves an indexed group complete.

    The historical implementation has only write and reply outcomes. The
    independent reference also needs an outcome that leaves the group pending.
    """
    folder = "pkg/middlewares/offsetdedup"
    action = f"{folder}/push_action.go"
    source = f"{folder}/offsetdedup.go"
    changes = [
        (action, "type pushAction struct {", "type pushAction struct {\n\tawaitingTail bool"),
        (source, "\tdefer o.activePushes.Done()", """\tif action.awaitingTail {
\t\treturn
\t}
\tdefer o.activePushes.Done()"""),
        (source, "\to.skipThrough = nil\n\tif len(itemsToWrite) == 0 {", """\tindexed := o.skipThrough.Index > 0
\to.skipThrough = nil
\tif len(itemsToWrite) == 0 {
\t\tif indexed {
\t\t\tready, pending := holdBackTrailingOffsetGroup(skippedOffsets)
\t\t\to.pendingSkippedOffsets = pending
\t\t\tif len(ready) == 0 {
\t\t\t\treturn pushAction{awaitingTail: true}
\t\t\t}
\t\t\tskippedOffsets = ready
\t\t}"""),
    ]
    for path, old, new in changes:
        original = files[path].decode()
        if original.count(old) != 1:
            raise checks.Blocked("The historical offset implementation has changed")
        files[path] = original.replace(old, new).encode()


def _submission(task, spec, files, *, reference):
    initial = starter(task, spec)
    protected = {path: content for path, content in initial.items()
                 if path.endswith(("_test.go", "go.mod", "go.sum"))}
    checks.preserve(files, protected)
    if not reference and not any(
        name.endswith(".go") and not name.endswith("_test.go") and initial.get(name) != content
        for name, content in files.items()
    ):
        raise checks.InvalidCandidate("Missing Go implementation change")
    # Test files written by the author must not alter the external test run.
    return {path: content for path, content in files.items()
            if path != "timmy_regressions.json" and (not path.endswith("_test.go") or path in initial)}


def integration_inputs(task, files):
    """Only for a separate, disposable machine with its own Docker and kind."""
    if task["id"] != "P16":
        raise ValueError("The isolated kind integration belongs to P16")
    _, step = _step(task, 1)
    solution = _submission(task, public(task, 1), files, reference=False)
    path, = step["tests"]
    source = replay.git(repository(), "show", f"{step['head']}:{path}")
    if _P16_TEST not in replay.test_names(source.decode()):
        raise checks.Blocked("Missing P16 integration fixture")
    solution[path] = source
    package = step["package"]
    command = checks.go_command(package, {_P16_TEST}, selected=True, short=False, timeout=900)
    return dict(case=f"{package}:{_P16_TEST}", files=solution, command=command,
                env={**checks.go_environment(), "TEST_KUBERNETES_INTEGRATION": "1"})


def accept(task, number, spec, files, image, *, reference, clickhouse=None,
           postgres_image=None, postgres_go_image=None, kind_vm=None):
    case, step = _step(task, number)
    repo = repository()
    solution = _submission(task, spec, files, reference=reference)
    entry = spec["entry"]
    own = False
    if not reference and all(files.get(path) for path in spec["test_files"]):
        required = {test.split(":")[1] for test in spec["required_tests"]}
        own = checks.go_tests(image, files, entry, required)["passed"]

    hidden = {path: replay.git(repo, "show", f"{step['head']}:{path}") for path in step["tests"]}
    if task["id"] == "E02":
        hidden = {path: probes.original_imports(source) for path, source in hidden.items()}
    name = task["aliases"][0] if number == 1 and task["aliases"] else task["id"]
    probe = replay.extra_test(name)
    if number > 1 and task["aliases"] and (task["id"] != "E01" or number < 4):
        # Keep the independent first-change check until a later requirement
        # explicitly replaces its semantics (quoted multiline records in E01.4).
        probe = probes.retained(replay.extra_test(task["aliases"][0]), task["id"], number)
    first = step["tests"][0]
    if name == "P15":
        hidden[first] = synchronize_fixture(hidden[first].decode()).encode()
    if task["id"] == "E01" and number > 1:
        hidden[first] += probes.NGINX_TYPES
    if probe:
        hidden[first] += b"\n" + probe.encode()
    if task["id"] in _LOCAL_TESTS:
        additional = _local_tests(repo, task["id"], step, solution)
        hidden.update(additional)
    solution.update(hidden)
    packages = {}
    disabled = {}
    for path, source in hidden.items():
        package = Path(path).parent.as_posix()
        packages.setdefault(package, set()).update(replay.test_names(source.decode()))
        if task["id"] == "L01":
            disabled.setdefault(package, set()).update(go_suite.disabled_tests(source.decode()))
    details = dict(packages=sorted(packages), skipped=[], partial=False)
    if number > 1 and probe:
        details["retained"] = sorted(replay.test_names(probe))
    if task["id"] == "E01" and number > 1:
        details.setdefault("retained", []).extend(sorted(replay.test_names(probes.NGINX_TYPES.decode())))
        if reference:
            details["adjustments"] = ["E01.1 field type map applied to the later reader"]
    cases = {}
    if task["id"] == "L01":
        # Old tests in renamed packages can prevent compilation of the newer
        # dependencies. Only the selected stage suites belong to this copy.
        solution = {path: value for path, value in solution.items()
                    if path in hidden or not path.endswith("_test.go")}
        details["adjustments"] = ["Selected historical supplemental suites"]
    service = checks.clickhouse(clickhouse) if clickhouse else nullcontext()
    with service as database:
        for package, required in packages.items():
            if package == _POSTGRES_PACKAGE:
                files = solution
                if number in (12, 16, 18):
                    files = _postgres_files(repo, case, step, number, solution)
                    details["adjustments"].append("Stage module graph and published go-archive build fix")
                    if number in (16, 18):
                        details["adjustments"].append("Published YTsaurus SDK v0.0.35 and non-CGO Datadog source")
                report = _postgres(postgres_go_image or image, files, required, postgres_image, details)
            else:
                active = required - disabled.get(package, set())
                report = checks.go_tests(image, solution, package, active, selected=True,
                                         timeout=180, database=database)
            _record_tests(package, report, disabled.get(package, set()), cases, details)
    if task["id"] in _LOCAL_TESTS:
        names = sorted(f"{entry}:{name}" for source in additional.values()
                       for name in replay.test_names(source.decode()))
        details["adjustments"] = ["Selected the current local checks for the changed package API"]
        details["additional_cases"] = {name: cases[name] for name in names}
    if task["id"] in _STARTER_EXCLUSIONS:
        details["excluded_starter_tests"] = {
            f"{entry}/{name}": reason for name, reason in _STARTER_EXCLUSIONS[task["id"]].items()
        }
    if task["id"] == "P12":
        source = replay.git(repo, "show", f"{step['head']}:{entry}/client_test.go")
        for name in sorted(go_suite.disabled_tests(source.decode())):
            details.setdefault("inactive", {})[f"{entry}:{name}"] = "disabled by the published suite"
    if task["id"] == "P14":
        details["excluded_starter_tests"] = {
            f"{entry}:TestS3Sink/{name}": "Requires a live S3 service." for name in _S3_INTEGRATIONS
        }
    if task["id"] == "P16":
        case_name = f"{entry}:{_P16_TEST}"
        details["integration"] = {
            "case": case_name,
            "required": "Isolated Docker and kind with a fresh cluster, temporary kubeconfig and BusyBox",
            "environment": "TEST_KUBERNETES_INTEGRATION=1",
            "status": "skipped" if case_name in details["skipped"] else "failed",
        }
        if kind_vm and case_name in details["skipped"]:
            outcome = kind.check(image, solution, kind_vm)
            details["integration"].update(outcome)
            details["skipped"].remove(case_name)
            cases[case_name] = outcome["status"] == "passed"
    if task["id"] == "P02":
        details["diagnostics"] = _offset_diagnostics(repo, step, solution, image, reference)
    boundary = name if name.startswith("P") else f"{name}-{number}"
    _boundary(boundary, step, solution, image, cases, details, postgres_image=postgres_image)
    return dict(cases=cases, own=own, details=details)


def _local_tests(repo, task_id, step, solution):
    """Keep the original checks of unchanged behavior in the disposable evaluation tree."""
    package = step["package"]
    revision = step["head"]
    extra = {}
    for name in _LOCAL_TESTS[task_id]:
        path = f"{package}/{name}"
        extra[path] = replay.git(repo, "show", f"{revision}:{path}")
        if task_id == "P12":
            extra[path] = _client_tests(extra[path])
    if task_id == "P07":
        # The encoded message indexes changed with the new parser.
        for name in ("test_protobuf_0.bin", "test_protobuf_1.bin"):
            path = f"{package}/testdata/{name}"
            solution[path] = replay.git(repo, "show", f"{revision}:{path}")
    if task_id == "P10":
        # Reuse the published in-memory rotation subtest without starting the
        # other TestS3Sink subtests, which require an external S3 service.
        for name in ("snapshot_sink_test.go", "testutil/fake_s3_client.go"):
            path = f"{package}/{name}"
            fixture = replay.git(repo, "show", f"{revision}:{path}")
            if path in solution and solution[path] != fixture:
                raise checks.InvalidCandidate(f"Conflicting external fixture: {path}")
            solution[path] = fixture
        extra[f"{package}/local_snapshot_test.go"] = probes.SNAPSHOT_CHECKS
    return extra


def _record_tests(package, report, disabled, cases, details):
    """Keep unconditional upstream skips out of the acceptance IDs even on build errors."""
    if report.get("exit_code"):
        details.setdefault("failed_packages", []).append(package)
    for name in sorted(disabled):
        details.setdefault("inactive", {})[f"{package}:{name}"] = "disabled by the published suite"
    cases.update({f"{package}:{name}": value for name, value in report["cases"].items() if name not in disabled})
    details["skipped"].extend(f"{package}:{name}" for name in report["skipped"] if name not in disabled)


def _postgres_files(repo, case, step, number, solution):
    """Prepare a separate external build context for the PostgreSQL integration tests."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        for path in ("go.mod", "go.sum"):
            (root / path).write_bytes(replay.git(repo, "show", f"{step['head']}:{path}"))
        # The public export fixes the Docker archive API via a pinned replacement.
        modfile, _ = replay.build_support(repo, root, "P13", root)
        files = {**solution, "go.mod": modfile.read_bytes(), "go.sum": modfile.with_suffix(".sum").read_bytes()}
    if number in (16, 18):
        # Both snapshots use a field introduced in the SDK version selected by
        # the later public build fix. Preserve its checksums and the Go sources.
        module = b"go.ytsaurus.tech/yt/go v0.0.35"
        sums = replay.git(repo, "show", f"{replay.BUILD_FIX}:go.sum").splitlines(keepends=True)
        hashes = [line for line in sums if line.startswith((module + b" ", module + b"/go.mod "))]
        if len(hashes) != 2:
            raise checks.Blocked("Missing YTsaurus SDK checksums")
        files["go.mod"] += b"\nreplace go.ytsaurus.tech/yt/go => " + module + b"\n"
        files["go.sum"] += b"\n" + b"".join(hashes)
        # The earlier public file is identical apart from its CGO build tags.
        path = "pkg/providers/datadog/sink.go"
        original = replay.git(repo, "show", f"{case['steps'][11]['head']}:{path}")
        if files.get(path) == b"//go:build cgo\n// +build cgo\n\n" + original:
            files[path] = original
    return files


def _postgres(image, files, required, postgres_image, details, *, package=_POSTGRES_PACKAGE):
    integration = {
        "required": "Isolated PostgreSQL with pg_dump and the PG_LOCAL_* recipe environment",
        "cases": sorted(f"{package}:{name}" for name in required),
    }
    details["integration"] = integration
    if not postgres_image:
        details["incomplete"] = True
        integration["status"] = "unavailable"
        return {"cases": dict.fromkeys(required, False), "skipped": sorted(required)}
    from benchmark.full import postgres

    report = postgres.go_tests(image, files, package, required, postgres_image=postgres_image)
    integration["status"] = "passed" if report["passed"] else "failed"
    return report


def _offset_diagnostics(repo, step, files, image, reference):
    package = step["package"]
    probe = replay.HERE / "probes/zero_index_test.go"
    result = checks.go_tests(image, {**files, f"{package}/{probe.name}": probe.read_bytes()},
                             package, {"TestReplayZeroIndexTailFailure"}, selected=True)
    diagnostics = {"zero_index": result["cases"]}
    if reference:
        original = dict(files)
        for name in ("offsetdedup.go", "push_action.go"):
            path = f"{package}/{name}"
            original[path] = replay.git(repo, "show", f"{step['head']}:{path}")
        required = replay.test_names(original[step["tests"][0]].decode())
        historical = checks.go_tests(image, original, package, required, selected=True)
        diagnostics["historical"] = historical["cases"]
    return diagnostics


def _boundary(name, step, files, image, cases, details, *, postgres_image=None):
    if name not in {"P05", "P06", "P12", "P25", "E01-4", "E03-3", "E03-4"}:
        return
    if name == "P12":
        probe = step["package"], probes.POSTGRES_BUDGET
    elif name == "P25":
        # This revision has a host-discovery factory taking a cooldown snapshot.
        # Its own caller tests exercise retries and preservation of that snapshot.
        package = "pkg/providers/clickhouse"
        fixture = f"{package}/sink_failover_test.go"
        source = replay.git(repository(), "show", f"{step['head']}:{fixture}").decode()
        files = {path: value for path, value in files.items() if path != fixture}
        probe = package, source
    elif name == "E01-4":
        probe = replay.boundary.NGINX, probes.nginx(replay.boundary)
    elif name in {"P05", "E03-3", "E03-4"}:
        kafka = replay.boundary.kafka
        probe = kafka.PACKAGE, probes.kafka(kafka, name, files)
    else:
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for path, content in files.items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            probe = replay.boundary._source(name, root)
    if not probe:
        details["boundary"] = "unsupported"
        details["incomplete"] = True
        return
    package, source = probe
    if name in {"P05", "E03-3", "E03-4"}:
        # The pinned revision exposes the partitioned source through this
        # interface. Its historical Kafka tests use a different constructor.
        files = {path: value for path, value in files.items()
                 if not (Path(path).parent.as_posix() == package and path.endswith("_test.go"))}
        details["adjustments"] = ["Kafka provider registration through PartitionableSource"]
        if name != "P05":
            files = probes.kafka_source_only(kafka, files)
            details["adjustments"].append("Kafka probes use the source side of the provider")
    required = replay.test_names(source)
    test = f"{package}/independent_boundary_test.go"
    if test in files or not required:
        raise checks.Blocked("Invalid independent Transferia boundary probe")
    files = {**files, test: source.encode()}
    if name == "P12":
        result = _postgres(image, files, required, postgres_image, details, package=package)
    else:
        result = checks.go_tests(image, files, package, required, selected=True, timeout=180)
    _record_tests(package, result, set(), cases, details)
    details["boundary"] = package
