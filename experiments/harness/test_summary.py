"""Offline tests for order, missing usage and failed or recovered jobs."""
import hashlib
import json
import unittest

from experiments.harness.summarize import ARMS, PHOTO, TASKS, RECORD, read, summarize


def example():
    data = [{"kind": "setup", "model": "fixed", "warm": False, "rounds": 2}]
    for i in range(2):
        for task in TASKS:
            for pos, harness in enumerate(ARMS if not i else reversed(ARMS)):
                row = dict(index=i, position=pos, harness=harness, task=task, goal=True,
                           elapsed_ms=100 + i * 10 - 20 * (harness == "pi"), runtime_ms=[2],
                           calls=[dict(ok=True, input_tokens=5, output_tokens=3, total_tokens=8)])
                if task == "photo":
                    row.update(status="done", by="agent", dimensions=[1008, 672], tools=PHOTO)
                else:
                    row.update(status="awaiting_confirmation", port=[8081, 8080], tools=["deployment", "pods", "events"])
                data.append(row)
    return data


class SummaryTest(unittest.TestCase):
    def test_first_and_second_position_are_paired_by_round(self):
        result = summarize(example())["photo"]["paired"]["elapsed_ms"]
        self.assertEqual(result, dict(n=2, deepseek=105, pi=85, pi_minus_deepseek=-20, pi_lower=2))

    def test_recovered_call_counts_as_goal_without_clean_usage(self):
        rows = example()
        rows[1]["calls"].insert(0, {"ok": False})
        result = summarize(rows)["photo"]
        self.assertEqual(result["deepseek"]["goal"], 2)
        self.assertEqual(result["deepseek"]["clean"], 1)
        self.assertEqual(result["paired"]["elapsed_ms"]["n"], 2)
        self.assertEqual(result["paired"]["total_tokens"]["n"], 1)

    def test_failed_job_cannot_look_faster(self):
        rows = example()
        rows[4].update(status="failed", goal=False, port=[None, None], elapsed_ms=1, calls=[{"ok": False}])
        result = summarize(rows)["diagnose"]
        self.assertEqual(result["pi"]["goal"], 1)
        self.assertEqual(result["paired"]["elapsed_ms"]["pi"], 90)
        self.assertEqual(result["paired"]["runtime_ms"]["n"], 2)

    def test_inconsistent_runs_rejected(self):
        for change in (lambda d: d.pop(), lambda d: d.append(d[1]),
                       lambda d: d[1].update(position=1), lambda d: d[4].update(port=[80, 80]),
                       lambda d: d[1]["calls"][0].update(total_tokens=1)):
            rows = example()
            change(rows)
            with self.assertRaises(ValueError):
                summarize(rows)

    def test_missing_tokens_are_not_zero(self):
        rows = example()
        del rows[2]["calls"][0]["total_tokens"]
        del rows[5]["calls"][0]["total_tokens"]
        self.assertNotIn("total_tokens", summarize(rows)["photo"]["paired"])

    def test_cached_input_is_part_of_input(self):
        rows = example()
        for row in rows[1:]:
            row["calls"][0]["cached_tokens"] = 3
        paired = summarize(rows)["photo"]["paired"]
        self.assertEqual(paired["uncached_input"]["pi"], 2)
        rows[1]["calls"][0]["cached_tokens"] = 6
        with self.assertRaises(ValueError):
            summarize(rows)

    def test_gateway_evidence_matches_both_recordings(self):
        evidence = json.loads(RECORD.with_name("stream-events.json").read_text())
        for label, expected in (("before", 9), ("after", 17)):
            run = evidence[label]
            path = RECORD.with_name(run["source"])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), run["sha256"])
            rows = read(path)
            self.assertEqual(rows[0], read(RECORD)[0])
            summarize(rows)
            calls = [c for r in rows[1:] for c in r["calls"]]
            self.assertEqual(len(calls), run["calls_matched"])
            self.assertEqual(sum(c["ok"] for c in calls), run["outcomes"]["accepted"])
            late = run["late_commentary"]
            self.assertEqual(len(late), expected)
            self.assertEqual(len({event["n"] for event in late}), expected)
            for event in late:
                self.assertTrue(1 <= event["n"] <= len(calls))
                self.assertEqual(calls[event["n"] - 1]["ok"], event["outcome"] == "accepted")
                self.assertEqual(event["completed"], label == "after")
                self.assertEqual(event["completed_tools_after"] > 0, label == "after")

    def test_recorded_run(self):
        result = summarize(read(RECORD))
        for task in TASKS:
            for arm in ARMS:
                self.assertEqual(result[task][arm]["trials"], 6)


if __name__ == "__main__":
    unittest.main()
