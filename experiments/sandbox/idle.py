"""Sample kubelet counters for two idle test Pods and their control planes."""
import json
import subprocess
import time


def snapshot(names, nodes):
    rows = {}
    for node in nodes:
        path = f"/api/v1/nodes/{node}/proxy/stats/summary"
        pods = json.loads(subprocess.check_output(["kubectl", "get", "--raw", path]))["pods"]
        for pod in pods:
            ref = pod["podRef"]
            for label, (namespace, prefix) in names.items():
                if ref["namespace"] == namespace and ref["name"].startswith(prefix):
                    if label in rows:
                        raise RuntimeError(f"Multiple Pods matched {label}")
                    rows[label] = {
                        "cpu_ns": pod["cpu"]["usageCoreNanoSeconds"],
                        "time": pod["cpu"]["time"],
                        "memory_bytes": pod["memory"]["workingSetBytes"],
                    }
    return rows


if __name__ == "__main__":
    nodes = subprocess.check_output(["kubectl", "get", "nodes", "-o",
                                     "jsonpath={.items[*].metadata.name}"], text=True).split()
    names = {"open_controller": ("opensandbox-system", "opensandbox-controller-manager-"),
             "open_server": ("opensandbox-system", "opensandbox-server-"),
             "k8s_controller": ("agent-sandbox-system", "agent-sandbox-controller-")}
    with open("experiments/sandbox/compare.py") as source:
        process = subprocess.Popen(["kubectl", "-n", "opensandbox-system", "exec", "-i", "ail-compare", "--",
                                    "env", "PYTHONPATH=/tmp/vendor:/tmp:/app", "python", "-B", "-u", "-", "idle", "1"],
                                   text=True, stdin=source, stdout=subprocess.PIPE)
        for _ in range(2):
            row = json.loads(process.stdout.readline())
            namespace = "opensandbox" if row["manager"] == "open" else "ail-compare"
            names[row["manager"]] = (namespace, row["pod"])
        time.sleep(24)
        for _ in range(6):
            print(json.dumps(snapshot(names, nodes)), flush=True)
            time.sleep(10)
        raise SystemExit(process.wait(timeout=120))
