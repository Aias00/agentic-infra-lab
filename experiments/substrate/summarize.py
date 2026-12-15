"""Validate the recorded blocks and report medians, without cluster access."""
import hashlib
import json
from math import isfinite
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).with_name("records")
MANAGERS = ("open", "substrate")
SHA = hashlib.sha256(bytes(range(256)) * 4096).hexdigest()


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def block(rows):
    order = [(i, arm) for i in range(12) for arm in (MANAGERS if i % 2 == 0 else MANAGERS[::-1])]
    if [(r["index"], r["manager"]) for r in rows] != order:
        raise ValueError("Expected 12 alternating pairs")
    result = {}
    for manager in MANAGERS:
        group = [r for r in rows if r["manager"] == manager]
        keys = ["create_ms", "first_ms", "first_http_ms", "put_ms", "get_ms", "normalize_ms", "delete_ack_ms"]
        if manager == "substrate":
            keys += ["suspend_ms", "resume_ms"]
        for r in group:
            if r["kernel"] != "4.19.0-gvisor" or r["uid"] != 10001 or r["counter"] != 1 or r["sha256"] is not None:
                raise ValueError("Expected a fresh gVisor instance under UID 10001")
            if not r["recovered"] or r["bytes_verified"] != 1048576:
                raise ValueError("Recovery or file round trip failed")
            if len(r["request_ms"]) != 5 or len(r["exec_ms"]) != 5:
                raise ValueError("Incomplete command sample")
            if not all(isfinite(t) and t > 0 for t in [r[k] for k in keys] + r["request_ms"] + r["exec_ms"]):
                raise ValueError("Invalid timing")
            if manager == "substrate":
                if r["restored_counter"] != 3 or r["restored_file"] != SHA:
                    raise ValueError("Resume lost memory or file state")
            elif r["pause_status"] != 409 or r["pause_reason"] != "gvisor_rootfs_unsupported":
                raise ValueError("Recheck OpenSandbox pause support")
        values = {k: median(r[k] for r in group) for k in keys}
        for key in ("request_ms", "exec_ms"):
            values[key] = median(t for r in group for t in r[key])
        result[manager] = {k: round(v, 3) for k, v in values.items()}
    a, b = ([r for r in rows if r["manager"] == arm] for arm in MANAGERS)
    result["substrate_lower_out_of_12"] = {
        k: sum(x[k] > y[k] for x, y in zip(a, b)) for k in ("first_ms", "normalize_ms")
    }
    return result


def idle(rows):
    expected = {"open": 2, "control": 9, "worker": 1, "storage": 2}
    if len(rows) != 6 or any({k: len(v) for k, v in row.items()} != expected for row in rows):
        raise ValueError("Expected six complete stack samples")
    totals = [{k: sum(v for _, v in values) for k, values in row.items()} for row in rows]
    for snapshot in totals:
        snapshot["substrate"] = sum(snapshot[k] for k in ("control", "worker", "storage"))
    return {k: round(median(sample[k] for sample in totals) / 2**20, 2) for k in totals[0]}


def report(root):
    batches = {name: read(root / (name + ".jsonl")) for name in ("golden", "cold")}
    results = {name: block(rows) for name, rows in batches.items()}
    digests = {row["jpeg_sha256"] for rows in batches.values() for row in rows}
    if len(digests) != 1 or len(bytes.fromhex(digests.pop())) != 32:
        raise ValueError("Expected identical JPEG digests")
    results["idle_mib"] = idle(read(root / "idle.jsonl"))
    return results


if __name__ == "__main__":
    print(json.dumps(report(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT), indent=2))
