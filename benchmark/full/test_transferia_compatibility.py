"""Verify that the public baseline and the external checks stay separate."""

from pathlib import Path
import unittest
from unittest.mock import patch

from benchmark.full import catalog_transferia as transferia
from benchmark.full import catalog_checks as checks


class TransferiaCompatibilityTest(unittest.TestCase):
    def test_only_the_conflicting_pre_change_tests_leave_the_starter(self):
        exclusions = {
            "P07": {"parser_test.go", "utils_json_test.go"},
            "P10": {"snapshot_gzip_test.go", "snapshot_sink_test.go", "util_test.go", "replication_sink_test.go"},
            "P11": {"discovery_test.go"},
            "P13": {"sharding_storage_test.go"},
            "P18": {"build_ddl_for_sink_utils_test.go"},
        }
        for task_id, excluded in exclusions.items():
            with self.subTest(task=task_id):
                task = {"id": task_id}
                _, step = transferia._step(task, 1)
                package = step["package"]
                starter = {"go.mod": b"module demo", f"{package}/public_test.go": b"smoke"}
                original = {**starter, **{f"{package}/{name}": b"old" for name in excluded}}
                with patch.object(transferia, "repository", return_value=Path(".")), \
                        patch.object(transferia, "_source", return_value=original.copy()):
                    visible = transferia.starter(task, {"entry": package})
                    self.assertEqual(visible, starter)
                    self.assertFalse(visible.keys() & set(step["tests"]))
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value=original.copy()):
            self.assertEqual(transferia.starter({"id": "P16"}, {"entry": package}), original)

    def test_p12_keeps_active_connection_checks_in_both_suites(self):
        task = {"id": "P12"}
        _, step = transferia._step(task, 1)
        package = step["package"]
        path = f"{package}/client_test.go"
        original = b"".join(f"func {name}(t *testing.T) {{\n\tt.Skip()\n}}\n".encode()
                            for name in ("TestStorage", "TestSink", "TestWithConnectionRealCluster"))
        original += b"func TestWithConnection(t *testing.T) {}\nfunc TestNewPgConnPoolConfig_DNSError(t *testing.T) {}\n"
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value={path: original}), \
                patch.object(transferia.replay, "git", return_value=original):
            starter = transferia.starter(task, {"entry": package})
            selected = transferia._local_tests(Path("."), "P12", step, {})
        for suite in (starter, selected):
            self.assertEqual(transferia.replay.test_names(suite[path].decode()),
                             {"TestWithConnection", "TestNewPgConnPoolConfig_DNSError"})

    def test_only_live_s3_calls_are_excluded_from_the_public_baseline(self):
        task = {"id": "P14"}
        _, step = transferia._step(task, 1)
        package = step["package"]
        path = f"{package}/snapshot_sink_test.go"
        original = (b'func TestS3Sink(t *testing.T) {\n'
                    b'\tt.Run("testS3SinkUploadTable", testS3SinkUploadTable)\n'
                    b'\tt.Run("testS3SinkUploadTableGzip", testS3SinkUploadTableGzip)\n'
                    b'\tt.Run("testJsonSnapshot", testJsonSnapshot)\n'
                    b'\tt.Run("testRotationParquet", testRotationParquet)\n}\n'
                    b'func TestSnapshotSink_DropTable(t *testing.T) {}\n')
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value={path: original}):
            visible = transferia.starter(task, {"entry": package})
        self.assertEqual(visible[path], b'func TestS3Sink(t *testing.T) {\n'
                         b'\tt.Run("testRotationParquet", testRotationParquet)\n}\n'
                         b'func TestSnapshotSink_DropTable(t *testing.T) {}\n')

    def test_unchanged_requirements_still_count_and_candidate_tests_cannot_replace_them(self):
        task = {"id": "P07", "aliases": []}
        _, step = transferia._step(task, 1)
        package = step["package"]
        spec = {"entry": package, "test_files": [f"{package}/diagnostic_test.go"]}
        active = {path: f"func TestContract{i}(t *testing.T) {{}}".encode()
                  for i, path in enumerate(step["tests"])}
        active[f"{package}/parser_test.go"] = b"func TestClient(t *testing.T) {}"
        active[f"{package}/utils_json_test.go"] = b"func TestProcessPayload(t *testing.T) {}"
        for name in ("test_protobuf_0.bin", "test_protobuf_1.bin"):
            active[f"{package}/testdata/{name}"] = b"current fixture"
        starter = {"go.mod": b"module demo", f"{package}/public_test.go": b"smoke",
                   f"{package}/parser.go": b"initial"}
        submitted = {**starter, f"{package}/parser.go": b"candidate",
                     f"{package}/parser_test.go": b"participant tests"}
        original = submitted.copy()

        def evaluate(image, files, entry, required, **options):
            self.assertEqual(entry, package)
            self.assertTrue(options["selected"])
            self.assertEqual(files[f"{package}/parser_test.go"], active[f"{package}/parser_test.go"])
            self.assertEqual(files[f"{package}/testdata/test_protobuf_0.bin"], b"current fixture")
            return {"cases": {name: name != "TestClient" for name in required}, "skipped": []}

        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "starter", return_value=starter), \
                patch.object(transferia.replay, "git", side_effect=lambda repo, command, key: active[key.split(":", 1)[1]]), \
                patch.object(checks, "go_tests", side_effect=evaluate):
            result = transferia.accept(task, 1, spec, submitted, "image", reference=False)
            self.assertEqual(submitted, original)
            self.assertEqual(result["details"]["additional_cases"], {
                f"{package}:TestClient": False, f"{package}:TestProcessPayload": True,
            })
            self.assertFalse(result["cases"][f"{package}:TestClient"])
            self.assertTrue(result["cases"][f"{package}:TestIndependentCompactFirstIndex"])
            self.assertEqual(len(result["cases"]), 6)
            submitted[f"{package}/public_test.go"] = b"changed"
            with self.assertRaises(checks.InvalidCandidate):
                transferia.accept(task, 1, spec, submitted, "image", reference=False)

    def test_only_the_local_s3_subtest_is_selected(self):
        _, step = transferia._step({"id": "P10"}, 1)
        package = step["package"]
        source = b"func TestS3Sink(t *testing.T) {}\nfunc testRotationParquet(t *testing.T) {}"
        fixture = f"{package}/snapshot_sink_test.go"
        original = {fixture: source, f"{package}/testutil/fake_s3_client.go": b"official client",
                    f"{package}/util_test.go": b"func TestCreateSerializer(t *testing.T) {}"}
        with patch.object(transferia.replay, "git", side_effect=lambda repo, command, key: original[key.split(":", 1)[1]]):
            files = {}
            extra = transferia._local_tests(Path("."), "P10", step, files)
            names = set().union(*(transferia.replay.test_names(body.decode()) for body in extra.values()))
            self.assertEqual(names, {"TestCreateSerializer", "TestLocalSnapshotRotation", "TestSnapshotGzipStream"})
            self.assertEqual(files[fixture], source)
            self.assertIn(b"testRotationParquet(t)", extra[f"{package}/local_snapshot_test.go"])
            self.assertNotIn(fixture, extra)


if __name__ == "__main__":
    unittest.main()
