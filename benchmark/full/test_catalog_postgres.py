"""Offline tests for the disposable PostgreSQL evaluation payload."""

import subprocess
import json
import tarfile
import unittest
from unittest.mock import patch

from benchmark.full import catalog_postgres as pg


class PostgreSQLPayloadTest(unittest.TestCase):
    def test_only_the_database_network_and_the_trusted_executable_are_exposed(self):
        def capture(name, args, payload, timeout):
            self.assertIn("--network=container:" + database, args)
            self.assertIn("--read-only", args)
            self.assertIn("--cap-drop=ALL", args)
            self.assertNotIn("-v", args)
            self.assertEqual(args[-2:], ["go", "test"])
            with tarfile.open(fileobj=payload) as archive:
                self.assertEqual(archive.getnames(), ["submission/project.go", "tools/bin/pg_dump"])
                self.assertEqual(archive.getmember("tools/bin/pg_dump").mode, 0o555)
                self.assertEqual(archive.extractfile("tools/bin/pg_dump").read(), b"trusted")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        database = "timmy-full-db-" + "0" * 32
        with patch.object(pg.checks, "_execute", side_effect=capture) as execute:
            pg.run("image", {"project.go": b"candidate"}, ["go", "test"], env={}, database=database,
                   tools={"bin/pg_dump": b"trusted"}, timeout=30)
            with self.assertRaises(ValueError):
                pg.run("image", {"../tools/pg_dump": b"candidate"}, ["go", "test"], env={},
                       database=database, tools={"bin/pg_dump": b"trusted"}, timeout=30)
            execute.assert_called_once()

    def test_named_go_failure_wins_over_diagnostic_text(self):
        events = [
            dict(Action="start", Package="demo"),
            dict(Action="run", Package="demo", Test="TestAPI"),
            dict(Action="output", Package="demo", Test="TestAPI", Output="permission denied"),
            dict(Action="fail", Package="demo", Test="TestAPI"),
            dict(Action="fail", Package="demo"),
        ]
        process = subprocess.CompletedProcess([], 1, b"\n".join(json.dumps(e).encode() for e in events), b"")
        with patch.object(pg.checks, "run", return_value=process):
            report = pg.checks.go_tests("image", {}, ".", {"TestAPI"})
        self.assertEqual(report["cases"], {"TestAPI": False})
        self.assertEqual(pg.go_result(process, {"TestAPI"}), report)

    def test_unavailable_offline_dependency_blocks_the_run(self):
        process = subprocess.CompletedProcess([], 1, b"", b"module lookup disabled")
        with self.assertRaises(pg.checks.Blocked):
            pg.go_result(process, {"TestAPI"})


if __name__ == "__main__":
    unittest.main()
