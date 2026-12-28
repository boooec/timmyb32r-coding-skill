"""Disposable PostgreSQL 16 for the Transferia tests using PG_LOCAL_*."""

from contextlib import contextmanager
from ipaddress import IPv4Address
import os
import re
import subprocess
import sys
import time
import uuid

from benchmark.full import catalog_checks as checks
from benchmark.full import catalog_postgres as pg_checks


_HOST = str(IPv4Address(0x7F000001))
_PORT = "5432"
_USER = "postgres"
_DATABASE = "postgres"
_PASSWORD = "123"  # Public fixture from pgrecipe.PostgresContainer.
_TOOLS = checks.slop.SCRATCH / "tools"
_BUILD_TIMEOUT_SECONDS = 12 * 60


def image_id():
    return checks.image_id(os.environ["TIMMY_FULL_POSTGRES_IMAGE"])


def go_tests(image, files, package, required, *, postgres_image, timeout=180):
    """Run the original named tests against a fresh database on private loopback."""
    command = checks.go_command(package, required, selected=True, short=False, timeout=timeout)
    env = {
        **checks.go_environment(),
        "USE_TESTCONTAINERS": "0",
        "PG_LOCAL_HOST": _HOST,
        "PG_LOCAL_PORT": _PORT,
        "PG_LOCAL_USER": _USER,
        "PG_LOCAL_PASSWORD": _PASSWORD,
        "PG_LOCAL_DATABASE": _DATABASE,
        "PG_LOCAL_BIN_PATH": str(_TOOLS / "bin"),
        "LD_LIBRARY_PATH": str(_TOOLS / "lib"),
    }
    report = None
    try:
        with _database(postgres_image) as name:
            # Go starts its test timer after compiling the full provider dependency graph.
            result = pg_checks.run(image, files, command, env=env, database=name,
                                   tools=_client(name), timeout=timeout + _BUILD_TIMEOUT_SECONDS)
            report = pg_checks.go_result(result, required)
    except checks.Blocked:
        if report is None or report["exit_code"] == 0:
            raise
    return report


@contextmanager
def _database(image):
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise checks.Blocked("Expected a pinned PostgreSQL image ID")
    name = f"timmy-full-db-{uuid.uuid4().hex}"
    try:
        _docker(
            "run", "--pull=never", "--detach", "--rm", "--name", name,
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=128", "--cpus=1", "--memory=1g", "--user=999:999",
            "--tmpfs=/var/lib/postgresql/data:rw,nosuid,nodev,size=512m,uid=999,gid=999,mode=0700",
            "--tmpfs=/var/run/postgresql:rw,nosuid,nodev,size=16m,uid=999,gid=999,mode=0700",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=32m,uid=999,gid=999,mode=0700",
            f"--env=POSTGRES_USER={_USER}", f"--env=POSTGRES_PASSWORD={_PASSWORD}",
            f"--env=POSTGRES_DB={_DATABASE}", image, "postgres",
            "-c", f"listen_addresses={_HOST}", "-c", f"port={_PORT}",
            "-c", "wal_level=logical", "-c", "output_plugin_libraries=wal2json",
            "-c", "max_replication_slots=64", "-c", "max_wal_senders=4",
            timeout=30,
        )
        _wait_for_database(name)
        yield name
    finally:
        failure = sys.exception()
        try:
            removed = _docker("rm", "-f", name, check=False)
            if removed.returncode and b"No such container" not in removed.stderr:
                raise checks.Blocked("Could not remove the disposable PostgreSQL container")
        except checks.Blocked as cleanup:
            if failure is None:
                raise
            failure.add_note(str(cleanup))


def _wait_for_database(name):
    # A temporary slot proves the plugin is allowed and disappears when psql disconnects.
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        result = _docker(
            "exec", f"--env=PGPASSWORD={_PASSWORD}", name, "psql", "-XAtq", "--no-password",
            "--set=ON_ERROR_STOP=1", "-h", _HOST, "-p", _PORT, "-U", _USER, "-d", _DATABASE,
            "-c", "SELECT slot_name FROM pg_create_logical_replication_slot('timmy_probe', 'wal2json', true)",
            timeout=5, check=False,
        )
        if result.returncode == 0 and result.stdout.strip() == b"timmy_probe":
            return
        if result.returncode != 2:
            raise checks.Blocked("PostgreSQL requires logical replication and wal2json")
        time.sleep(0.5)
    raise checks.Blocked("PostgreSQL did not accept connections in time")


def _client(name):
    # Export only the matching client and its missing library before running the submission.
    dump = _docker("exec", name, "cat", "/usr/lib/postgresql/16/bin/pg_dump").stdout
    libpq = _docker("exec", name, "sh", "-ec", "cat /usr/lib/*-linux-gnu/libpq.so.5").stdout
    return {"bin/pg_dump": dump, "lib/libpq.so.5": libpq}


def _docker(*args, timeout=15, check=True):
    try:
        return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, check=check)
    except (OSError, subprocess.SubprocessError) as error:
        raise checks.Blocked(f"PostgreSQL container {args[0]} failed") from error
