"""Check repeatability invariants and report medians and ranges from JSON Lines."""
from datetime import datetime
import json
from pathlib import Path
from statistics import median
import sys


def load(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def describe(values):
    return f"{median(values):.2f} [{min(values):.2f}, {max(values):.2f}]"


def report(root):
    data = load(root / "samples.jsonl")
    assert len({s["image"] for s in data}) == 1
    assert len({s["sha256"] for s in data if s["mode"] == "cold"}) == 1
    assert all("gvisor 10001" in s["kernel_uid"] for s in data)
    for manager in ("open", "k8s"):
        print(manager)
        for mode, expected in (("cold", 12), ("warm", 8), ("pair", 8), ("checks", 1), ("ttl", 1)):
            group = [s for s in data if s["manager"] == manager and s["mode"] == mode]
            assert len(group) == expected, (manager, mode, len(group))
            print(" ", mode, "n", len(group), "first ms", describe([r["first_ms"] for r in group]),
                  "exec retries", sum(r["retries"] for r in group))
            if mode == "cold":
                for key in ("manager_ready_ms", "put1_ms", "get1_ms", "put8_ms", "get8_ms",
                            "normalize_ms", "delete_ack_ms", "pod_gone_ms"):
                    print("   ", key, describe([r[key] for r in group]))
                times = [t for row in group for t in row["exec_ms"]]
                assert len(times) == expected * 5
                print("    exec_ms", describe(times))
            if mode == "warm" and manager == "k8s":
                assert all(s["pool_hit"] for s in group)
            if mode == "checks":
                assert group[0]["network"] == [200, 403, "TimeoutError"]
                assert group[0]["failed_command_code"] == 17 and group[0]["usable_after_failure"]
            if mode == "ttl":
                assert group[0]["ttl_s"] == 60
                print("    Pod lifetime ms", group[0]["elapsed_ms"])
    samples = load(root / "idle.jsonl")
    for label in ("open", "k8s", "open_controller", "open_server", "k8s_controller"):
        distinct = {s[label]["time"]: s[label] for s in samples if label in s and s[label]["memory_bytes"]}
        times = sorted(distinct)
        first, last = times[0], times[-1]
        seconds = (datetime.fromisoformat(last) - datetime.fromisoformat(first)).total_seconds()
        assert seconds > 0
        cores = (distinct[last]["cpu_ns"] - distinct[first]["cpu_ns"]) / 1e6 / seconds
        print(label, "samples", len(times), "working set MiB",
              describe([v["memory_bytes"] / 2**20 for v in distinct.values()]),
              f"CPU {cores:.3f}m over {seconds:.1f}s")


def report_demos(path):
    """Summarize real gateway runs separately from isolated manager samples."""
    data = load(path)
    for backend in ("opensandbox", "agent-sandbox"):
        for task in ("photo", "diagnose"):
            group = [r for r in data if r["backend"] == backend and r["task"] == task]
            assert group, (backend, task)
            expected = "done" if task == "photo" else "awaiting_confirmation"
            successes = sum(r["status"] == expected and (
                r.get("finished_by") == "agent" if task == "photo" else r.get("port") == [8081, 8080]
            ) for r in group)
            print(backend, task, f"{successes}/{len(group)}", "elapsed ms", describe([r["elapsed_ms"] for r in group]),
                  "tokens", describe([r["tokens"] for r in group]) if all(r["tokens"] is not None for r in group) else "partial")
            if task == "diagnose" and all(r["sandbox_ms"] is not None for r in group):
                print("    validation ms", describe([r["sandbox_ms"] for r in group]))


if __name__ == "__main__":
    directory = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("records")
    report(directory)
    if (directory / "demos.jsonl").exists():
        report_demos(directory / "demos.jsonl")
