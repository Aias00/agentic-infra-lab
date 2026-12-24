"""Compare the two recorded runs separately with within-round label swaps."""
from itertools import product
from pathlib import Path
from statistics import median

from experiments.runtime import summarize


def paired_check(rows, manager, metric):
    """Return the median difference and two-sided fraction at least as extreme."""
    values = {(r["index"], r["runtime"]): r[metric] for r in rows
              if r["mode"] == "cold" and r["manager"] == manager}
    pairs = [(values[i, "runc"], values[i, "gvisor"]) for i in range(summarize.COUNTS["cold"])]

    def delta(swaps):
        a = median(pair[i] for pair, i in zip(pairs, swaps))
        b = median(pair[1 - i] for pair, i in zip(pairs, swaps))
        return b - a

    observed = delta([0] * len(pairs))
    # Include ties despite floating-point rounding of millisecond differences.
    hits = sum(abs(delta(bits)) >= abs(observed) - 1e-9
               for bits in product((0, 1), repeat=len(pairs)))
    return observed, hits / (2 ** len(pairs))


if __name__ == "__main__":
    records = Path(__file__).with_name("records")
    for root in (records, records / "kind-20261224"):
        rows = summarize.read(root / "kind.jsonl")
        summarize.validate(rows)
        for manager in summarize.MANAGERS:
            for metric in ("first_ms", "small_files_ms"):
                difference, p = paired_check(rows, manager, metric)
                print(f"{root.name} {manager} {metric} delta={difference:+.3f} ms p={p:.4f}")
