"""Recompute medians from an ordered poll/wait run without cluster access."""
import json
import math
from pathlib import Path
from statistics import median
import sys

ARMS = ("poll", "wait")
TIMINGS = ("elapsed_ms", "visible_ms", "sandbox_ms", "image_ms", "agent_ms", "wait_ms")
TOKENS = ("input_tokens", "output_tokens", "total_tokens", "cached_tokens")


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def goal(row):
    size = row.get("dimensions")
    return (row["status"] == "done" and row["edit_count"] == 1
            and isinstance(size, list) and len(size) == 2
            and all(type(side) is int and side > 0 for side in size))


def clean(row):
    return (goal(row) and row.get("by") == "agent" and not row.get("error")
            and bool(row["calls"]) and all(call["ok"] for call in row["calls"]))


def validate(data):
    if not data:
        raise ValueError("Empty run")
    setup = data[0]
    n = setup.get("rounds")
    if (setup.get("kind") != "setup" or type(n) is not int or n < 1
            or not number(setup.get("delay_ms")) or not setup.get("model")
            or setup.get("backend") not in ("stub", "gateway")):
        raise ValueError("Missing model, backend, delay or round count")
    rows = data[1:]
    expected = [(i, pos, arm) for i in range(n)
                for pos, arm in enumerate(ARMS if i % 2 == 0 else ARMS[::-1])]
    if [(r.get("index"), r.get("position"), r.get("arm")) for r in rows] != expected:
        raise ValueError("Missing, duplicated or out-of-order trial")
    for row in rows:
        if (type(row.get("edit_count")) is not int or row["edit_count"] < 0
                or type(row.get("attempts")) is not int or row["attempts"] < 0
                or not isinstance(row.get("tools"), list)
                or any(t not in ("normalize", "edit", "finish") for t in row["tools"])
                or not isinstance(row.get("calls"), list)):
            raise ValueError("Invalid tool or attempt accounting")
        if any(row.get(key) is not None and not number(row[key]) for key in TIMINGS):
            raise ValueError("Invalid timing")
        if (row.get("visible_ms") is not None and row.get("sandbox_ms") is not None
                and row["visible_ms"] < row["sandbox_ms"]):
            raise ValueError("Visible duration is shorter than sandbox preparation")
        if goal(row) and row.get("by") == "agent":
            tools = row["tools"]
            if (not all(t in tools for t in ("normalize", "edit", "finish"))
                    or not tools.index("normalize") < tools.index("edit") < tools.index("finish")):
                raise ValueError("Completed output lacks the ordered photo steps")
        for call in row["calls"]:
            if type(call.get("ok")) is not bool:
                raise ValueError("Invalid model outcome")
            for key in (*TOKENS, "ttft_ms"):
                if call.get(key) is not None and not number(call[key]):
                    raise ValueError("Invalid model usage")
            if all(call.get(key) is not None for key in ("input_tokens", "cached_tokens")):
                if call["cached_tokens"] > call["input_tokens"]:
                    raise ValueError("Cached input exceeds total input")
            if all(call.get(key) is not None for key in TOKENS[:3]):
                if call["input_tokens"] + call["output_tokens"] != call["total_tokens"]:
                    raise ValueError("Inconsistent token accounting")
    return rows


def metrics(row):
    result = {key: row.get(key) for key in TIMINGS}
    result.update(finish_calls=row["tools"].count("finish"), model_calls=len(row["calls"]))
    if result["visible_ms"] is not None and result["sandbox_ms"] is not None:
        result["visible_without_sandbox_ms"] = result["visible_ms"] - result["sandbox_ms"]
    for key in TOKENS:
        if all(call.get(key) is not None for call in row["calls"]):
            result[key] = sum(call[key] for call in row["calls"])
    if "input_tokens" in result and "cached_tokens" in result:
        result["uncached_input"] = result["input_tokens"] - result["cached_tokens"]
    return result


def summarize(data):
    rows = validate(data)
    report = {}
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        calls = [c for row in group for c in row["calls"]]
        report[arm] = dict(trials=len(group), goal=sum(goal(r) for r in group),
                           clean=sum(clean(r) for r in group), calls=len(calls),
                           ok_calls=sum(c["ok"] for c in calls))
    pairs = []
    for left, right in zip(rows[::2], rows[1::2]):
        if clean(left) and clean(right):
            arms = {r["arm"]: metrics(r) for r in (left, right)}
            pairs.append((arms["poll"], arms["wait"]))
    paired = report["paired"] = {}
    for key in (*TIMINGS, "finish_calls", "model_calls", *TOKENS,
                "uncached_input", "visible_without_sandbox_ms"):
        values = [(a[key], b[key]) for a, b in pairs
                  if a.get(key) is not None and b.get(key) is not None]
        if values:
            paired[key] = dict(n=len(values), poll=median(a for a, _ in values),
                               wait=median(b for _, b in values),
                               wait_minus_poll=median(b - a for a, b in values),
                               wait_lower=sum(b < a for a, b in values))
    return report


if __name__ == "__main__":
    print(json.dumps(summarize(read(Path(sys.argv[1]))), indent=2))
