"""Reject malformed measurements in both recorded manager comparisons."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.sandbox import summarize

RECORDS = Path(__file__).with_name("records")
DATASETS = (RECORDS, RECORDS / "amd64-20261224")


class SummaryTest(unittest.TestCase):
    def report(self, root, rows):
        with TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / "samples.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
            (output / "idle.jsonl").write_bytes((root / "idle.jsonl").read_bytes())
            with redirect_stdout(io.StringIO()):
                summarize.report(output)

    def test_recorded_datasets(self):
        for root in DATASETS:
            with self.subTest(dataset=root.name):
                self.report(root, summarize.load(root / "samples.jsonl"))

    def test_rejects_uniform_malformed_digests(self):
        for root in DATASETS:
            for digest in ("", "0" * 63, "g" * 64, None, 123):
                with self.subTest(dataset=root.name, digest=digest):
                    rows = summarize.load(root / "samples.jsonl")
                    for row in rows:
                        if row["mode"] == "cold":
                            row["sha256"] = digest
                    with self.assertRaisesRegex(AssertionError, "SHA-256"):
                        self.report(root, rows)

    def test_rejects_expiry_outside_the_runner_window(self):
        for root in DATASETS:
            for elapsed in (-1, 0, 58999, 195000, float("nan"), float("inf"), None):
                with self.subTest(dataset=root.name, elapsed_ms=elapsed):
                    rows = summarize.load(root / "samples.jsonl")
                    for row in rows:
                        if row["mode"] == "ttl":
                            row["elapsed_ms"] = elapsed
                    with self.assertRaisesRegex(AssertionError, "expiry"):
                        self.report(root, rows)
