"""Sample idle installed stacks after disposable jobs have been deleted."""
from collections import defaultdict
import json
import subprocess
import time

NODE = "ail-substrate-ab-control-plane"


def sample():
    path = f"/api/v1/nodes/{NODE}/proxy/stats/summary"
    pods = json.loads(subprocess.check_output(["kubectl", "get", "--raw", path]))["pods"]
    groups = defaultdict(list)
    for pod in pods:
        ref = pod["podRef"]
        ns, name = ref["namespace"], ref["name"]
        if ns == "opensandbox-system":
            group = "open"
        elif ns == "ail-runtime":
            group = "worker"
        elif ns == "podcertificate-controller-system":
            group = "control"
        elif ns == "ate-system" and name.startswith(("rustfs-", "postgres-")) and "bucket-init" not in name:
            group = "storage"
        elif ns == "ate-system" and name.startswith(("ate-", "atenet-", "atelet-")):
            group = "control"
        else:
            continue
        m = pod["memory"]
        groups[group].append((m["time"], m["workingSetBytes"]))
    counts = {g: len(v) for g, v in groups.items()}
    if counts != {"open": 2, "control": 9, "storage": 2, "worker": 1}:
        raise RuntimeError(f"Unexpected stack size {counts}")
    return {k: sorted(v) for k, v in groups.items()}


if __name__ == "__main__":
    if subprocess.check_output(["kubectl", "config", "current-context"], text=True).strip() != "kind-ail-substrate-ab":
        raise SystemExit("Expected the isolated Kind cluster")
    for i in range(6):
        if i:
            time.sleep(10)
        print(json.dumps(sample()), flush=True)
