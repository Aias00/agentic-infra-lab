"""Render the temporary fixture and prepare its Linux ARM64 client on the host."""
from copy import deepcopy
import hashlib
import ipaddress
from pathlib import Path
import shutil
import subprocess
import sys

import yaml


def open_server(runtime, run, worker, server_worker, version):
    name = f"ail-runtime-{runtime}"
    system = "opensandbox-system"
    server_image = f"docker.io/opensandbox/server:{version}"
    execd_image = f"docker.io/opensandbox/execd:{version}"
    labels = {"app": name, "ail.runtime": runtime, "ail.run": run}

    def resource(kind, **kwargs):
        api = {"Deployment": "apps/v1", "NetworkPolicy": "networking.k8s.io/v1"}.get(kind, "v1")
        return {"apiVersion": api, "kind": kind,
                "metadata": {"name": name, "namespace": system, "labels": labels.copy()}, **kwargs}

    # OpenSandbox merges this security context into its generated sandbox container.
    template = {"spec": {"replicas": 1, "template": {"spec": {
        "nodeSelector": {"kubernetes.io/hostname": worker},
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
execd_image = "{execd_image}"

[kubernetes]
kubeconfig_path = ""
namespace = "opensandbox"
informer_resync_seconds = 300
informer_watch_timeout_seconds = 60
workload_provider = "batchsandbox"
batchsandbox_template_file = "/etc/opensandbox/runtime-template.yaml"

[egress]
image = "docker.io/opensandbox/egress:{version}"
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
                "nodeSelector": {"kubernetes.io/hostname": server_worker},
                "terminationGracePeriodSeconds": 6,
                "containers": [{"name": "server", "image": server_image,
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


def render(address, run, worker, server_worker, versions):
    """Create two runtime arms without editing any installed server or pool."""
    template = Path(__file__).with_name("fixture.yaml").read_text()
    text = template.replace("GATEWAY_IP", str(ipaddress.IPv4Address(address)))
    text = text.replace("SANDBOXD_VERSION", versions["evaluated"]["agent-sandbox"]["version"])
    *objects, sandbox, pool = yaml.safe_load_all(text)
    for runtime in ("runc", "gvisor"):
        name = "ail-" + runtime
        spec, warm = deepcopy(sandbox), deepcopy(pool)
        spec["metadata"]["name"] = warm["metadata"]["name"] = name
        warm["spec"]["sandboxTemplateRef"]["name"] = name
        if runtime == "runc":
            del spec["spec"]["podTemplate"]["spec"]["runtimeClassName"]
        objects.extend([spec, warm])
        objects.extend(open_server(runtime, run, worker, server_worker,
                                   versions["components"]["opensandbox"]["version"]))
    for obj in objects:
        obj["metadata"].setdefault("labels", {})["ail.run"] = run
    return objects


def prepare(out, address, run, worker, server_worker):
    versions = yaml.safe_load(Path("versions.yaml").read_text())
    config = versions["evaluated"]["agent-sandbox"]
    version = config["version"]
    pins = config["comparison"]
    objects = render(address, run, worker, server_worker, versions)
    (out / "fixture.yaml").write_text(yaml.safe_dump_all(objects))

    # Only verified files go into the client. The demo image stays unchanged.
    protoc = shutil.which("protoc")
    if not protoc:
        raise SystemExit("Install protoc 36.2 on the host")
    proto = out / "process.proto"
    url = f"https://raw.githubusercontent.com/kubernetes-sigs/agent-sandbox/{version}/packages/sandboxd/spec/process/v1"
    subprocess.run(["curl", "-fsSL", "--max-time", "60", f"{url}/process.proto", "-o", proto], check=True)
    if hashlib.sha256(proto.read_bytes()).hexdigest() != pins["process_proto_sha256"]:
        raise SystemExit("process.proto checksum mismatch")
    subprocess.run([protoc, "-I.", "-I" + str(Path(protoc).parent.parent / "include"),
                    "--python_out=.", "process.proto"], cwd=out, check=True)
    requirements = []
    for filename, digest in pins["wheels"].items():
        name, release, _ = filename.split("-", 2)
        requirements.append(f"{name}=={release} --hash=sha256:{digest}")
    (out / "requirements.txt").write_text("\n".join(requirements) + "\n")
    subprocess.run([sys.executable, "-m", "pip", "download", "--disable-pip-version-check", "-q",
                    "--no-deps", "--only-binary=:all:", "--platform", "manylinux2014_aarch64",
                    "--abi", "cp312", "--abi", "abi3", "--python-version", "312", "--require-hashes",
                    "-r", "requirements.txt"], cwd=out, check=True)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), *sys.argv[2:])
