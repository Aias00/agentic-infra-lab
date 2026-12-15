"""Sample kubelet counters for two idle test Pods and their control planes."""
import json
import subprocess
import time


def snapshot(names):
    rows = {}
    for node in ["hiroute-k8s-worker", "hiroute-k8s-worker2"]:
        path = f"/api/v1/nodes/{node}/proxy/stats/summary"
        pods = json.loads(subprocess.check_output(["kubectl", "get", "--raw", path]))["pods"]
        for pod in pods:
            name = pod["podRef"]["name"]
            for label, prefix in names.items():
                if name.startswith(prefix):
                    rows[label] = {
                        "cpu_ns": pod["cpu"]["usageCoreNanoSeconds"],
                        "time": pod["cpu"]["time"],
                        "memory_bytes": pod["memory"]["workingSetBytes"],
                    }
    return rows


if __name__ == "__main__":
    assert subprocess.check_output(["kubectl", "config", "current-context"], text=True).strip() == "kind-hiroute-k8s"
    names = {"open_controller": "opensandbox-controller-manager-", "open_server": "opensandbox-server-",
             "k8s_controller": "agent-sandbox-controller-"}
    with open("experiments/sandbox/compare.py") as source:
        process = subprocess.Popen(["kubectl", "-n", "opensandbox-system", "exec", "-i", "ail-compare", "--",
                                    "env", "PYTHONPATH=/tmp/vendor:/tmp:/app", "python", "-B", "-u", "-", "idle", "1"],
                                   text=True, stdin=source, stdout=subprocess.PIPE)
        for _ in range(2):
            row = json.loads(process.stdout.readline())
            names[row["manager"]] = row["pod"]
        time.sleep(24)
        for _ in range(6):
            print(json.dumps(snapshot(names)), flush=True)
            time.sleep(10)
        raise SystemExit(process.wait(timeout=120))
