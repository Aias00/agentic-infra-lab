"""Offline checks for interpretation of streamed output evidence."""
import unittest
from experiments.agent_sandbox.stream import assess


class StreamEvidenceTests(unittest.TestCase):
    def test_success_with_short_output_is_silent_truncation(self):
        result = assess(2097152, 2052096, "a", "b", 0, True)
        self.assertEqual(result, {"complete": False, "silent_truncation": True,
                                  "missing_bytes": 45056})

    def test_equal_length_requires_matching_digest(self):
        self.assertFalse(assess(4, 4, "a", "b", 0, True)["complete"])
        self.assertTrue(assess(4, 4, "a", "a", 0, True)["complete"])

    def test_failure_or_unobserved_pause_cannot_prove_silent_truncation(self):
        for code, paused in [(1, True), (None, True), (0, False)]:
            self.assertFalse(assess(4, 2, "a", "b", code, paused)["silent_truncation"])


if __name__ == "__main__":
    unittest.main()
