"""Take paired kubelet working set and CPU readings for idle sandboxes."""
import json
import subprocess
import sys
import time


def snapshot(names, worker):
    path = f"/api/v1/nodes/{worker}/proxy/stats/summary"
    pods = json.loads(subprocess.check_output(["kubectl", "get", "--raw", path]))["pods"]
    rows = {}
    for pod in pods:
        ref = pod["podRef"]
        for label, identity in names.items():
            if (ref["namespace"], ref["name"]) == identity:
                rows[label] = {
                    "cpu_ns": pod["cpu"]["usageCoreNanoSeconds"],
                    "time": pod["cpu"]["time"],
                    "memory_bytes": pod["memory"]["workingSetBytes"],
                }
    if rows.keys() != names.keys():
        raise RuntimeError("Missing sandbox in kubelet stats")
    return rows


def measure(manager, worker):
    namespace = "opensandbox" if manager == "open" else "ail-compare"
    names = {}
    with open("experiments/runtime/bench.py") as source:
        cmd = ["kubectl", "-n", "opensandbox-system", "exec", "-i", "ail-compare", "--",
               "env", "PYTHONPATH=/tmp/vendor:/tmp:/app", "python", "-B", "-u", "-", manager, "idle", "1"]
        with subprocess.Popen(cmd, text=True, stdin=source, stdout=subprocess.PIPE) as process:
            for _ in range(2):
                row = json.loads(process.stdout.readline())
                names[row["runtime"]] = (namespace, row["pod"])
            if set(names) != {"runc", "gvisor"}:
                raise RuntimeError("Missing runtime")
            time.sleep(24)
            for _ in range(6):
                print(json.dumps({"manager": manager, "stats": snapshot(names, worker)}), flush=True)
                time.sleep(10)
            if process.wait(timeout=120):
                raise RuntimeError("Idle probe failed")


if __name__ == "__main__":
    measure(*sys.argv[1:])
