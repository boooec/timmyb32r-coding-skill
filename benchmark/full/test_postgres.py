"""Exercise the evaluator lifecycle without Docker or external services."""

from ipaddress import IPv4Address
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from benchmark.full import postgres


_IMAGE = "sha256:" + "a" * 64
_PACKAGE = "pkg/providers/postgres/tests"
_TEST = "TestSlotHappyPath"


def _go_output(outcome):
    package = "github.com/transferia/transferia/" + _PACKAGE
    events = [
        {"Action": "start", "Package": package},
        {"Action": "run", "Package": package, "Test": _TEST},
        {"Action": outcome, "Package": package, "Test": _TEST},
        {"Action": "pass" if outcome == "skip" else outcome, "Package": package},
    ]
    output = b"\n".join(json.dumps(event).encode() for event in events)
    return subprocess.CompletedProcess([], int(outcome == "fail"), output, b"")


def _docker(*args, **_):
    stdout = b""
    if "psql" in args:
        stdout = b"timmy_probe\n"
    elif args[-1].endswith("pg_dump"):
        stdout = b"dump"
    elif args[-1].endswith("libpq.so.5"):
        stdout = b"client"
    return subprocess.CompletedProcess(args, 0, stdout, b"")


def _run():
    return postgres.go_tests("go", {"go.mod": b"module demo"}, _PACKAGE, {_TEST},
                             postgres_image=_IMAGE, timeout=30)


def _database_name(args):
    return args[args.index("--name") + 1]


