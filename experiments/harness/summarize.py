"""Recompute paired medians from a complete, ordered harness run. No cluster needed."""
import json
from pathlib import Path
from statistics import median
import sys

RECORD = Path(__file__).with_name("records") / "paired.jsonl"
ARMS = ("deepseek", "pi")
TASKS = ("photo", "diagnose")
PHOTO = ["sandbox_command_run", "image_edit_image", "sandbox_command_run"]
REQUIRED = {"deployment", "pods", "events"}


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def validate(data):
    if not data:
        raise ValueError("Empty run")
    setup = data[0]
    if setup.get("kind") != "setup" or setup["warm"] is not False or not setup["model"]:
        raise ValueError("Missing fixed model / cold setup")
    n = setup["rounds"]
    expected = [(i, task, arm, position) for i in range(n) for task in TASKS
                for position, arm in enumerate(ARMS if i % 2 == 0 else ARMS[::-1])]
    rows = data[1:]
    if n < 1 or [(r.get("index"), r.get("task"), r.get("harness"), r.get("position"))
                 for r in rows] != expected:
        raise ValueError("Missing, duplicated or out-of-order trial")
    for r in rows:
        if r["task"] == "photo":
            goal = r["status"] == "done" and r.get("by") == "agent" and r.get("dimensions") == [1008, 672]
            if goal and [t for t in r["tools"] if t in PHOTO] != PHOTO:
                raise ValueError("Unexpected photo tool sequence")
        else:
            goal = (r["status"] == "awaiting_confirmation" and r["port"] == [8081, 8080]
                    and REQUIRED <= set(r["tools"]))
        if r["goal"] != goal or (goal and not r["calls"]):
            raise ValueError("Outcome does not match recorded evidence")
        if r["elapsed_ms"] < 0 or any(t < 0 for t in r["runtime_ms"]):
            raise ValueError("Invalid timing")
        for call in r["calls"]:
            if call.get("cached_tokens", 0) > call.get("input_tokens", 0):
                raise ValueError("Cached input exceeds total input")
            if type(call["ok"]) is not bool:
                raise ValueError("Invalid call outcome")
            if {"input_tokens", "output_tokens", "total_tokens"} <= call.keys():
                if call["input_tokens"] + call["output_tokens"] != call["total_tokens"]:
                    raise ValueError("Inconsistent token accounting")
    return rows


def clean(r):
    return r["goal"] and bool(r["calls"]) and all(c["ok"] for c in r["calls"])


def metrics(row):
    # Setup is measured even on failures. Fast failures must not lower successful latency.
    result = {"runtime_ms": next(iter(row["runtime_ms"]), None),
              "first_request_ms": row.get("first_request_ms")}
    if not row["goal"]:
        return result
    result.update({k: row.get(k) for k in ("elapsed_ms", "visible_ms", "agent_ms", "sandbox_ms")})
    if clean(row):
        result["clean_elapsed_ms"] = row["elapsed_ms"]
        for key in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
            if all(key in call for call in row["calls"]):
                result[key] = sum(call[key] for call in row["calls"])
        if "input_tokens" in result and "cached_tokens" in result:
            result["uncached_input"] = result["input_tokens"] - result["cached_tokens"]
    return result


def summarize(data):
    rows = validate(data)
    report = {}
    for task in TASKS:
        trials = [r for r in rows if r["task"] == task]
        summary = report[task] = {}
        for arm in ARMS:
            group = [r for r in trials if r["harness"] == arm]
            calls = [c for row in group for c in row["calls"]]
            ttft = [c["ttft_ms"] for c in calls if c["ok"] and "ttft_ms" in c]
            summary[arm] = dict(trials=len(group), goal=sum(r["goal"] for r in group),
                                clean=sum(clean(r) for r in group), calls=len(calls),
                                ok_calls=sum(c["ok"] for c in calls), ttft_n=len(ttft),
                                ttft_ms=median(ttft) if ttft else None)
        paired = summary["paired"] = {}
        by_round = {(r["index"], r["harness"]): metrics(r) for r in trials}
        for key in ("runtime_ms", "first_request_ms", "elapsed_ms", "visible_ms", "agent_ms", "sandbox_ms",
                    "clean_elapsed_ms", "input_tokens", "output_tokens", "total_tokens", "cached_tokens", "uncached_input"):
            values = [tuple(by_round[i, arm].get(key) for arm in ARMS) for i in range(data[0]["rounds"])]
            pairs = [(a, b) for a, b in values if a is not None and b is not None]
            if pairs:
                paired[key] = dict(n=len(pairs), deepseek=median(a for a, _ in pairs),
                                   pi=median(b for _, b in pairs), pi_minus_deepseek=median(b-a for a, b in pairs),
                                   pi_lower=sum(b < a for a, b in pairs))
    return report


if __name__ == "__main__":
    print(json.dumps(summarize(read(Path(sys.argv[1]) if len(sys.argv) > 1 else RECORD)), indent=2))
