"""Validate and summarize the small-file OCI records without a cluster."""
from collections import Counter
import json
from pathlib import Path
from statistics import mean, median

RECORDS = Path(__file__).with_name("records") / "small-files"
RUNTIMES = {"runc": "runc 1.2.9", "current": "runsc 20261123.1", "latest": "runsc 20261207.4"}
PHASES = ("create", "write", "close_w", "stat", "open", "read", "close_r", "unlink")
WORKLOADS = ("pathlib", "raw", "chunks", "bulk")
# Mode -> CPU quotas, rounds, paths and measured iterations per path.
MODES = {
    "full": ((1, 3), 12, ("work", "ram"), 3),
    "sustained": ((1, 2), 6, ("batches",), 20),
    "parents": ((3,), 12, ("base", "live"), 4),
}


def validate(rows, mode):
    cpus, rounds, paths, count = MODES[mode]
    expected = Counter((cpu, rt, i) for cpu in cpus for rt in RUNTIMES for i in range(rounds))
    if Counter((r["cpu"], r["runtime"], r["round"]) for r in rows) != expected:
        raise ValueError("Missing or duplicate runtime sample")
    for r in rows:
        native = r["runtime"] == "runc"
        if (r["cpu_max"] != f'{r["cpu"] * 100000} 100000' or r["python"] != "3.12.16"
                or r["mounts"] != {"/": "ext4" if native else "overlay", "/ram": "tmpfs"}
                or ("gvisor" in r["kernel"]) == native or r["nr_throttled"] < 0):
            raise ValueError("Unexpected runtime, CPU quota, Python version or filesystem")
        for path in paths:
            if len(r[path]) != count:
                raise ValueError("Unexpected iteration count")
            for sample in r[path]:
                if mode == "sustained":
                    values = [sample]
                else:
                    keys = WORKLOADS if mode == "full" else ("pathlib",)
                    values = [sample[k] for k in keys + PHASES]
                if not all(isinstance(v, int) and v > 0 for v in values):
                    raise ValueError("Expected positive nanoseconds")


def load(mode):
    rows = [json.loads(line) for line in (RECORDS / f"{mode}.jsonl").read_text().splitlines()]
    validate(rows, mode)
    return rows


def summarize(rows, mode):
    cpus, _, paths, _ = MODES[mode]
    for cpu in cpus:
        for runtime, version in RUNTIMES.items():
            group = [r for r in rows if r["runtime"] == runtime and r["cpu"] == cpu]
            throttled = sum(r["nr_throttled"] > 0 for r in group)
            print(f"{version} {cpu} CPU, throttled runs {throttled}/{len(group)}")
            if mode == "sustained":
                ms = median(mean(r["batches"]) for r in group) / 1e6
                print(f"  mean batch {ms:.3f} ms")
                continue
            for path in paths:
                for key in group[0][path][0]:
                    ms = median(median(t[key] for t in r[path]) for r in group) / 1e6
                    print(f"  {path:5} {key:8} {ms:.3f} ms")


if __name__ == "__main__":
    for mode in MODES:
        print(mode)
        summarize(load(mode), mode)
