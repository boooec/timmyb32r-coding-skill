import unittest
from unittest.mock import patch

import leaderboard


class LeaderboardTests(unittest.TestCase):
    def test_strict_mode_checked_before_receipts(self):
        with patch.object(leaderboard.d, "private_output") as output:
            with self.assertRaises(SystemExit):
                leaderboard.main(["--quality-gate", "off", "--pilot", "--output", "unused"])
            output.assert_not_called()

    def test_denominator_keeps_blocked_attempts_and_counts_cost(self):
        accepted = dict.fromkeys(leaderboard.AXES, 100)
        accepted.update(arm="a", admitted=True, first=1, passed=2, cases=2, gained=1, lost=0,
                        own=True, input_tokens=300, output_tokens=100)
        blocked = dict(arm="a", admitted=False, input_tokens=200, output_tokens=100)
        summary = leaderboard.summarize([accepted, blocked])["a"]
        self.assertEqual(summary["total"], 50)
        self.assertEqual(summary["attempts"], 2)
        self.assertEqual(summary["both"], 1)
        self.assertEqual(summary["first_green"], 0)
        self.assertEqual(summary["green_per_million"], 5000)

    def test_case_identity_cannot_change(self):
        with self.assertRaises(ValueError):
            leaderboard.compared_cases({"cases": {"other": "pass"}}, {"first": "pass"})

    def test_compact_profile_keeps_both_indexes(self):
        text = leaderboard.compact_profile()
        self.assertIn("D51", text)
        self.assertIn("OUSTERHOUT07", text)
        self.assertIn("ownership", text)
        self.assertIn("round trip", text)
        self.assertLess(len(text), len(leaderboard.profiles(True, None)["current"]))
