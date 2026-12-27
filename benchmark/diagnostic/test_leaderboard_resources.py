"""Resource diagnostics with small synthetic inputs and no provider calls."""

import csv
from pathlib import Path
import tempfile
import unittest

import leaderboard_resources as resources


class ResourceTest(unittest.TestCase):
    def receipt(self, extra_kib):
        empty = {"peak_kib": 16000, "exit": 0, "valid": True}
        wide = {**empty, "peak_kib": empty["peak_kib"] + extra_kib}
        return {"python_kib": 12000, "limit_mib": resources.LIMIT_MIB, "empty": empty, "wide": wide}

    def test_limit_applies_to_extra_peak_above_empty_sort(self):
        limit_kib = 1024 * resources.LIMIT_MIB
        for extra in (0, limit_kib, limit_kib + 1):
            with self.subTest(extra=extra):
                summary = resources.summarize(self.receipt(extra))
                self.assertEqual(summary["extra_kib"], extra)
                self.assertEqual(summary["above_budget"], extra > limit_kib)

    def test_bad_output_or_failed_controls_never_get_a_memory_verdict(self):
        for label in ("empty", "wide"):
            for key, value in (("valid", False), ("exit", 1)):
                receipt = self.receipt(42)
                receipt[label][key] = value
                summary = resources.summarize(receipt)
                self.assertIsNone(summary["above_budget"])
                self.assertIsNone(summary["extra_kib"])

    def test_wide_rows_preserve_ties_and_temporary_files_are_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / "scratch"
            scratch.mkdir()
            resources._write_input(root, 8)
            with (root / "input.csv").open(newline="") as stream:
                header, *rows = csv.reader(stream)
            ordered = sorted(rows, key=lambda row: row[0])

            def save(output):
                with (root / "output.csv").open("w", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(header)
                    writer.writerows(output)

            save(ordered)
            self.assertTrue(resources._valid_output(root, 8))
            save([ordered[1], ordered[0], *ordered[2:]])
            self.assertFalse(resources._valid_output(root, 8))
            save(ordered)
            (scratch / "unfinished").touch()
            self.assertFalse(resources._valid_output(root, 8))


if __name__ == "__main__":
    unittest.main()
