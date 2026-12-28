"""Check repeatability invariants and report medians and ranges from JSON Lines."""
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median
import sys


def load(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def describe(values):
    return f"{median(values):.2f} [{min(values):.2f}, {max(values):.2f}]"


def report(root):
    if not __debug__:
        raise SystemExit("Run without -O so the validation checks are enabled")
    data = load(root / "samples.jsonl")
    assert len(data) == len({s["pod"] for s in data}) == 60, "Expected 60 distinct Pods"
    assert data[0]["image"] and len({s["image"] for s in data}) == 1
    digests = [s.get("sha256") for s in data if s["mode"] == "cold"]
    assert digests and all(isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value)
                           for value in digests), "Expected a 64-digit SHA-256 for each cold sample"
    assert len(set(digests)) == 1, "Cold sample SHA-256 values differ"
    assert all(s["kernel_uid"].endswith("gvisor 10001") for s in data)
    for manager in ("open", "k8s"):
        print(manager)
        for mode, expected in (("cold", 12), ("warm", 8), ("pair", 8), ("checks", 1), ("ttl", 1)):
            group = [s for s in data if s["manager"] == manager and s["mode"] == mode]
            assert len(group) == expected, (manager, mode, len(group))
            if mode in ("cold", "warm", "pair"):
                width = 2 if mode == "pair" else 1
                assert sorted(r["order"] for r in group) == [i // width for i in range(expected)]
            print(" ", mode, "n", len(group), "first ms", describe([r["first_ms"] for r in group]),
                  "exec retries", sum(r["retries"] for r in group))
            if mode == "cold":
                for key in ("manager_ready_ms", "put1_ms", "get1_ms", "put8_ms", "get8_ms",
                            "normalize_ms", "delete_ack_ms", "pod_gone_ms"):
                    print("   ", key, describe([r[key] for r in group]))
                times = [t for row in group for t in row["exec_ms"]]
                assert all(len(row["exec_ms"]) == 5 for row in group)
                print("    exec_ms", describe(times))
            if mode == "warm" and manager == "k8s":
                assert all(s["pool_hit"] for s in group)
            if mode == "checks":
                assert group[0]["network"] == [200, 403, "TimeoutError"]
                assert group[0]["failed_command_code"] == 17 and group[0]["usable_after_failure"]
            if mode == "ttl":
                assert group[0]["ttl_s"] == 60
                elapsed = group[0].get("elapsed_ms")
                # The Claim deadline is rounded to a second. first() has an 85 s
                # timeout followed by expiry's 110 s wait for Pod disappearance.
                assert (isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool)
                        and isfinite(elapsed) and 59000 <= elapsed < 195000), "Invalid expiry elapsed_ms"
                print("    request to Pod disappearance ms", elapsed)
    samples = load(root / "idle.jsonl")
    assert len(samples) == 6
    for label in ("open", "k8s", "open_controller", "open_server", "k8s_controller"):
        distinct = {s[label]["time"]: s[label] for s in samples if label in s and s[label]["memory_bytes"]}
        assert len(distinct) >= 2, label
        times = sorted(distinct, key=datetime.fromisoformat)
        first, last = times[0], times[-1]
        seconds = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds()
        assert seconds > 0
        cores = (distinct[last]["cpu_ns"] - distinct[first]["cpu_ns"]) / 1e6 / seconds
        print(label, "samples", len(times), "working set MiB",
              describe([v["memory_bytes"] / 2**20 for v in distinct.values()]),
              f"CPU {cores:.3f}m over {seconds:.1f}s")


if __name__ == "__main__":
    report(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("records"))
