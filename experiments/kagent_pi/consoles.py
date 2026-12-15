"""Render isolated copies of the release console for the two test arms.

Pass the live release-console Deployment as JSON on stdin. Only public
configuration and secret references are carried into the new manifests.
"""
import copy
import json
from pathlib import Path
import sys
import yaml

from render import INVOKE_ORIGIN, secret

SRC = Path(__file__).resolve().parents[2] / "apps/demo/ail_demo"


def manifests(deployment):
    spec = deployment["spec"]["template"]["spec"]
    c = spec["containers"][0]
    env = {e["name"]: e.get("value") for e in c["env"]}
    if (deployment["metadata"]["name"] != "release-console" or
            deployment["metadata"]["namespace"] != "demo" or
            (env.get("AIL_HARNESS"), env.get("AIL_MODEL_GATEWAY"), env.get("AIL_SANDBOX_BACKEND"))
            != ("pi", "hiroute", "opensandbox")):
        raise ValueError("Expected a Pi/HiRoute/OpenSandbox release console")
    files = ["release_console.py", "kagent_runtime.py", "static/topology-data.mjs"]
    config = "pi-release-code"
    yield {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": config, "namespace": "demo"},
           "data": {Path(f).name: (SRC / f).read_text() for f in files}}
    for backend in ["native", "managed"]:
        name = "pi-release-" + backend
        labels = {"app": name}
        meta = {"namespace": "demo", "name": name}
        pod = copy.deepcopy(spec)
        pod["automountServiceAccountToken"] = False
        container = pod["containers"][0]
        pod["volumes"].append({"name": "code", "configMap": {"name": config}})
        for path in files:
            container["volumeMounts"].append({"name": "code", "mountPath": "/app/ail_demo/" + path,
                                               "subPath": Path(path).name, "readOnly": True})
        if backend == "managed":
            container["env"] = [e for e in container["env"] if not e["name"].startswith("AIL_RELEASE_KAGENT_")]
            container["env"].extend([{"name": "AIL_RELEASE_KAGENT_URL", "value": INVOKE_ORIGIN},
                                     {"name": "AIL_RELEASE_KAGENT_KEY", "valueFrom": secret("pi-invoke", "key")}])
        yield {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": meta,
               "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress"],
                        "ingress": [{"from": [{"podSelector": {"matchLabels": {"app.kubernetes.io/name": "demo-app"}}}],
                                     "ports": [{"port": 8080}]}]}}
        yield {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta,
               "spec": {"replicas": 1, "selector": {"matchLabels": labels},
                        "template": {"metadata": {"labels": labels}, "spec": pod}}}


if __name__ == "__main__":
    print(yaml.safe_dump_all(manifests(json.load(sys.stdin)), sort_keys=False))
