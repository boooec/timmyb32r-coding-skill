"""Verify that the public baseline and the external checks stay separate."""

from pathlib import Path
import unittest
from unittest.mock import patch

from benchmark.full import catalog, transferia_contracts
from benchmark.full import catalog_transferia as transferia
from benchmark.full import catalog_checks as checks


class TransferiaCompatibilityTest(unittest.TestCase):
    def test_every_stage_publishes_the_calls_used_by_its_external_client(self):
        projects = [task for task in catalog.tasks() if task["family"] == "transferia"]
        self.assertEqual(len(projects), 31)
        self.assertEqual(sum(task["stages"] for task in projects), 60)
        for task in projects:
            for number in range(1, task["stages"] + 1):
                with self.subTest(project=task["id"], stage=number):
                    self._check_public_client(task, number)

    def _check_public_client(self, task, number):
        _, step = transferia._step(task, number)
        entry = {
            "E02": "pkg/providers/clickhouse/schema/ddl_parser",
            "P25": "pkg/providers/clickhouse",
        }.get(task["id"], step["package"])
        module = "example.org/project"
        manifest = {"go.mod": f"module {module}\n".encode()}
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_module_files", return_value=manifest), \
                patch.object(transferia.replay, "git", side_effect=AssertionError("historical tests required")):
            _, spec = catalog._stage(task, number)
        self.assertEqual(spec["entry"], entry)
        description, adapter, tests = transferia_contracts.contract(task["id"], number, f"{module}/{entry}")
        self.assertIn(description, spec["prompt"])
        self.assertIn(description, spec["requirement"])
        self.assertIn(step["prompt"], spec["prompt"])
        if task["id"] == "P06":
            self.assertIn("uint32 or uint64 offsets", description)
        if task["id"] == "P10":
            self.assertIn("<layout>/<schema>/<table>/", description)
        if task["id"] == "E01":
            self.assertIn("testdata/quoted-newline.txt", spec["prompt"])
            self.assertIn("TestStage01", spec["prompt"])
            self.assertEqual("multiline entries" in spec["prompt"], number < 4)
            self.assertEqual("TestStage04 use UnparsedPolicyContinue" in spec["prompt"], number == 4)
        if task["id"] == "E02":
            self.assertIn("ExtractNameClusterEngine(sql string) (onClusterClause, engineStr string, found bool)", description)
            self.assertIn(f"Go package parser, import '{module}/{entry}'", spec["prompt"])
            self.assertIn("ddl.ExtractNameClusterEngine(", tests)
        self.assertIn(f'"{module}/{entry}"', tests)
        self.assertTrue(tests.startswith(f"package {spec['package']}_test\n"))
        solution = {**manifest, spec["test_file"]: b"participant", f"{entry}/public_test.go": b"smoke"}
        if adapter:
            path = f"{entry}/diagnostic_adapter.go"
            self.assertIn(path, spec["prompt"])
            with self.assertRaises(checks.InvalidCandidate):
                transferia._contract_tests(task, number, spec, solution)
            solution[path] = b"participant adapter"
        files, required = transferia._contract_tests(task, number, spec, solution)
        self.assertEqual(files[f"{entry}/independent_contract_test.go"], tests.encode())
        self.assertTrue(required)
        self.assertEqual(required, transferia.replay.test_names(tests))
        self.assertFalse(set(step["tests"]) & files.keys())
        self.assertNotIn(spec["test_file"], files)
        self.assertNotIn(f"{entry}/public_test.go", files)
        if adapter:
            self.assertEqual(files[path], solution[path])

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

    def test_external_clients_cover_split_offsets_and_nested_frames(self):
        cases = {
            "P02": {"TestContractIndexedRecovery", "TestContractSavedIndexZero", "TestContractSinkFailure"},
            "P07": {"TestContractProtobufIndex", "TestContractProtobufPaths", "TestContractJSONNaming"},
        }
        for task_id, expected in cases.items():
            with self.subTest(task=task_id):
                task = {"id": task_id}
                package = transferia._step(task, 1)[1]["package"]
                _, required = transferia._contract_tests(
                    task, 1, {"entry": package, "module": "demo"}, {f"{package}/diagnostic_adapter.go": b"bridge"})
                self.assertLessEqual(expected, required)

    def test_indexed_recovery_publishes_the_grouped_item_acknowledgements(self):
        description, _, tests = transferia_contracts.contract("P02", 1, "demo")
        self.assertIn("one entry per input item", description)
        self.assertIn("including skipped items", description)
        self.assertIn("together in one", description)
        self.assertIn("[42, 42, 42, 42]", description)
        for group in ("10, 10, 10", "11, 11"):
            self.assertIn(f"[]uint64{{{group}}}", tests)
            self.assertNotIn(f"[{group}]", description)
        for mode in ("mixed", "split"):
            self.assertIn(f't.Run("{mode}"', tests)

    def test_p12_keeps_active_connection_checks_in_the_starter(self):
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
            selected, _ = transferia._contract_tests(task, 1, {"entry": package, "module": "demo"},
                                                   {**starter, f"{package}/diagnostic_adapter.go": b"bridge"})
        self.assertEqual(transferia.replay.test_names(starter[path].decode()),
                         {"TestWithConnection", "TestNewPgConnPoolConfig_DNSError"})
        self.assertNotIn(path, selected)
        self.assertIn(b"TestContractStatementBudget", selected[f"{package}/independent_contract_test.go"])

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

    def test_replace_checks_each_upload_and_both_pages_of_parts(self):
        _, _, tests = transferia_contracts.contract("P14", 1, "demo")
        for operation in ("ListParts", "CompleteMultipartUpload"):
            method = tests.split(f"func (s *store) {operation}(", 1)[1].split("\n}", 1)[0]
            self.assertIn("in.Key", method)
            self.assertIn("in.UploadId", method)
        for upload in ("one", "two"):
            for number in (1, 2):
                self.assertIn(f'"{upload}-{number}"', tests)

    def test_reader_at_covers_full_and_short_final_ranges(self):
        _, _, tests = transferia_contracts.contract("P26", 1, "demo")
        self.assertIn("len(payload) - 1024", tests)
        self.assertIn("len(payload) - 512", tests)
        self.assertIn("end == len(payload) && err == io.EOF", tests)
        self.assertIn("require.Error(t, err)", tests)
        self.assertIn("part[:n]", tests)

    def test_assignment_check_selects_the_published_metric_and_partition(self):
        description, _, tests = transferia_contracts.contract("P28", 1, "demo")
        for name in ("replication.source_checked_at", "topic", "partition"):
            self.assertIn(name, description)
            self.assertIn(f'"{name}"', tests)
        self.assertIn('registry.Gauge("unrelated")', tests)
        self.assertNotIn("snapshot.List()[0]", tests)

    def test_unchanged_requirements_still_count_and_candidate_tests_cannot_replace_them(self):
        task = {"id": "P07", "aliases": []}
        _, step = transferia._step(task, 1)
        package = step["package"]
        spec = {"entry": package, "module": "demo", "test_files": [f"{package}/diagnostic_test.go"]}
        starter = {"go.mod": b"module demo", f"{package}/public_test.go": b"smoke",
                   f"{package}/parser.go": b"initial"}
        submitted = {**starter, f"{package}/parser.go": b"candidate",
                     f"{package}/diagnostic_adapter.go": b"adapter",
                     f"{package}/parser_test.go": b"participant tests"}
        original = submitted.copy()

        def evaluate(image, files, entry, required, **options):
            self.assertEqual(entry, package)
            self.assertTrue(options["selected"])
            self.assertNotIn(f"{package}/parser_test.go", files)
            self.assertNotIn(f"{package}/public_test.go", files)
            self.assertIn(b"demo/" + package.encode(), files[f"{package}/independent_contract_test.go"])
            return {"cases": {name: name != "TestContractJSONNaming" for name in required}, "skipped": []}

        with patch.object(transferia, "starter", return_value=starter), \
                patch.object(transferia.replay, "git", side_effect=AssertionError("historical test fetched")), \
                patch.object(checks, "go_tests", side_effect=evaluate):
            result = transferia.accept(task, 1, spec, submitted, "image", reference=False)
            self.assertEqual(submitted, original)
            self.assertFalse(result["cases"][f"{package}:TestContractJSONNaming"])
            self.assertTrue(result["cases"][f"{package}:TestContractProtobufIndex"])
            submitted[f"{package}/public_test.go"] = b"changed"
            with self.assertRaises(checks.InvalidCandidate):
                transferia.accept(task, 1, spec, submitted, "image", reference=False)

    def test_only_the_local_s3_subtest_is_selected(self):
        task = {"id": "P10"}
        _, step = transferia._step(task, 1)
        package = step["package"]
        files, required = transferia._contract_tests(
            task, 1, {"entry": package, "module": "demo"}, {f"{package}/diagnostic_adapter.go": b"bridge"})
        self.assertIn("TestContractRotation", required)
        self.assertNotIn("TestS3Sink", required)
        self.assertNotIn(f"{package}/snapshot_sink_test.go", files)


if __name__ == "__main__":
    unittest.main()
