"""Run one original Kubernetes integration test in a disposable, offline Linux VM."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

from . import catalog_checks as checks


_FILES = ("offline", "Image", "initrd", "rootfs.ext4")
_EXCLUSIVE = threading.Lock()
_NAME = "TestIntegration_RunPod"
_LIMIT = 128 * 1024 * 1024


def installation():
    path = os.environ.get("TIMMY_FULL_KIND_ROOT")
    if not path:
        return None
    root = Path(path)
    if not root.is_absolute() or root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise checks.Blocked("A private directory is required for the offline kind machine")
    hashes = {}
    for name in _FILES:
        file = root / name
        if file.is_symlink() or not file.is_file():
            raise checks.Blocked(f"Missing kind component {name}")
        with file.open("rb") as stream:
            hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(root=str(root), files=hashes)


def _build(image, files):
    command = ["sh", "-ec",
               "output=$(mktemp) && go test -c -ldflags '-s -w' -mod=readonly -p=2 "
               "-o \"$output\" ./pkg/container >&2 && exec cat \"$output\""]
    result = checks.run(image, files, command, env=checks.go_environment(), timeout=300, output_limit=_LIMIT)
    if result.returncode or not result.stdout.startswith(b"\x7fELF"):
        raise checks.Blocked("Cannot compile the original integration suite")
    return result.stdout


def _launch(root, binary, work):
    # The host never mounts or reads a guest-written filesystem. Only the console
    # returns data. Both disks are private to one run and discarded on exit.
    project = work / "test"
    project.mkdir()
    path = project / "suite"
    path.write_bytes(binary)
    path.chmod(0o500)
    inputs, disk = work / "test.ext4", work / "machine.ext4"
    subprocess.run(["mke2fs", "-q", "-t", "ext4", "-m", "0", "-d", project, inputs, "192M"],
                   check=True, timeout=30, capture_output=True)
    subprocess.run(["/bin/cp", "-c", root / "rootfs.ext4", disk], check=True, timeout=30)
    disk.chmod(0o600)
    command = [root / "offline", root / "Image", root / "initrd", disk, inputs]
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        deadline = time.monotonic() + 1050
        try:
            stdout, stderr = checks.runner._read_output(process, deadline)
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
        except (checks.runner.Blocked, subprocess.TimeoutExpired) as error:
            process.kill()
            if isinstance(error, checks.runner.Blocked) and error.evidence["output_limit_exceeded"]:
                raise checks.InvalidCandidate("Kubernetes test output exceeds the sandbox limit") from error
            raise checks.Blocked("The isolated kind machine did not finish") from error
    if code or stderr:
        raise checks.Blocked("The offline machine failed to shut down normally")
    return stdout.decode("utf-8", "replace")


def _outcome(log):
    lines = log.splitlines()
    started = lines.count(f"=== RUN   {_NAME}") == 1
    passed = sum(bool(re.fullmatch(rf"--- PASS: {_NAME} \(\d+\.\d+s\)", line)) for line in lines)
    failed = sum(bool(re.fullmatch(rf"--- FAIL: {_NAME} \(\d+\.\d+s\)", line)) for line in lines)
    if not started or passed + failed != 1 or lines.count(f"suite_exit={failed}") != 1:
        raise checks.Blocked("No complete evidence of the Kubernetes integration test")
    if failed and any("Failed to create Kind cluster" in line for line in lines):
        raise checks.Blocked("The isolated kind cluster did not start")
    return dict(status="passed" if passed else "failed", console=log)


def check(image, files, machine):
    """Compile the selected tests offline. Start an independent VM for every candidate."""
    with _EXCLUSIVE, tempfile.TemporaryDirectory(prefix="timmy-kind-") as work:
        if installation() != machine:
            raise checks.Blocked("The kind machine changed during the benchmark")
        binary = _build(image, files)
        log = _launch(Path(machine["root"]), binary, Path(work))
    return {**_outcome(log), "suite_sha256": hashlib.sha256(binary).hexdigest()}
