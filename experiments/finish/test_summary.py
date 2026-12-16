"""Offline checks for paired outcomes, usage gaps and timing calculations."""
import copy
from pathlib import Path
import unittest

from experiments.finish.summarize import ARMS, read, summarize


def example():
    data = [dict(kind="setup", rounds=2, delay_ms=20000, model="fixed", backend="stub")]
    for index in range(2):
        for position, arm in enumerate(ARMS if not index else ARMS[::-1]):
            poll = arm == "poll"
            count = 5 if poll else 1
            calls = [dict(ok=True, input_tokens=10, output_tokens=2, total_tokens=12,
                          cached_tokens=4) for _ in range(count + 3)]
            data.append(dict(index=index, position=position, arm=arm, status="done", by="agent",
                             attempts=1, edit_count=1, dimensions=[1008, 672],
                             tools=["normalize", "edit"] + ["finish"] * count,
                             elapsed_ms=130 + index * 10, visible_ms=120 + index * 10,
                             sandbox_ms=20 if poll else 10, image_ms=90, agent_ms=110,
                             wait_ms=0 if poll else 80, calls=calls))
    return data


class SummaryTest(unittest.TestCase):
    def test_recorded_controls(self):
        records = Path(__file__).parent / "records"
        digests = set()
        for name, pairs, delay, finishes in (("slow", 4, 38318, 5), ("fast", 2, 0, 1)):
            data = read(records / (name + ".jsonl"))
            self.assertEqual(data[0]["delay_ms"], delay)
            summary = summarize(data)
            for arm in ARMS:
                self.assertEqual(summary[arm]["clean"], pairs)
            for row in data[1:]:
                count = finishes if row["arm"] == "poll" else 1
                self.assertEqual(row["tools"], ["normalize", "edit"] + ["finish"] * count)
                self.assertEqual(len(row["calls"]), count + 3)
                self.assertEqual(row["dimensions"], [1008, 672])
                digests.add(row["rgb_sha256"])
            self.assertEqual(summary["paired"]["total_tokens"]["n"], pairs)
        self.assertEqual(len(digests), 1)

    def test_pairs_follow_round_and_not_position(self):
        result = summarize(example())
        self.assertEqual(result["poll"], dict(trials=2, goal=2, clean=2, calls=16, ok_calls=16))
        self.assertEqual(result["paired"]["finish_calls"],
                         dict(n=2, poll=5, wait=1, wait_minus_poll=-4, wait_lower=2))
        self.assertEqual(result["paired"]["visible_without_sandbox_ms"],
                         dict(n=2, poll=105, wait=115, wait_minus_poll=10, wait_lower=0))
        self.assertEqual(result["paired"]["model_calls"]["wait"], 4)
        self.assertEqual(result["paired"]["uncached_input"]["poll"], 48)

    def test_pair_difference_is_not_difference_of_medians(self):
        data = example()
        data[0]["rounds"] = 3
        for position, arm in enumerate(ARMS):
            row = copy.deepcopy(data[1 + position])
            row.update(index=2, position=position, arm=arm)
            data.append(row)
        for i, (poll, wait) in enumerate(((100, 110), (200, 1000), (300, 310))):
            for row in data[1 + 2 * i:3 + 2 * i]:
                row["elapsed_ms"] = poll if row["arm"] == "poll" else wait
        metric = summarize(data)["paired"]["elapsed_ms"]
        self.assertEqual(metric["wait_minus_poll"], 10)
        self.assertEqual(metric["wait"] - metric["poll"], 110)

    def test_recovered_failure_excludes_the_entire_pair(self):
        data = example()
        data[1]["calls"].append({"ok": False})
        result = summarize(data)
        self.assertEqual(result["poll"]["goal"], 2)
        self.assertEqual(result["poll"]["clean"], 1)
        self.assertTrue(all(value["n"] == 1 for value in result["paired"].values()))

    def test_application_completion_and_fast_failures_do_not_improve_latency(self):
        for changes in (dict(by="application"), dict(status="failed", dimensions=None, elapsed_ms=1),
                        dict(error="transport failure"), dict(edit_count=2)):
            data = example()
            data[1].update(changes)
            self.assertEqual(summarize(data)["paired"]["elapsed_ms"]["poll"], 140)

    def test_missing_usage_is_excluded_per_metric(self):
        data = example()
        for row in data[1:]:
            row["calls"][0]["total_tokens"] = None
        report = summarize(data)["paired"]
        self.assertNotIn("total_tokens", report)
        self.assertEqual(report["input_tokens"]["n"], 2)
        for row in data[1:]:
            del row["calls"][0]["cached_tokens"]
        report = summarize(data)["paired"]
        self.assertNotIn("cached_tokens", report)
        self.assertNotIn("uncached_input", report)

    def test_partial_usage_retains_complete_pairs(self):
        data = example()
        del data[2]["calls"][0]["input_tokens"]
        self.assertEqual(summarize(data)["paired"]["input_tokens"]["n"], 1)
        self.assertEqual(summarize(data)["paired"]["model_calls"]["n"], 2)

    def test_no_clean_pairs_produces_no_comparison(self):
        data = example()
        for row in data[1:]:
            row.update(status="failed", dimensions=None, calls=[], elapsed_ms=None)
        self.assertEqual(summarize(data)["paired"], {})

    def test_bad_order_usage_and_timing_are_rejected(self):
        changes = (lambda d: d.pop(), lambda d: d.append(d[1]),
                   lambda d: d[1].update(position=1), lambda d: d[0].update(rounds=True),
                   lambda d: d[1].update(visible_ms=5), lambda d: d[1].update(image_ms=float("nan")),
                   lambda d: d[1]["calls"][0].update(total_tokens=1),
                   lambda d: d[1]["calls"][0].update(cached_tokens=11),
                   lambda d: d[1]["calls"][0].update(ok=1),
                   lambda d: d[1].update(tools=["edit", "normalize", "finish"]))
        for change in changes:
            with self.subTest(change=change):
                data = example()
                change(data)
                with self.assertRaises(ValueError):
                    summarize(data)


if __name__ == "__main__":
    unittest.main()
