"""Summarize paired rollout timings, preserving the within-pair differences."""
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys


def summarize(rows):
    if not rows or len(rows) % 2:
        raise ValueError("Incomplete pairs")
    arms = ("native", "managed")
    if Counter((r["round"], r["arm"]) for r in rows) != Counter(
            (i, arm) for i in range(len(rows) // 2) for arm in arms):
        raise ValueError("Missing or duplicate arm")
    pairs = [{} for _ in range(len(rows) // 2)]
    for r in rows:
        if r["position"] != (r["round"] + arms.index(r["arm"])) % 2:
            raise ValueError("Wrong order")
        pairs[r["round"]][r["arm"]] = r
    matched = [p for p in pairs if all(r["verified"] for r in p.values())]
    metrics = {}
    for field in ("elapsed_ms", "diagnosis_ms", "snapshot_ms", "sandbox_ms", "tokens"):
        complete = [p for p in matched if all(r[field] is not None for r in p.values())]
        if complete:
            metrics[field] = {
                "n": len(complete),
                **{arm: median(p[arm][field] for p in complete) for arm in arms},
                "paired_delta": median(p["managed"][field] - p["native"][field] for p in complete),
            }
    return {"pairs": len(pairs), "both_verified": len(matched), "medians": metrics}


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "records/diagnosis.jsonl"
    print(json.dumps(summarize([json.loads(s) for s in path.read_text().splitlines()]), indent=2))
