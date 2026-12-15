"""Offline checks for the paired benchmark. No cluster, SDK or model required."""
import json
from pathlib import Path
import unittest

from experiments.mcp.summarize import dist, summarize
from experiments.mcp.higress import config, resources
from experiments.mcp.run import resource


def samples():
    data = Path(__file__).parent / "records" / "kind.jsonl"
    return [json.loads(line) for line in data.read_text().splitlines()]


class SummaryTests(unittest.TestCase):
    def test_nearest_rank(self):
        self.assertEqual(dist(range(1, 31)), (15.5, 29))

    def test_recorded_outcomes_are_separate_from_model_success(self):
        report = summarize(samples())
        for mode in ("direct", "gateway"):
            self.assertEqual(report["photo"][mode]["clean_runs"], 3)
            self.assertEqual(report["release"][mode]["goal_reached"], 3)
            self.assertEqual(report["release"][mode]["clean_runs"], 1)
            self.assertIsNone(report["release"][mode]["median_tokens"])
        self.assertEqual(report["release"]["call_ms"]["n"], 30)
        self.assertEqual(report["photo"]["call_ms"]["paired_delta_p50"], .288)

    def test_higress_native_and_forwarding(self):
        for name in ("higress", "higress-pass"):
            data = Path(__file__).parent / "records" / (name + ".jsonl")
            rows = [json.loads(line) for line in data.read_text().splitlines()]
            report = summarize(rows)
            for task in ("photo", "release"):
                self.assertEqual(report[task]["call_ms"]["n"], 30)
                self.assertEqual(len(report[task]["call_ms"]["higress_p50_p95"]), 2)
                if name == "higress":
                    self.assertEqual(report[task]["higress"]["goal_reached"], 3)
                else:
                    self.assertNotIn("higress", report[task])
            if name == "higress":
                next(r for r in rows if r["kind"] == "policy" and r["mode"] == "higress")["restricted_tools"] = []
                with self.assertRaises(ValueError):
                    summarize(rows)
            else:
                with self.assertRaises(ValueError):
                    summarize(rows[:-1])

    def test_higress_isolated_and_statically_scoped(self):
        grants = {"PHOTO_AGENT": "photo-key", "PHOTO_OPERATOR": "operator-key", "READER_AGENT": "reader-key"}
        for native in (True, False):
            cfg = config("example", grants, native)
            for listener in cfg["static_resources"]["listeners"]:
                hcm = listener["filter_chains"][0]["filters"][0]["typed_config"]
                plugins = [f["typed_config"]["config"] for f in hcm["http_filters"][:-1]]
                names = [p["name"] for p in plugins]
                self.assertEqual(names, ["key-auth", "mcp-server"] if native else ["key-auth"])
                if listener["name"] == "release":
                    self.assertNotIn("operator-key", str(listener))
                if native:
                    server = json.loads(plugins[1]["configuration"]["value"])
                    self.assertEqual(server["server"]["type"], "mcp-proxy")
                    self.assertTrue(server["allowTools"])
            objects = list(resources("example", grants, resource, native))
            pod = next(r for r in objects if r["kind"] == "Pod")
            self.assertFalse(pod["spec"]["automountServiceAccountToken"])
            self.assertNotIn("ail-hiroute-direct", str(objects))
            self.assertTrue(all("photo-key" not in str(r) for r in objects if r["kind"] != "Secret"))

    def test_reject_invalid_comparisons(self):
        for edit in ("policy", "schema", "missing", "duplicate", "failed"):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                rows = samples()
                rpc = next(row for row in rows if row["kind"] == "rpc")
                if edit == "policy":
                    next(r for r in rows if r["kind"] == "policy")["ok"] = False
                elif edit == "schema":
                    rpc["schema_sha256"] = "different"
                elif edit == "missing":
                    rows.remove(rpc)
                elif edit == "duplicate":
                    rows.append(rpc)
                else:
                    rpc["ok"] = False
                summarize(rows)


if __name__ == "__main__":
    unittest.main()
