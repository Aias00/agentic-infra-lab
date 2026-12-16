"""Create a private disposable client. No changes to the demo or sandbox server."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import time

from experiments.mcp.run import RUN, deploy, kubectl, resource

NS = "opensandbox-system"
NAME = "ail-retry-" + RUN
HERE = Path(__file__).resolve().parent


def fixtures(image, rounds):
    files = {f: (HERE / f).read_text() for f in ("client.py", "create.py", "commands.py")}
    yield resource("ConfigMap", NS, NAME, data=files)
    container = {
        "name": "client", "image": image, "imagePullPolicy": "IfNotPresent",
        "command": ["python", "-B", "-u", "/bench/client.py"],
        "env": [{"name": "PYTHONPATH", "value": "/app"},
                {"name": "RUN", "value": NAME}, {"name": "IMAGE", "value": image},
                {"name": "ROUNDS", "value": str(rounds)},
                {"name": "API_KEY", "valueFrom": {"secretKeyRef": {
                    "name": "opensandbox-api-key", "key": "api-key"}}}],
        "volumeMounts": [{"name": "code", "mountPath": "/bench", "readOnly": True}],
        "securityContext": {"runAsUser": 10001, "runAsNonRoot": True,
                            "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]}},
        "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                      "limits": {"cpu": "500m", "memory": "384Mi"}},
    }
    yield resource("Pod", NS, NAME, spec={
        "automountServiceAccountToken": False, "restartPolicy": "Never",
        "activeDeadlineSeconds": 1800, "containers": [container],
        "volumes": [{"name": "code", "configMap": {"name": NAME}}],
    })


def run(context, rounds):
    if kubectl("config", "current-context") != context:
        raise RuntimeError("Unexpected Kubernetes context")
    image = kubectl("-n", "demo", "get", "deploy/demo-app", "-o",
                    "jsonpath={.spec.template.spec.containers[?(@.name=='app')].image}")
    if not image:
        raise RuntimeError("Missing demo image")
    print("Fixture:", NAME, file=sys.stderr, flush=True)
    with ExitStack() as stack:
        for obj in fixtures(image, rounds):
            deploy(stack, obj)
        count = 0
        while True:
            phase = kubectl("-n", NS, "get", "pod", NAME, "-o", "jsonpath={.status.phase}")
            if phase in ("Running", "Succeeded", "Failed"):
                rows = [json.loads(line[7:]) for line in kubectl("-n", NS, "logs", NAME).splitlines()
                        if line.startswith("RESULT ")]
                for row in rows[count:]:
                    print(json.dumps(row), flush=True)
                count = len(rows)
                if phase in ("Succeeded", "Failed"):
                    if phase != "Succeeded" or not rows or rows[-1]["kind"] != "end":
                        raise RuntimeError("Incomplete trial")
                    break
            time.sleep(4)
        for _ in range(20):
            if not kubectl("-n", "opensandbox", "get", "batchsandboxes.sandbox.opensandbox.io",
                           "-l", "ail.run=" + NAME, "-o", "name"):
                return
            time.sleep(2)
        raise RuntimeError("Trial sandboxes still present")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="Create real temporary sandboxes.")
    parser.add_argument("--context", required=True)
    parser.add_argument("--rounds", type=int, choices=range(1, 7), default=4)
    args = parser.parse_args()
    run(args.context, args.rounds)
