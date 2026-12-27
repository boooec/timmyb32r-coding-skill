"""Fast checks of the public leaderboard bank without Docker or model calls."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import leaderboard_checks as checks
import public_witness_driver
import strict_run


class LeaderboardChecksTest(unittest.TestCase):
    def setUp(self):
        self.task = {"name": "l2m", "id": "scb-l2m", "stages": 1}
        self.requirement = "For a document, keep only text between the markers."
        self.enterContext(patch.object(checks.slop, "stage", return_value={"requirement": self.requirement}))
        self.enterContext(patch.object(checks.slop, "_assets", return_value=[]))
        self.inputs = checks.inputs([self.task])

    def bank(self):
        return strict_run.register_bank(self.inputs, [self.task], improved=False)

    def test_amendment_preserves_original_hash_and_reaches_every_author(self):
        original = deepcopy(self.inputs)
        bank = checks.clarify(self.bank())
        stage = bank["scb-l2m"]["1"]
        self.assertEqual(self.inputs, original)
        self.assertIn("newline immediately following", stage["contract"]["requirements"][0])
        for arm in ("timmy", "vanilla", "ecc"):
            pair = strict_run.public_pair(self.task, stage, arm, {}, {"files": {}, "invalid": None})
            self.assertEqual(pair["input"]["requirements"], stage["contract"]["requirements"])

    def test_incompatible_source_stops_before_author_calls(self):
        with patch.object(checks.slop, "stage", return_value={"requirement": "Different source"}):
            with self.assertRaisesRegex(ValueError, "public input mismatch"):
                self.bank()

    def test_preexisting_scenario_survives_without_mutating_the_bank(self):
        original = deepcopy(self.inputs)
        prior = checks.scenario("prior", "markers", "Prior contract",
                                'run_cli("input"); check(True, True, True, label="result")')
        original["scb-l2m"]["1"]["witnesses"] = [prior]
        merged = checks.inputs([self.task], original)
        self.assertEqual(merged["scb-l2m"]["1"]["witnesses"], [prior, *checks.CHECKS["l2m"]])
        self.assertEqual(original["scb-l2m"]["1"]["witnesses"], [prior])

    def test_body_boundary_observes_missing_newline_at_public_entry(self):
        witness = self.inputs["scb-l2m"]["1"]["witnesses"][0]["witness"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "main.py"
            for operation, status in (("", "ok"), (".lstrip()", "caught")):
                path.write_text(
                    "from pathlib import Path\n"
                    "source = Path('note.tex').read_text()\n"
                    "text = source.partition(r'\\begin{document}')[2].partition(r'\\end{document}')[0]\n"
                    "body = '\\n'.join(line.strip() for line in text.split('\\n'))\n"
                    f"Path('note.md').write_text(body{operation})\n"
                )
                verdict = public_witness_driver.run_witness(Path(folder), witness["code"],
                                                            required_labels=["result"])
                self.assertEqual(verdict["status"], status, verdict)

    def test_calibration_rejects_missed_or_unstable_mutations(self):
        bank = self.bank()
        self.enterContext(patch.object(checks.public_witness_bank, "reference_context", return_value={}))
        self.enterContext(patch.object(checks.public_witness_bank, "reference_files",
                                       return_value={"l2m.py": "return body"}))
        compare = self.enterContext(patch.object(checks.gate_calibration, "compare_mutation"))
        for status in ("ok", "unstable"):
            compare.return_value = {"clean": {"status": "ok"}, "mutation": {"status": status}}
            with self.assertRaisesRegex(ValueError, "stable semantic difference"):
                checks.calibrate([self.task], bank)
        self.assertEqual(compare.call_args.args[1], {"l2m.py": "return body.lstrip()"})

    def test_all_new_scenarios_have_a_distinct_mutation(self):
        ids = [row["witness"]["id"] for entries in checks.CHECKS.values() for row in entries]
        self.assertCountEqual(ids, checks.MUTATIONS.keys())
        self.assertTrue(all(before != after for _, before, after in checks.MUTATIONS.values()))


if __name__ == "__main__":
    unittest.main()
