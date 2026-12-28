"""Verify that the offline Kubernetes acceptance needs one complete original run."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import catalog_checks as checks, kind


class KindTest(unittest.TestCase):
    def test_guest_clones_the_read_only_image_and_gives_only_the_test_disk_to_the_vm(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            image = root / "rootfs.ext4"
            image.write_bytes(b"clean")
            image.chmod(0o400)
            scratch = root / "run"
            scratch.mkdir()

            def prepare(args, **options):
                if args[0] == "/bin/cp":
                    target = args[-1]
                    target.write_bytes(args[-2].read_bytes())
                    target.chmod(0o400)
                else:
                    self.assertEqual(args[0], "mke2fs")
                    self.assertEqual((scratch / "test" / "suite").read_bytes(), b"suite")

            with patch.object(kind.subprocess, "run", side_effect=prepare), \
                    patch.object(kind.subprocess, "Popen") as process, \
                    patch.object(checks.runner, "_read_output", return_value=(b"complete", b"")):
                process.return_value.__enter__.return_value.wait.return_value = 0
                self.assertEqual(kind._launch(root, b"suite", scratch), "complete")
                self.assertEqual(process.call_args.args[0], [
                    root / "offline", root / "Image", root / "initrd", scratch / "machine.ext4", scratch / "test.ext4",
                ])
            self.assertEqual(image.stat().st_mode & 0o777, 0o400)
            self.assertEqual((scratch / "machine.ext4").stat().st_mode & 0o777, 0o600)

    def test_only_a_complete_original_test_can_pass(self):
        run = "=== RUN   TestIntegration_RunPod\n"
        passed = "--- PASS: TestIntegration_RunPod (39.03s)\nPASS\nsuite_exit=0\n"
        failed = "--- FAIL: TestIntegration_RunPod (51.42s)\nFAIL\nsuite_exit=1\n"
        self.assertEqual(kind._outcome(run + passed)["status"], "passed")
        self.assertEqual(kind._outcome(run + failed)["status"], "failed")
        for log in (passed, run + "PASS\n", run + passed + failed, run + passed[:-14],
                    run + passed.replace("suite_exit=0", "suite_exit=1"),
                    run + passed.replace("PASS: ", "SKIP: "),
                    run + "Failed to create Kind cluster\n" + failed):
            with self.subTest(log=log), self.assertRaises(checks.Blocked):
                kind._outcome(log)

    def test_guest_output_limit_is_a_candidate_failure_but_timeout_is_not(self):
        machine = {"root": "."}
        with patch.object(kind, "installation", return_value=machine), \
                patch.object(kind, "_build", return_value=b"suite"), \
                patch.object(kind.subprocess, "run", side_effect=lambda command, **kw: command[-1].touch()
                             if command[0] == "/bin/cp" else None), patch.object(kind.subprocess, "Popen"), \
                patch.object(checks.runner, "_read_output") as read:
            read.side_effect = checks.runner.Blocked("output", output_limit_exceeded=True)
            with self.assertRaises(checks.InvalidCandidate):
                kind.check("go", {}, machine)
            read.side_effect = checks.runner.Blocked("timeout")
            with self.assertRaises(checks.Blocked):
                kind.check("go", {}, machine)

    def test_every_check_uses_a_fresh_copy_and_rejects_a_modified_machine(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, TIMMY_FULL_KIND_ROOT=work):
            root = Path(work)
            for name in kind._FILES:
                (root / name).write_bytes(name.encode())
            machine = kind.installation()
            started = []

            def execute(directory, binary, scratch):
                self.assertEqual(directory, root)
                self.assertEqual(binary, b"suite")
                self.assertFalse(any(scratch.iterdir()))
                started.append(scratch)
                return "=== RUN   TestIntegration_RunPod\n--- PASS: TestIntegration_RunPod (1.00s)\nsuite_exit=0"

            with patch.object(kind, "_build", return_value=b"suite"), patch.object(kind, "_launch", execute):
                for _ in range(2):
                    self.assertEqual(kind.check("go", {}, machine)["status"], "passed")
                (root / "rootfs.ext4").write_bytes(b"different system")
                with self.assertRaises(checks.Blocked):
                    kind.check("go", {}, machine)
            self.assertEqual(len(set(started)), 2)
            self.assertFalse(any(path.exists() for path in started))
