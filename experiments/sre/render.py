"""Render the SRE trial from local files. No credential values are embedded."""
from pathlib import Path
import sys
import re

import yaml

ROOT = Path(__file__).parent
ROLES = ("kubernetes", "metrics", "logs")
ORIGIN = "http://hiroute-k8s-control-plane:32084"
VERSION = "api.kagent.dev/v1alpha3"


def reference(name):
    return {"secretKeyRef": {"name": name, "key": "key"}}


def config(name, namespace, files):
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "namespace": namespace},
            "data": {p.name: p.read_text() for p in files}}


def service(name, ns, script, files, env, *, port=None):
    labels = {"app": name}
    meta = {"name": name, "namespace": ns}
    yield config(name, ns, files)
    image = "ail-substrate-bench:ab1" if ns == "kagent" else "ail-demo:pi-opensandbox"
    container = {"name": name, "image": "docker.io/library/" + image, "imagePullPolicy": "Never",
                 "command": ["python3", "-B", "/code/" + script], "env": env,
                 "readinessProbe": {"tcpSocket": {"port": 8181}, "periodSeconds": 2},
                 "securityContext": {"runAsUser": 10001, "allowPrivilegeEscalation": False,
                                     "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                 "volumeMounts": [{"name": "code", "mountPath": "/code", "readOnly": True}],
                 "resources": {"limits": {"memory": "192Mi", "cpu": "500m"}}}
    pod = {"containers": [container], "automountServiceAccountToken": False,
           "volumes": [{"name": "code", "configMap": {"name": name}}]}
    if name == "sre-web":
        pod["volumes"].append({"name": "catalog", "configMap": {"name": "sre-catalog"}})
        container["volumeMounts"].append({"name": "catalog", "mountPath": "/code/catalog", "readOnly": True})
    if name == "sre-evidence":
        pod.update(serviceAccountName="sre-reader", automountServiceAccountToken=True)
    yield {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta,
           "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "selector": {"matchLabels": labels},
                    "template": {"metadata": {"labels": labels}, "spec": pod}}}
    spec = {"selector": labels, "ports": [{"port": 8181, "targetPort": 8181}]}
    if port:
        spec["type"] = "NodePort"
        spec["ports"][0]["nodePort"] = port
    yield {"apiVersion": "v1", "kind": "Service", "metadata": meta, "spec": spec}


def agents(digest):
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Expected a manifest digest")
    _, harness, _, _ = yaml.safe_load_all((ROOT.parent / "kagent_pi/agent.yaml.in").read_text())
    _, pool = yaml.safe_load_all((ROOT.parent / "kagent_pi/pool.yaml").read_text())
    pool["metadata"]["name"] = "sre-worker"
    pool["metadata"]["labels"]["kagent.dev/worker-pool-name"] = "sre-worker"
    pool["spec"]["template"]["resources"]["limits"] = {"cpu": "3", "memory": "4Gi"}
    yield pool
    for role in ROLES:
        name = "sre-" + role
        meta = {"name": name, "namespace": "kagent"}
        yield {"apiVersion": VERSION, "kind": "EgressPolicy", "metadata": meta,
               "spec": {"destinations": [{"origin": ORIGIN, "authentication": {
                   "header": "Authorization", "prefix": "Bearer ", **reference(name)}}]}}
        yield {"apiVersion": VERSION, "kind": "Harness", "metadata": meta,
               "spec": {"byo": {}, "workload": {"image": "localhost:5001/ail/pi@" + digest,
                                                "command": ["/opt/pi/adapter"]},
                        "env": [*harness["spec"]["env"], {"name": "AIL_PI_ROLE", "value": role},
                                {"name": "AIL_PI_TOOLS_URL", "value": ORIGIN}],
                        "substrate": {"workerPoolRef": {"name": "sre-worker"},
                                      "snapshotPolicy": {"location": "s3://ate-snapshots/kagent/"}}}}
        yield {"apiVersion": VERSION, "kind": "AgentTemplate", "metadata": meta,
               "spec": {"description": "Read-only orders incident analysis: " + role,
                        "modelConfig": {"name": "pi-hiroute"},
                        "systemPrompt": "Inspect only your assigned source. No changes."}}
        yield {"apiVersion": VERSION, "kind": "Agent", "metadata": meta,
               "spec": {"template": {"ref": {"name": name}}, "harnessRef": {"name": name},
                        "egressPolicyRefs": [{"name": name}]}}


def resources(mode):
    if mode == "agents":
        yield from agents(sys.argv[2])
    elif mode == "reader":
        yield from service("sre-evidence", "ail-sre", "reader.py", [ROOT / "reader.py", ROOT / "evidence.py"],
                           [{"name": "KEY_" + r.upper(), "valueFrom": reference("sre-" + r)} for r in ROLES],
                           port=32084)
    elif mode == "coordinator":
        yield from service("sre-coordinator", "kagent", "coordinator.py", [ROOT / "coordinator.py"],
                           [{"name": "SRE_KEY", "valueFrom": reference("sre-coordinator")}], port=32085)
    elif mode == "web":
        app = ROOT.parents[1] / "apps/demo/ail_demo"
        files = [ROOT / f for f in ["web.py", "index.html", "sre.js", "sre.css", "strings.en.json", "strings.zh.json"]]
        yield from service("sre-web", "demo", "web.py", files,
                           [{"name": "SRE_KEY", "valueFrom": reference("sre-coordinator")}])
        catalog = config("sre-catalog", "demo", [app / f for f in [
            "demos.html", "lab.css", "static/strings.en.json", "static/strings.zh.json"]])
        html = catalog["data"]["demos.html"]
        catalog["data"]["demos.html"] = html.replace("data-sre hidden", "data-sre").replace(
            'class="demo-grid"', 'class="demo-grid with-sre"')
        yield catalog
    else:
        raise ValueError(mode)


if __name__ == "__main__":
    print(yaml.safe_dump_all(resources(sys.argv[1]), sort_keys=False))
