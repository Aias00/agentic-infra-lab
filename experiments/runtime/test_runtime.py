"""Offline checks for the runtime comparisons."""
import json
from pathlib import Path
from statistics import median
import unittest

from experiments.runtime import fixture, open_fixture, summarize, summarize_files


class RuntimeTest(unittest.TestCase):
    def test_unlink_pairs(self):
        record = Path(__file__).with_name("unlink") / "results.json"
        data = json.loads(record.read_text())
        for name, group in data["comparisons"].items():
            for key, metric in group["metrics"].items():
                with self.subTest(group=name, metric=key):
                    pairs = metric["paired_batch_medians_ns"]
                    self.assertEqual(len(pairs), group["rounds"])
                    self.assertTrue(all(a > 0 and b > 0 for a, b in pairs))
                    self.assertEqual(sum(b < a for a, b in pairs), metric["faster"])
                    change = median((b / a - 1) * 100 for a, b in pairs)
                    self.assertAlmostEqual(change, metric["paired_change_pct"], places=3)
        for directory in ("b", "l"):
            before = data["counts"][f"orig-{directory}"]
            after = data["counts"][f"trial-{directory}"]
            self.assertEqual(before.pop("sample-layer true"), before["sample-unlink"])
            self.assertEqual(before, after)

    def test_file_measurements(self):
        for mode in summarize_files.MODES:
            rows = summarize_files.load(mode)
            for change in ({"cpu_max": "max 100000"}, {"mounts": {}}):
                with self.subTest(mode=mode, change=change), self.assertRaises(ValueError):
                    summarize_files.validate([dict(rows[0], **change), *rows[1:]], mode)
            with self.assertRaises(ValueError):
                summarize_files.validate(rows[:-1] + [rows[0]], mode)
            path = summarize_files.MODES[mode][2][0]
            with self.assertRaises(ValueError):
                summarize_files.validate([dict(rows[0], **{path: []}), *rows[1:]], mode)

    def test_templates_share_the_same_guardrails_and_placement(self):
        docs = list(fixture.render("10.96.0.1"))
        pods = {d["metadata"]["name"]: d["spec"]["podTemplate"]["spec"]
                for d in docs if d["kind"] == "SandboxTemplate"}
        self.assertEqual(pods["ail-gvisor"].pop("runtimeClassName"), "gvisor")
        self.assertEqual(pods["ail-runc"], pods["ail-gvisor"])
        self.assertFalse(pods["ail-runc"]["automountServiceAccountToken"])
        self.assertEqual(pods["ail-runc"]["nodeSelector"]["kubernetes.io/hostname"], fixture.WORKER)
        self.assertTrue(all(d["spec"]["replicas"] == 0 for d in docs if d["kind"] == "SandboxWarmPool"))

    def test_temporary_servers_do_not_select_the_live_app(self):
        for runtime in summarize.RUNTIMES:
            docs = {d["kind"]: d for d in open_fixture.resources(runtime, "test")}
            name = "ail-runtime-" + runtime
            self.assertTrue(all(d["metadata"]["name"] == name for d in docs.values()))
            self.assertEqual(docs["Service"]["spec"]["selector"], {"app": name})
            self.assertEqual(docs["NetworkPolicy"]["spec"]["ingress"][0]["from"],
                             [{"podSelector": {"matchLabels": {"app": "ail-compare"}}}])
            config = docs["ConfigMap"]["data"]
            self.assertEqual("[secure_runtime]" in config["config.toml"], runtime == "gvisor")
            self.assertIn("automountServiceAccountToken: false", config["runtime-template.yaml"])

    def test_measured_samples(self):
        folder = Path(__file__).with_name("records")
        rows = summarize.read(folder / "kind.jsonl")
        idle = summarize.read(folder / "idle.jsonl")
        summarize.validate(rows)
        for m in summarize.MANAGERS:
            for r in summarize.RUNTIMES:
                stats = summarize.cell(rows, idle, m, r)
                self.assertGreater(stats["idle_mib"], 0)
                self.assertGreater(stats["seconds"], 0)
        for field, bad in [("runtime", "other"), ("kernel_uid", "wrong"), ("image", "other"),
                           ("network", [200, 200, 200])]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                copy = [dict(row) for row in rows]
                next(row for row in copy if row["mode"] == "checks")[field] = bad
                summarize.validate(copy)
        with self.assertRaises(ValueError):
            summarize.validate(rows[:-1])


if __name__ == "__main__":
    unittest.main()
