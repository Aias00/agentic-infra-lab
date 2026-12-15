"""Render either relay or the live agent. Secrets are referenced, never rendered."""
from pathlib import Path
import re
import sys
import yaml

ROOT = Path(__file__).parent
TOOLS_ORIGIN = "http://hiroute-k8s-control-plane:32082"
INVOKE_ORIGIN = "http://ail-kagent-pi-control-plane:32083"


def secret(name, field):
    return {"secretKeyRef": {"name": name, "key": field}}


def relay(role):
    tools = role == "tools"
    name, ns = "pi-" + role, "demo" if tools else "kagent"
    image = "ail-demo:pi-opensandbox" if tools else "ail-substrate-bench:ab1"
    labels = {"app": name}
    meta = {"name": name, "namespace": ns}
    env = [{"name": "ROLE", "value": role}, {"name": "RELAY_KEY", "valueFrom": secret(name, "key")},
           {"name": "PYTHONPATH", "value": "/app"}]
    if tools:
        env.append({"name": "AIL_MCP_KEY_AGENT", "valueFrom": secret("demo-app", "mcp-agent")})
    yield {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta,
           "data": {"relay.py": (ROOT / "relay.py").read_text()}}
    container = {"name": name, "image": "docker.io/library/" + image, "imagePullPolicy": "Never",
                 "command": ["python3", "-B", "/relay/relay.py"], "env": env,
                 "readinessProbe": {"tcpSocket": {"port": 8181}, "periodSeconds": 2},
                 "securityContext": {"runAsUser": 10001, "allowPrivilegeEscalation": False,
                                     "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                 "volumeMounts": [{"name": "relay", "mountPath": "/relay", "readOnly": True}],
                 "resources": {"limits": {"memory": "160Mi", "cpu": "500m"}}}
    pod = {"containers": [container], "automountServiceAccountToken": False,
           "volumes": [{"name": "relay", "configMap": {"name": name}}]}
    yield {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta,
           "spec": {"replicas": 1, "selector": {"matchLabels": labels},
                    "template": {"metadata": {"labels": labels}, "spec": pod}}}
    yield {"apiVersion": "v1", "kind": "Service", "metadata": meta,
           "spec": {"type": "NodePort", "selector": labels,
                    "ports": [{"port": 8181, "targetPort": 8181, "nodePort": 32082 if tools else 32083}]}}


def managed(digest):
    if not re.fullmatch("sha256:[a-f0-9]{64}", digest):
        raise ValueError("Expected OCI manifest digest")
    _, harness, template, agent = yaml.safe_load_all((ROOT / "agent.yaml.in").read_text().replace("IMAGE_DIGEST", digest))
    for obj in (harness, template, agent):
        obj["metadata"]["name"] = "pi-release"
    harness["spec"]["env"].append({"name": "AIL_PI_TOOLS_URL", "value": TOOLS_ORIGIN})
    template["spec"]["description"] = "Diagnose checkout using live read-only Agentgateway tools"
    template["spec"]["systemPrompt"] = "Read checkout evidence. Never make changes."
    agent["spec"]["template"]["ref"]["name"] = "pi-release"
    agent["spec"]["harnessRef"]["name"] = "pi-release"
    agent["spec"]["egressPolicyRefs"] = [{"name": "pi-tools"}]
    yield {"apiVersion": agent["apiVersion"], "kind": "EgressPolicy",
           "metadata": {"name": "pi-tools", "namespace": "kagent"},
           "spec": {"destinations": [{"origin": TOOLS_ORIGIN, "authentication": {
               "header": "Authorization", "prefix": "Bearer ", **secret("pi-tools", "key")}}]}}
    yield harness
    yield template
    yield agent


if __name__ == "__main__":
    mode = sys.argv[1]
    assert mode in ("tools", "invoke", "agent")
    objects = managed(sys.argv[2]) if mode == "agent" else relay(mode)
    print(yaml.safe_dump_all(objects, sort_keys=False))
