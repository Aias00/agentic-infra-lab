"""Offline paired summary. Times are measured on the same client after POST."""
import json
from pathlib import Path
from statistics import median

from .claim_wait import METHODS

RECORDS = Path(__file__).with_name("records")


def summarize(rows):
    by_method = {m: [] for m in METHODS}
    for row in rows:
        if sorted(r["method"] for r in row["waits"]) != sorted(METHODS):
            raise ValueError("expected exactly one observation per method")
        fastest = min(r["wait_ms"] for r in row["waits"])
        for r in row["waits"]:
            if round(r["wait_ms"] - fastest, 2) != r["behind_first_ms"]:
                raise ValueError("inconsistent paired lag")
            by_method[r["method"]].append(r)
    if not rows:
        raise ValueError("empty comparison")
    result = {}
    for method, samples in by_method.items():
        result[method] = {
            "n": len(samples),
            "requests": sum(r["gets"] + r["watches"] for r in samples),
            "stream_events": sum(r["events"] for r in samples),
            "transport_errors": sum(r["errors"] for r in samples),
            "body_bytes": sum(r["body_bytes"] for r in samples),
            "median_wait_ms": median(r["wait_ms"] for r in samples),
            "median_behind_first_ms": median(r["behind_first_ms"] for r in samples),
            "first": sum(r["behind_first_ms"] == 0 for r in samples),
        }
    return result


def main():
    primary = [json.loads(line) for line in (RECORDS / "claim-wait.jsonl").read_text().splitlines()]
    confirm = [json.loads(line) for line in (RECORDS / "claim-confirm.jsonl").read_text().splitlines()]
    groups = {
        "first": primary[:1],
        "later_singles": [r for r in primary[1:] if r["width"] == 1],
        "triples": [r for r in primary if r["width"] == 3],
        "primary": primary,
        "confirmation": confirm,
    }
    for name, group in groups.items():
        print(name, json.dumps(summarize(group)))
    print("Matching observations in confirmation:", {
        key: sum(row[key] for row in confirm)
        for key in ("same_version", "same_ready_time", "same_ips", "same_binding", "same_status")
    })


if __name__ == "__main__":
    main()
