"""Scoped A/E or A/D/E test on the Kind lab. Create-only fixtures and per-run bearer keys."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
RUN = secrets.token_hex(6)
NAME = "ail-mcp-ab-" + RUN[:6]
LABEL = {"app": NAME}
IMAGE = "docker.io/library/ail-demo:dev"


def kubectl(*args, data=None, sensitive=False):
    proc = subprocess.run(["kubectl", "--request-timeout=45s", *args], text=True,
                          capture_output=True, input=data)
    if proc.returncode:
        raise RuntimeError("kubectl failed" if sensitive else proc.stderr[:350])
    return proc.stdout.strip()


def resource(kind, namespace, name=NAME, **kwargs):
    api = {"HTTPRoute": "gateway.networking.k8s.io/v1",
           "NetworkPolicy": "networking.k8s.io/v1", "AgentgatewayBackend": "agentgateway.dev/v1alpha1",
           "AgentgatewayPolicy": "agentgateway.dev/v1alpha1"}.get(kind, "v1")
    return dict(apiVersion=api, kind=kind, metadata={"namespace": namespace, "name": name,
                "labels": {**LABEL, "ail.run": RUN}}, **kwargs)


def deploy(stack, obj):
    name = kubectl("create", "-f", "-", "-o", "name", data=json.dumps(obj), sensitive=obj["kind"] == "Secret")
    namespace = obj["metadata"]["namespace"]

    def remove():
        # Do not remove anything created by another run.
        label = kubectl("-n", namespace, "get", name, "--ignore-not-found", "-o",
                        r"jsonpath={.metadata.labels.ail\.run}")
        if label == RUN:
            kubectl("-n", namespace, "delete", name, "--wait=false", "--ignore-not-found")
    stack.callback(remove)


def fixture(ns, grants, args):
    reader = ns == "release-demo"
    files = ["servers.py"] if reader else ["servers.py", "client.py", "measure.py"]
    yield resource("ConfigMap", ns, data={f: (HERE / f).read_text() for f in files})
    yield resource("Secret", ns, stringData={"READER_AGENT": grants["READER_AGENT"]} if reader else grants)
    peers = [
        {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "demo"}},
         "podSelector": {"matchLabels": LABEL}},
        {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "inference"}},
         "podSelector": {"matchLabels": {"gateway.networking.k8s.io/gateway-name": "inference-gateway"}}}]
    if args.higress:
        peers.append({"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "inference"}},
                      "podSelector": {"matchLabels": {"app": NAME + "-hg"}}})
    yield resource("NetworkPolicy", ns, spec={"podSelector": {"matchLabels": LABEL}, "policyTypes": ["Ingress"],
                 "ingress": [{"from": peers, "ports": [{"port": 18081}]}]})
    yield resource("Service", ns, spec={"selector": LABEL, "ports": [{"name": "http", "port": 18081}]})
    spec = {"restartPolicy": "Never", "activeDeadlineSeconds": 1200, "terminationGracePeriodSeconds": 6,
            "automountServiceAccountToken": reader, "nodeSelector": {"kubernetes.io/hostname": "hiroute-k8s-worker2"},
            "volumes": [{"name": "source", "configMap": {"name": NAME}}]}
    container = {"name": "lab", "image": IMAGE, "imagePullPolicy": "Never",
                 "command": ["python", "-B", "-u", "/bench/" + ("servers.py" if reader else "client.py")],
                 "envFrom": [{"secretRef": {"name": NAME}}],
                 "env": [{"name": "PYTHONPATH", "value": "/app"}],
                 "volumeMounts": [{"name": "source", "mountPath": "/bench", "readOnly": True}],
                 "securityContext": {"runAsUser": 10001, "runAsNonRoot": True, "allowPrivilegeEscalation": False,
                                     "capabilities": {"drop": ["ALL"]}},
                 "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                               "limits": {"memory": "384Mi" if reader else "1536Mi"}},
                 "readinessProbe": {"tcpSocket": {"port": 18081}, "periodSeconds": 2}}
    if reader:
        spec["serviceAccountName"] = "release-reader"
    else:
        spec["volumes"].append({"name": "work", "emptyDir": {"sizeLimit": "256Mi"}})
        container["volumeMounts"].append({"name": "work", "mountPath": "/data"})
        values = {"AB_NAME": NAME, "AIL_WARM": "off", "AIL_IMAGE_BACKEND": "stub", "AIL_SANDBOX_BACKEND": "opensandbox",
                  "RPC_ROUNDS": str(args.rpc), "AGENT_ROUNDS": str(args.demos)}
        if args.higress:
            values["HIGRESS_MODE"] = args.higress
        container["env"].extend({"name": k, "value": v} for k, v in values.items())
        container["env"].append({"name": "AIL_OPENSANDBOX_API_KEY",
                        "valueFrom": {"secretKeyRef": {"name": "demo-app", "key": "opensandbox-api-key"}}})
        if args.demos:
            spec["volumes"].append({"name": "model", "secret": {"secretName": "ail-hiroute-direct"}})
            container["volumeMounts"].append({"name": "model", "mountPath": "/var/run/ail-hiroute", "readOnly": True})
            container["env"].extend([{"name": "AIL_MODEL_GATEWAY", "value": "hiroute"},
                                     {"name": "AIL_MODEL", "valueFrom": {
                                         "secretKeyRef": {"name": "ail-hiroute-direct", "key": "model"}}}])
    spec["containers"] = [container]
    yield resource("Pod", ns, spec=spec)


def routes(grants):
    keys = {role: json.dumps({"key": grants["AB_" + role.upper()], "metadata": {"role": role}})
            for role in ("agent", "operator")}
    yield resource("Secret", "inference", stringData=keys)
    for group, ns, path, grant in (("photo", "demo", "/mcp", "PHOTO_AGENT"),
                                   ("release", "release-demo", "/release/mcp", "READER_AGENT")):
        name = NAME + "-" + group
        yield resource("Secret", "inference", name, stringData={"Authorization": "Bearer " + grants[grant]})
        target = {"host": f"{NAME}.{ns}.svc.cluster.local", "port": 18081, "protocol": "StreamableHTTP",
                  "path": path, "policies": {"auth": {"secretRef": {"name": name}}}}
        yield resource("AgentgatewayBackend", "inference", name,
                       spec={"mcp": {"targets": [{"name": group, "static": target}]}})
        backend = {"group": "agentgateway.dev", "kind": "AgentgatewayBackend", "name": name}
        rule = ('(apiKey.role == "agent" && mcp.tool.name in ["sandbox_command_run","image_edit_image"]) || '
                '(apiKey.role == "operator" && mcp.tool.name == "sandbox_command_run")' if group == "photo" else
                'apiKey.role == "agent" && mcp.tool.name in ["deployment","pods","events","endpoints"]')
        yield resource("AgentgatewayPolicy", "inference", name + "-authz", spec={"targetRefs": [backend],
              "backend": {"mcp": {"authorization": {"action": "Allow", "policy": {"matchExpressions": [rule]}}}}})
        yield resource("AgentgatewayPolicy", "inference", name + "-authn", spec={
            "targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": name}],
            "traffic": {"apiKeyAuthentication": {"mode": "Strict", "secretRef": {"name": NAME}}}})
        yield resource("HTTPRoute", "inference", name, spec={
            "parentRefs": [{"name": "inference-gateway", "sectionName": "default"}],
            "rules": [{"matches": [{"path": {"type": "Exact", "value": "/" + NAME + path}}],
                       "backendRefs": [backend]}]})


def run(args):
    with tempfile.NamedTemporaryFile() as config, ExitStack() as stack:
        os.environ.update(KUBECONFIG=config.name, DOCKER_CONTEXT="colima-hiroute-k8s", KIND_EXPERIMENTAL_PROVIDER="docker")
        subprocess.run(["kind", "get", "kubeconfig", "--name", "hiroute-k8s"], stdout=config, check=True)
        config.flush()
        if kubectl("config", "current-context") != "kind-hiroute-k8s":
            raise RuntimeError("unexpected context")
        grants = {name: secrets.token_urlsafe(32) for name in
                  ("AB_AGENT", "AB_OPERATOR", "PHOTO_AGENT", "PHOTO_OPERATOR", "READER_AGENT")}
        if args.higress:
            import higress
            files = list(higress.plugins())
        for ns in ["release-demo", "demo"]:
            for obj in fixture(ns, grants, args):
                deploy(stack, obj)
            kubectl("-n", ns, "wait", "--for=condition=Ready", "pod/" + NAME, "--timeout=40s")
        for obj in routes(grants):
            deploy(stack, obj)
        if args.higress:
            for obj in higress.resources(NAME, grants, resource, args.higress == "native"):
                deploy(stack, obj)
            higress.stage(NAME, files, kubectl)
        time.sleep(4)
        kubectl("-n", "demo", "exec", NAME, "--", "touch", "/tmp/mcp-start")
        count = 0
        while True:
            status = kubectl("-n", "demo", "get", "pod", NAME, "-o", "jsonpath={.status.phase}")
            lines = [s[7:] for s in kubectl("-n", "demo", "logs", NAME).splitlines() if s.startswith("RESULT ")]
            for line in lines[count:]:
                print(line, flush=True)
            count = len(lines)
            if status in ("Succeeded", "Failed"):
                if status == "Failed":
                    raise SystemExit("Experiment failed. See the last result row.")
                if count >= 1 + (6 if args.higress else 4) * (1 + args.rpc + args.demos):
                    return
                raise SystemExit("Incomplete result count")
            time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--higress", choices=("native", "pass"), help="Add Higress with MCP proxy or HTTP forwarding")
    parser.add_argument("--rpc", type=int, default=20, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--demos", type=int, default=0, choices=range(0, 6), metavar="0..5",
                        help="Explicitly opt into paid-capable model calls for both demos, per arm.")
    run(parser.parse_args())
