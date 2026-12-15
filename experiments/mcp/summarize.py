"""Offline validation and paired statistics for run.py JSON Lines."""
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys

MODES = ("gateway", "direct")


def dist(values):
    values = sorted(values)
    return round(median(values), 3), values[ceil(.95 * len(values)) - 1]


def reached(row):
    if row["endpoint"] == "photo":
        return (row.get("status") == "done" and row.get("by") == "agent"
                and row["tools"] == ["sandbox_command_run", "image_edit_image", "sandbox_command_run"])
    return (row.get("status") == "awaiting_confirmation" and row.get("port") == [8081, 8080]
            and {"deployment", "pods", "events"} <= set(row["tools"]))


def summarize(rows):
    if any(r["kind"] == "failure" for r in rows):
        raise ValueError("Incomplete experiment")
    ready = [r for r in rows if r["kind"] == "ready"]
    if len(ready) != 1 or ready[0].get("higress") not in (None, "native", "pass"):
        raise ValueError("Expected one known configuration")
    higress = ready[0].get("higress")
    modes = (*MODES, "higress") if higress else MODES
    if any(r["kind"] != "ready" and (r.get("mode") not in modes or
           r.get("endpoint") not in ("photo", "release")) for r in rows):
        raise ValueError("Unexpected arm or endpoint")
    policies = [r for r in rows if r["kind"] == "policy"]
    if len(policies) != 2 * len(modes) or not all(r["ok"] and r["no_auth_status"] == 401 for r in policies):
        raise ValueError("Missing or failed role checks")
    report = {}
    for endpoint in ("photo", "release"):
        groups = {}
        for mode in modes:
            arm = [r for r in rows if r.get("endpoint") == endpoint and r.get("mode") == mode]
            policy = [r for r in arm if r["kind"] == "policy"]
            if len(policy) != 1:
                raise ValueError("Role checks must cover every mode and endpoint")
            if mode == "higress" and higress == "native":
                restricted = ["sandbox_command_run"] if endpoint == "photo" else ["deployment"]
                if (policy[0].get("mcp_server") != "ail-higress-" + endpoint or
                        policy[0].get("restricted_tools") != restricted):
                    raise ValueError("Missing native Higress MCP filter evidence")
            for kind in ("rpc", "demo"):
                sample = sorted([r for r in arm if r["kind"] == kind], key=lambda r: r["index"])
                if [r["index"] for r in sample] != list(range(len(sample))):
                    raise ValueError("Duplicate or missing round")
                groups[mode, kind] = sample
        for kind in ("rpc", "demo"):
            if len({len(groups[m, kind]) for m in modes}) != 1:
                raise ValueError("Unpaired results")
        rpc = [r for m in modes for r in groups[m, "rpc"]]
        if not rpc or not all(r["ok"] for r in rpc) or len({r["schema_sha256"] for r in rpc}) != 1:
            raise ValueError("Calls failed or tool definitions differed")
        result = report[endpoint] = {}
        for metric in ("discovery_ms", "call_ms"):
            a, e = [[r[metric] for r in groups[m, "rpc"]] for m in MODES]
            diff = [x-y for x, y in zip(a, e)]
            result[metric] = {"n": len(a), "gateway_p50_p95": dist(a), "direct_p50_p95": dist(e),
                              "paired_delta_p50": round(median(diff), 3), "direct_faster": sum(d > 0 for d in diff)}
            if higress:
                d = [r[metric] for r in groups["higress", "rpc"]]
                result[metric].update(higress_p50_p95=dist(d),
                                      higress_minus_direct_p50=round(median(x-y for x, y in zip(d, e)), 3),
                                      higress_minus_gateway_p50=round(median(x-y for x, y in zip(d, a)), 3))
        for mode in modes:
            jobs = groups[mode, "demo"]
            if not jobs:
                continue
            tokens = [r["tokens"] for r in jobs if r.get("tokens") is not None]
            result[mode] = {"n": len(jobs), "goal_reached": sum(map(reached, jobs)),
                            "clean_runs": sum(r["ok"] for r in jobs),
                            "elapsed_ms": median(r["elapsed_ms"] for r in jobs),
                            "model_ok": sum(r.get("ok_calls", 0) for r in jobs),
                            "model_calls": sum(r.get("calls", 0) for r in jobs),
                            "tokens_complete": len(tokens),
                            "median_tokens": median(tokens) if len(tokens) == len(jobs) else None}
    return report


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("records") / "kind.jsonl"
    print(json.dumps(summarize([json.loads(line) for line in path.read_text().splitlines()]), indent=2))
