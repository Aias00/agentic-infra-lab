"""Offline verification of the ARM64 lab measurements."""
import hashlib
import json
import unittest

from experiments.substrate.summarize import ROOT, block, idle, read, report


class ComparisonTest(unittest.TestCase):
    def test_evidence(self):
        setup = json.loads((ROOT / "setup.json").read_text())
        for name in ("client", "workload"):
            self.assertEqual(hashlib.sha256((ROOT.parent / (name + ".py")).read_bytes()).hexdigest(),
                             setup[name + "_sha256"])
        result = report(ROOT)
        for mode in ("golden", "cold"):
            self.assertEqual(result[mode]["substrate_lower_out_of_12"], {"first_ms": 12, "normalize_ms": 0})
        self.assertEqual(result["idle_mib"]["open"], 187.57)
        self.assertEqual(result["idle_mib"]["substrate"], 853.2)

    def test_reject_partial_or_reordered_pairs(self):
        rows = read(ROOT / "golden.jsonl")
        with self.assertRaises(ValueError):
            block(rows[:-1])
        with self.assertRaises(ValueError):
            block(rows[::-1])

    def test_reject_incorrect_state_and_measurements(self):
        for key, bad in (("restored_counter", 1), ("restored_file", "missing"), ("pause_status", 200),
                         ("uid", 0), ("exec_ms", []), ("bytes_verified", 0), ("first_ms", float("nan"))):
            rows = read(ROOT / "cold.jsonl")
            next(row for row in rows if key in row)[key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                block(rows)

    def test_reject_missing_idle_worker(self):
        rows = read(ROOT / "idle.jsonl")
        rows[0].pop("worker")
        with self.assertRaises(ValueError):
            idle(rows)


if __name__ == "__main__":
    unittest.main()
