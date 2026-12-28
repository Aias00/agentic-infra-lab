"""Validate the recorded runc and gVisor runs and print per-manager medians."""
from collections import Counter
from datetime import datetime
import json
from math import isfinite
from pathlib import Path
from statistics import median
import sys

MANAGERS = ("open", "k8s")
RUNTIMES = ("runc", "gvisor")
COUNTS = {"cold": 12, "warm": 6, "pair": 6, "checks": 1, "ttl": 1}
METRICS = ("manager_ready_ms", "first_ms", "hash_ms", "small_files_ms", "normalize_ms",
           "put1_ms", "get1_ms", "put8_ms", "get8_ms", "delete_ack_ms", "pod_gone_ms")


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def grouped_rounds(rows, manager, runtime):
    groups = {mode: [r for r in rows if (r["manager"], r["runtime"], r["mode"]) == (manager, runtime, mode)]
              for mode in COUNTS}
    for mode, runs in groups.items():
        want = 2 if mode == "pair" else 1
        if (any(type(r.get("index")) is not int for r in runs)
                or Counter(r["index"] for r in runs) != {i: want for i in range(COUNTS[mode] // want)}):
            raise ValueError("Unpaired round indexes")
    return groups


def validate(rows):
    expected = {(m, r, phase): n for m in MANAGERS for r in RUNTIMES for phase, n in COUNTS.items()}
    if Counter((r["manager"], r["runtime"], r["mode"]) for r in rows) != expected:
        raise ValueError("Incomplete runtime matrix")
    for manager in MANAGERS:
        for runtime in RUNTIMES:
            grouped_rounds(rows, manager, runtime)
    if not rows[0]["image"] or len({r["image"] for r in rows}) != 1 or len({r["pod"] for r in rows}) != len(rows):
        raise ValueError("Different images or reused Pods")
    hashes = {r["sha256"] for r in rows if r["mode"] == "cold"}
    if len(hashes) != 1 or len(next(iter(hashes))) != 64:
        raise ValueError("Photo results differ")
    for row in rows:
        kernel, uid = row["kernel_uid"].split()
        if uid != "10001" or ("gvisor" in kernel) != (row["runtime"] == "gvisor"):
            raise ValueError("Runtime or UID mismatch")
        if row["mode"] == "cold":
            if len(row["exec_ms"]) != 5:
                raise ValueError("Missing command executions")
            timings = [row[key] for key in METRICS] + row["exec_ms"]
            if not all(isfinite(t) and t >= 0 for t in timings):
                raise ValueError("Invalid timing")
        if row["manager"] == "k8s" and row["mode"] == "warm" and not row["pool_hit"]:
            raise ValueError("Warm pool miss")
        if row["mode"] == "checks" and (row["network"] != [200, 403, "TimeoutError"]
                                        or row["exit_code"] != 17 or not row["recovered"]):
            raise ValueError("Network or recovery mismatch")
        if row["mode"] == "ttl" and (row["ttl_s"] != 60 or not 59000 <= row["elapsed_ms"] < 130000):
            raise ValueError("Unexpected expiry")


def idle_cost(rows, manager, runtime):
    unique = {}
    for row in rows:
        if row["manager"] == manager and runtime in row["stats"]:
            sample = row["stats"][runtime]
            if sample["memory_bytes"]:
                unique[sample["time"]] = sample
    times = sorted(unique, key=datetime.fromisoformat)
    if len(times) < 2:
        raise ValueError("Insufficient kubelet samples")
    delta = (datetime.fromisoformat(times[-1]) - datetime.fromisoformat(times[0])).total_seconds()
    elapsed_cpu = unique[times[-1]]["cpu_ns"] - unique[times[0]]["cpu_ns"]
    if delta <= 0 or elapsed_cpu < 0:
        raise ValueError("Invalid CPU counter interval")
    cpu = elapsed_cpu / 1e6 / delta
    return {"idle_mib": median(s["memory_bytes"] for s in unique.values()) / 2**20,
            "idle_mcpu": cpu, "seconds": delta, "unique_readings": len(times)}


def cell(rows, idle, manager, runtime):
    groups = grouped_rounds(rows, manager, runtime)
    cold = groups["cold"]
    return {**{metric: median(r[metric] for r in cold) for metric in METRICS},
            "exec_ms": median(t for r in cold for t in r["exec_ms"]),
            "warm_ms": median(r["first_ms"] for r in groups["warm"]),
            "pair_ms": median(r["first_ms"] for r in groups["pair"]),
            "ttl_ms": groups["ttl"][0]["elapsed_ms"], **idle_cost(idle, manager, runtime)}


def report(root):
    rows, idle = read(root / "kind.jsonl"), read(root / "idle.jsonl")
    validate(rows)
    if Counter(r["manager"] for r in idle) != {m: 6 for m in MANAGERS}:
        raise ValueError("Expected six idle snapshots per manager")
    print(len(rows), "unique Pods,", sum(r["retries"] for r in rows), "first-command retries")
    for manager in MANAGERS:
        a, b = (cell(rows, idle, manager, runtime) for runtime in RUNTIMES)
        print(f"{manager:20} {'runc':>10} {'gVisor':>10} {'delta':>10}")
        for k in a:
            print(f"{k:20} {a[k]:10.3f} {b[k]:10.3f} {b[k] - a[k]:+10.3f}")


if __name__ == "__main__":
    report(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("records"))
