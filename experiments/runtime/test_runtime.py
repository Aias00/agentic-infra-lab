"""Offline regression checks for the four runtime measurements."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.runtime import paired, probe, summarize

RECORDS = Path(__file__).with_name("records")


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.rows = summarize.read(RECORDS / "kind.jsonl")
        self.idle = summarize.read(RECORDS / "idle.jsonl")

    def test_recorded_medians(self):
        summarize.validate(self.rows)
        for manager, first_delta, file_ratio in (("open", 23.870, 2.87), ("k8s", 5.465, 2.45)):
            with self.subTest(manager=manager):
                a, b = (summarize.cell(self.rows, self.idle, manager, r) for r in summarize.RUNTIMES)
                self.assertAlmostEqual(b["first_ms"] - a["first_ms"], first_delta, places=3)
                self.assertAlmostEqual(b["small_files_ms"] / a["small_files_ms"], file_ratio, places=2)

    def test_reported_runtime_costs(self):
        for manager, command_ms, idle_mib in (("open", 5.4, 18), ("k8s", 3.8, 17)):
            with self.subTest(manager=manager):
                a, b = (summarize.cell(self.rows, self.idle, manager, r) for r in summarize.RUNTIMES)
                self.assertAlmostEqual(b["exec_ms"] - a["exec_ms"], command_ms, places=1)
                self.assertAlmostEqual(b["idle_mib"] - a["idle_mib"], idle_mib, places=0)
                self.assertLess(abs(b["hash_ms"] / a["hash_ms"] - 1), 0.02)
                self.assertLess(b["pair_ms"], a["pair_ms"])

    def test_combined_kind_run(self):
        root = RECORDS / "kind-20261224"
        rows, idle = summarize.read(root / "kind.jsonl"), summarize.read(root / "idle.jsonl")
        smoke = summarize.read(root / "smoke.jsonl")
        summarize.validate(rows)
        self.assertCountEqual([(r["manager"], r["runtime"]) for r in smoke],
                              [(m, r) for m in summarize.MANAGERS for r in summarize.RUNTIMES])
        self.assertEqual(len({r["image"] for r in rows + smoke}), 1)
        self.assertEqual(sum(r["retries"] for r in rows), 0)
        self.assertEqual({r["sha256"] for r in rows if "sha256" in r},
                         {r["sha256"] for r in self.rows if "sha256" in r})
        for manager, ratio, cold_p in (("open", 1.68, 0.1152), ("k8s", 1.48, 0.6406)):
            self.assertEqual(sum(r["manager"] == manager for r in idle), 6)
            a, b = (summarize.cell(rows, idle, manager, r) for r in summarize.RUNTIMES)
            self.assertAlmostEqual(b["small_files_ms"] / a["small_files_ms"], ratio, places=2)
            self.assertAlmostEqual(b["idle_mib"] - a["idle_mib"], 18, places=0)
            self.assertAlmostEqual(paired.paired_check(rows, manager, "first_ms")[1], cold_p, places=4)

    def test_rejects_mismatched_runs(self):
        with self.assertRaises(ValueError):
            summarize.validate(self.rows[:-1])
        for key, value in (("kernel_uid", "wrong 0"), ("image", "other"), ("sha256", "0" * 64),
                           ("network", [200, 200, 200]), ("recovered", False), ("pool_hit", False),
                           ("elapsed_ms", 3000), ("exec_ms", []), ("hash_ms", float("nan"))):
            with self.subTest(key=key), self.assertRaises(ValueError):
                rows = [dict(row) for row in self.rows]
                next(row for row in rows if key in row)[key] = value
                summarize.validate(rows)

    def test_rejects_reused_pods_and_unpaired_rounds(self):
        self.rows[1]["pod"] = self.rows[0]["pod"]
        with self.assertRaisesRegex(ValueError, "reused Pods"):
            summarize.validate(self.rows)
        next(row for row in self.rows if row["mode"] == "pair"
             and row["manager"] == "k8s" and row["runtime"] == "runc")["index"] = 99
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            summarize.cell(self.rows, self.idle, "k8s", "runc")

    def test_paired_check_rejects_invalid_cold_rounds(self):
        for bad_index in (12, 1, None, False):
            with self.subTest(index=bad_index):
                rows = [dict(row) for row in self.rows]
                next(row for row in rows if row["manager"] == "open"
                     and row["runtime"] == "runc" and row["mode"] == "cold"
                     and row["index"] == 0)["index"] = bad_index
                with self.assertRaisesRegex(ValueError, "Unpaired round indexes"):
                    summarize.validate(rows)
                with self.assertRaisesRegex(ValueError, "Unpaired round indexes"):
                    paired.paired_check(rows, "open", "first_ms")

    def test_idle_counters_ignore_repeated_timestamps(self):
        stats = summarize.idle_cost(self.idle, "open", "runc")
        self.assertEqual(stats["unique_readings"], 4)
        self.assertEqual(stats["seconds"], 38)
        self.assertAlmostEqual(stats["idle_mcpu"], 0.089, places=3)
        with self.assertRaises(ValueError):
            summarize.idle_cost(self.idle[:1], "k8s", "gvisor")

    def test_probe_checks_payload_and_cleans_up(self):
        with TemporaryDirectory() as tmp:
            result = probe.measure(tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(result["digest"], "7d212b9c884f5c77896de960ae17cc341cda43b14d6a971f34ca29ebd4badf7f")
        self.assertGreater(result["hash_ms"], 0)
        self.assertGreater(result["small_files_ms"], 0)


if __name__ == "__main__":
    unittest.main()
