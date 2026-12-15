"""Render temporary OpenSandbox servers for a controlled runc/gVisor comparison.

The servers reuse the installed 1.3.1 BatchSandbox controller, workload namespace
and API-key Secret. The caller must use create (never apply) and remove only these
objects after checking its own run label. No existing object is emitted here.
"""
from __future__ import annotations

import argparse
import json

import yaml

SYSTEM = "opensandbox-system"
WORKLOADS = "opensandbox"
SERVER_IMAGE = "docker.io/opensandbox/server:release-1.3.1"
EXECD_IMAGE = "docker.io/opensandbox/execd:release-1.3.1"
WORKER = "hiroute-k8s-worker"
SERVER_WORKER = "hiroute-k8s-worker2"


def resources(runtime: str, run: str):
    """Return new resources, without reading or modifying cluster objects."""
    if runtime not in ("runc", "gvisor") or not run or not run.isalnum():
        raise ValueError("Expected runc/gvisor and an alphanumeric run ID")
    name = f"ail-runtime-{runtime}"
    labels = {"app": name, "ail.runtime": runtime, "ail.run": run}

    def resource(kind, **kwargs):
        api = {"Deployment": "apps/v1", "NetworkPolicy": "networking.k8s.io/v1"}.get(kind, "v1")
        return {"apiVersion": api, "kind": kind,
                "metadata": {"name": name, "namespace": SYSTEM, "labels": labels.copy()}, **kwargs}

    # Runtime values replace the template's containers list. The provider explicitly
    # extracts/merges the main container's securityContext after that list merge.
    template = {"spec": {"replicas": 1, "template": {"spec": {
        "nodeSelector": {"kubernetes.io/hostname": WORKER},
        "automountServiceAccountToken": False,
        "restartPolicy": "Never",
        "securityContext": {"runAsNonRoot": True, "runAsUser": 10001,
                            "runAsGroup": 10001, "fsGroup": 10001},
        "containers": [{"name": "sandbox", "securityContext": {
            "runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
            "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}],
    }}}}
    config = f'''[server]
host = "0.0.0.0"
port = 80
api_key = ""

[log]
level = "WARNING"

[runtime]
type = "kubernetes"
execd_image = "{EXECD_IMAGE}"

[kubernetes]
kubeconfig_path = ""
namespace = "{WORKLOADS}"
informer_resync_seconds = 300
informer_watch_timeout_seconds = 60
workload_provider = "batchsandbox"
batchsandbox_template_file = "/etc/opensandbox/runtime-template.yaml"

[egress]
image = "docker.io/opensandbox/egress:release-1.3.1"
mode = "dns+nft"
'''
    if runtime == "gvisor":
        config += '''
[secure_runtime]
type = "gvisor"
docker_runtime = "runsc"
k8s_runtime_class = "gvisor"
'''
    yield resource("ConfigMap", data={"config.toml": config,
                                      "runtime-template.yaml": yaml.safe_dump(template, sort_keys=False)})
    yield resource("NetworkPolicy", spec={"podSelector": {"matchLabels": {"app": name}},
        "policyTypes": ["Ingress"], "ingress": [{"from": [{"podSelector": {
            "matchLabels": {"app": "ail-compare"}}}], "ports": [{"port": 80, "protocol": "TCP"}]}]})
    yield resource("Service", spec={"selector": {"app": name}, "ports": [
        {"name": "http", "port": 80, "targetPort": "http"}]})
    yield resource("Deployment", spec={"replicas": 1, "strategy": {"type": "Recreate"},
        "selector": {"matchLabels": {"app": name}}, "template": {
            "metadata": {"labels": labels.copy()}, "spec": {
                "serviceAccountName": "opensandbox-server",
                "nodeSelector": {"kubernetes.io/hostname": SERVER_WORKER},
                "terminationGracePeriodSeconds": 6,
                "containers": [{"name": "server", "image": SERVER_IMAGE,
                    "imagePullPolicy": "IfNotPresent",
                    "args": ["--config", "/etc/opensandbox/config.toml"],
                    "env": [{"name": "SANDBOX_CONFIG_PATH", "value": "/etc/opensandbox/config.toml"},
                        {"name": "OPENSANDBOX_SERVER_API_KEY", "valueFrom": {"secretKeyRef": {
                            "name": "opensandbox-api-key", "key": "api-key"}}}],
                    "ports": [{"name": "http", "containerPort": 80}],
                    "resources": {"requests": {"cpu": "100m", "memory": "256Mi"},
                                  "limits": {"cpu": "1", "memory": "1Gi"}},
                    "volumeMounts": [{"name": "config", "mountPath": "/etc/opensandbox", "readOnly": True}],
                    "readinessProbe": {"httpGet": {"path": "/health", "port": "http"},
                                       "periodSeconds": 2, "timeoutSeconds": 3}}],
                "volumes": [{"name": "config", "configMap": {"name": name}}],
            }}})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", choices=("runc", "gvisor"))
    parser.add_argument("--run", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    docs = list(resources(args.runtime, args.run))
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": docs}) if args.json
          else yaml.safe_dump_all(docs, sort_keys=False), end="\n")
