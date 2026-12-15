"""Take paired kubelet working set and CPU readings for idle sandboxes."""
import json
import subprocess
import sys
import time

from experiments.sandbox.idle import snapshot


def measure(manager):
    names = {}
    with open("experiments/runtime/bench.py") as source:
        cmd = ["kubectl", "-n", "opensandbox-system", "exec", "-i", "ail-compare", "--",
               "env", "PYTHONPATH=/tmp:/app/ail_demo:/app", "python", "-B", "-u", "-", manager, "idle", "1"]
        with subprocess.Popen(cmd, text=True, stdin=source, stdout=subprocess.PIPE) as process:
            for _ in range(2):
                row = json.loads(process.stdout.readline())
                names[row["runtime"]] = row["pod"]
            if set(names) != {"runc", "gvisor"}:
                raise RuntimeError("Missing runtime")
            time.sleep(24)
            for _ in range(6):
                print(json.dumps({"manager": manager, "stats": snapshot(names)}), flush=True)
                time.sleep(10)
            if process.wait(timeout=120):
                raise RuntimeError("Idle probe failed")


if __name__ == "__main__":
    if subprocess.check_output(["kubectl", "config", "current-context"], text=True).strip() != "kind-hiroute-k8s":
        raise SystemExit("Expected the local Kind lab")
    measure(sys.argv[1])