class PostgresTest(unittest.TestCase):
    def test_isolated_database_and_named_go_test(self):
        with patch.object(postgres, "_docker", side_effect=_docker) as driver, \
                patch.object(postgres.pg_checks, "run", return_value=_go_output("pass")) as run:
            result = _run()

        self.assertTrue(result["passed"])
        self.assertEqual(result["cases"], {_TEST: True})
        start = driver.call_args_list[0].args
        name = _database_name(start)
        self.assertRegex(name, r"^timmy-full-db-[0-9a-f]{32}$")
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                     "--user=999:999", "--pull=never", "wal_level=logical",
                     "output_plugin_libraries=wal2json", _IMAGE):
            self.assertIn(flag, start)
        self.assertTrue(any(flag.startswith("--tmpfs=/var/lib/postgresql/data:") for flag in start))
        self.assertFalse(any(flag.startswith(("-v", "-p", "--volume", "--mount", "--publish", "--privileged"))
                             for flag in start))
        self.assertEqual(driver.call_args.args, ("rm", "-f", name))

        command = run.call_args.args[2]
        self.assertEqual(command[-3:], ["-run", f"^({_TEST})$", "./" + _PACKAGE])
        self.assertIn("-json", command)
        self.assertIn("-mod=readonly", command)
        self.assertIn("-timeout=30s", command)
        self.assertNotIn("-short", command)
        params = run.call_args.kwargs
        self.assertGreater(params["timeout"], 30 + 360)
        self.assertEqual(params["database"], name)
        self.assertEqual(params["tools"], {"bin/pg_dump": b"dump", "lib/libpq.so.5": b"client"})
        env = params["env"]
        self.assertEqual(env["USE_TESTCONTAINERS"], "0")
        self.assertEqual(env["GOPROXY"], "off")
        self.assertTrue(IPv4Address(env["PG_LOCAL_HOST"]).is_loopback)
        self.assertIn("listen_addresses=" + env["PG_LOCAL_HOST"], start)
        self.assertIn("port=" + env["PG_LOCAL_PORT"], start)
        for key, option in (("USER", "USER"), ("DATABASE", "DB"), ("PASSWORD", "PASSWORD")):
            self.assertIn(f"--env=POSTGRES_{option}=" + env["PG_LOCAL_" + key], start)
        self.assertEqual(Path(env["PG_LOCAL_BIN_PATH"]).parent, Path(env["LD_LIBRARY_PATH"]).parent)

    def test_unavailable_extension_blocks_before_candidate_and_removes_container(self):
        startup = subprocess.CompletedProcess([], 0, b"", b"")
        connecting = subprocess.CompletedProcess([], 2, b"", b"Connection refused")
        missing = subprocess.CompletedProcess([], 3, b"", b"could not access file wal2json")
        with patch.object(postgres, "_docker", side_effect=[startup, connecting, missing, startup]) as driver, \
                patch.object(postgres.time, "sleep") as sleep, patch.object(postgres.pg_checks, "run") as run:
            with self.assertRaisesRegex(postgres.checks.Blocked, "wal2json"):
                _run()
        name = _database_name(driver.call_args_list[0].args)
        self.assertIn("pg_create_logical_replication_slot('timmy_probe', 'wal2json', true)",
                      driver.call_args_list[2].args[-1])
        self.assertEqual(driver.call_args.args, ("rm", "-f", name))
        sleep.assert_called_once()
        run.assert_not_called()

    def test_candidate_interruption_and_skip_get_distinct_databases(self):
        results = [postgres.checks.Blocked("interrupted"), _go_output("skip")]
        with patch.object(postgres, "_docker", side_effect=_docker) as driver, \
                patch.object(postgres.pg_checks, "run", side_effect=results) as run:
            with self.assertRaisesRegex(postgres.checks.Blocked, "interrupted"):
                _run()
            result = _run()
        names = [call.kwargs["database"] for call in run.call_args_list]
        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0], names[1])
        self.assertEqual([call.args[-1] for call in driver.call_args_list if call.args[0] == "rm"], names)
        self.assertFalse(result["passed"])
        self.assertEqual(result["skipped"], [_TEST])

    def test_startup_timeout_releases_its_own_name(self):
        timeout = subprocess.TimeoutExpired(["docker", "run"], 30)
        removed = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(postgres.subprocess, "run", side_effect=[timeout, removed]) as driver:
            with self.assertRaisesRegex(postgres.checks.Blocked, "container run failed"):
                _run()
        start = driver.call_args_list[0].args[0]
        name = _database_name(start)
        self.assertEqual(driver.call_args.args[0], ["docker", "rm", "-f", name])

    def test_cleanup_failure_cannot_replace_the_candidate_failure(self):
        def docker(*args, **options):
            if args[0] == "rm":
                raise postgres.checks.Blocked("cleanup timed out")
            return _docker(*args, **options)

        for failure in (postgres.checks.InvalidCandidate("output"), postgres.checks.Blocked("wal2json")):
            with self.subTest(failure=failure), patch.object(postgres, "_docker", side_effect=docker), \
                    patch.object(postgres.pg_checks, "run", side_effect=failure), \
                    self.assertRaisesRegex(type(failure), str(failure)):
                _run()

    def test_failed_go_package_is_not_replayed_when_cleanup_fails(self):
        def docker(*args, **options):
            if args[0] == "rm":
                raise postgres.checks.Blocked("cleanup timed out")
            return _docker(*args, **options)

        with patch.object(postgres, "_docker", side_effect=docker), \
                patch.object(postgres.pg_checks, "run", return_value=_go_output("fail")):
            result = _run()
        self.assertFalse(result["passed"])
        self.assertFalse(result["cases"][_TEST])

    def test_incomplete_cleanup_blocks_an_otherwise_successful_run(self):
        def docker(*args, **options):
            if args[0] == "rm":
                return subprocess.CompletedProcess(args, 1, b"", b"cannot remove container")
            return _docker(*args, **options)

        with patch.object(postgres, "_docker", side_effect=docker), \
                patch.object(postgres.pg_checks, "run", return_value=_go_output("pass")):
            with self.assertRaisesRegex(postgres.checks.Blocked, "remove"):
                _run()


if __name__ == "__main__":
    unittest.main()
