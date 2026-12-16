"""Check the paired fault matrix before reporting outcomes and side effects."""
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys

RECORD = Path(__file__).with_name("records") / "gke.jsonl"
CASES = ("normal", "before_send", "truncated")


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def expected(rounds):
    for kind, cases, arms in (("command", CASES, ("app", "conservative")),
                              ("create", (None,), ("replay", "lookup"))):
        for i in range(rounds):
            for case in cases:
                for pos, arm in enumerate(arms if i % 2 == 0 else arms[::-1]):
                    yield kind, i, case, pos, arm


def count(value):
    return type(value) is int and value >= 0


def summarize(data):
    if not data or data[0].get("kind") != "setup" or data[-1].get("kind") != "end":
        raise ValueError("Incomplete run")
    rounds = data[0]["rounds"]
    if not count(rounds) or not 1 <= rounds <= 6 or not data[-1]["control_removed"]:
        raise ValueError("Invalid setup or incomplete cleanup")
    rows = data[1:-1]
    if [(r["kind"], r["index"], r.get("case"), r["position"], r["arm"]) for r in rows] != list(expected(rounds)):
        raise ValueError("Missing, duplicate or out-of-order trials")
    for r in rows:
        if r["kind"] == "create":
            if (not r["closed_before_response"] or r["remaining"] != 0
                    or r["posts"] != (2 if r["arm"] == "replay" else 1)
                    or r["ready_sandboxes"] != (1 if r["original_reused"] else 2)
                    or not count(r["recovered_ms"])):
                raise ValueError("Invalid creation evidence")
        else:
            if (r["cut"] != (r["case"] == "truncated")
                    or r["before_send_failures"] != int(r["case"] == "before_send")
                    or not all(count(r[k]) for k in ("sends", "side_effects", "attempts", "elapsed_ms"))
                    or r["attempts"] != r["sends"] + r["before_send_failures"]):
                raise ValueError("Invalid command fault or counts")
            status = ("confirmed" if r["exit_code"] is not None and r["error"] is None else
                      "uncertain" if r["sends"] else "not_sent")
            if r["status"] != status:
                raise ValueError("Inconsistent command outcome")
    creates = {}
    for arm in ("replay", "lookup"):
        group = [r for r in rows if r["arm"] == arm]
        creates[arm] = dict(posts=sum(r["posts"] for r in group),
                            reused=sum(r["original_reused"] for r in group),
                            ready=sum(r["ready_sandboxes"] for r in group),
                            recovery_ms=median(r["recovered_ms"] for r in group))
    commands = {}
    for case in CASES:
        commands[case] = {}
        for arm in ("app", "conservative"):
            group = [r for r in rows if r["arm"] == arm and r["case"] == case]
            commands[case][arm] = dict(sends=sum(r["sends"] for r in group),
                                       writes=sum(r["side_effects"] for r in group),
                                       repeated=sum(r["side_effects"] > 1 for r in group),
                                       outcomes=dict(Counter(r["status"] for r in group)),
                                       exit_zero=sum(r["exit_code"] == 0 for r in group))
    return dict(rounds=rounds, create=creates, command=commands)


if __name__ == "__main__":
    print(json.dumps(summarize(read(Path(sys.argv[1]) if len(sys.argv) > 1 else RECORD)), indent=2))
