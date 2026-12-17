"""Summarize recorded SDK experiments without importing Kubernetes clients."""
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import median

RECORDS = Path(__file__).with_name("records")


def batches(rows):
    pairs = []
    result = {}
    for row in rows:
        if len(row["paired_ms"]) != row["n"] or not row["n"]:
            raise ValueError("missing wait observations")
        pairs.extend(row["paired_ms"])
    for i, arm in enumerate(("sdk", "shared")):
        metrics = [r[arm] for r in rows]
        result[arm] = dict(
            peak=max(m["peak"] for m in metrics),
            watches=sum(m["watches"] for m in metrics),
            lists=sum(m["lists"] for m in metrics),
            cuts=sum(m["cuts"] for m in metrics),
            open_after_wait=sum(m["open_after_wait"] for m in metrics),
        )
        if all(row["mode"] != "rolling" for row in rows):
            result[arm]["median_ms"] = round(median(pair[i] for pair in pairs), 2)
    result["n"] = len(pairs)
    differences = [b - a for a, b in pairs]
    absolute = sorted(abs(d) for d in differences)
    result["median_shared_minus_sdk_ms"] = round(median(differences), 2)
    result["p95_absolute_gap_ms"] = round(absolute[math.ceil(len(pairs) * 0.95) - 1], 2)
    result["max_absolute_gap_ms"] = round(absolute[-1], 2)
    return result


def main():
    groups = defaultdict(list)
    for line in (RECORDS / "sdk-watch.jsonl").read_text().splitlines():
        row = json.loads(line)
        groups[row["mode"], row["n"]].append(row)
    for key, rows in groups.items():
        print(key, batches(rows))
    probes = defaultdict(list)
    for line in (RECORDS / "sdk-pool.jsonl").read_text().splitlines():
        row = json.loads(line)
        probes[row["method"], row["n"], row["limit"]].append(row)
    for key, rows in probes.items():
        print(key, dict(median_get_ms=median(r["get_ms"] for r in rows),
                        before_release=sum(r["arrived_before_release"] for r in rows), n=len(rows)))


if __name__ == "__main__":
    main()
