"""Ephemeral Higress data plane. No controller, IngressClass, admin listener or API token."""
import hashlib
import json
from pathlib import Path
import subprocess
import time

IMAGE = "higress-registry.cn-hangzhou.cr.aliyuncs.com/higress/gateway:2.2.8"
PLUGINS = {
    "key-auth": ("2.0.1", "1492a8cc5ea1220ae84e064dfa0bdfa6fe1722654724f17243ec5ca0e4bfe1c3"),
    "mcp-server": ("2.0.3", "7fd30274ecd5d52b5f3ec831368425b299a752f0565f4e8563f27cb82f07c687"),
}
TYPE = "type.googleapis.com/envoy.extensions.filters."


def plugins():
    directory = Path(__file__).resolve().parents[2] / ".out/higress/refs"
    directory.mkdir(parents=True, exist_ok=True)
    for plugin, (version, digest) in PLUGINS.items():
        path = directory / (plugin + ".wasm")
        if not path.exists():
            ref = f"higress-registry.cn-hangzhou.cr.aliyuncs.com/plugins/{plugin}@sha256:{digest}"
            data = subprocess.check_output(["crane", "blob", ref], timeout=150)
            if hashlib.sha256(data).hexdigest() != digest:
                raise RuntimeError(f"{plugin} {version} digest mismatch")
            path.write_bytes(data)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"{plugin} {version} digest mismatch")
        yield path


def wasm(name, group, config):
    return {"name": "envoy.filters.http.wasm", "typed_config": {
        "@type": TYPE + "http.wasm.v3.Wasm", "config": {
            "name": name, "root_id": "",
            "configuration": {"@type": "type.googleapis.com/google.protobuf.StringValue",
                              "value": json.dumps(config)},
            "vm_config": {"vm_id": group + "-" + name, "runtime": "envoy.wasm.runtime.v8",
                          "code": {"local": {"filename": f"/plugins/{name}.wasm"}}}}}}


def address(host, port):
    return {"socket_address": {"address": host, "port_value": port}}


def config(name, grants, native):
    listeners, clusters = [], []
    for group, ns, port, path, roles, names in [
        ("photo", "demo", 18081, "/mcp", ["PHOTO_AGENT", "PHOTO_OPERATOR"],
         ["sandbox_command_run", "image_edit_image"]),
        ("release", "release-demo", 18082, "/release/mcp", ["READER_AGENT"],
         ["deployment", "pods", "events", "endpoints"]),
    ]:
        host = f"{name}.{ns}.svc.cluster.local"
        cluster = "outbound|18081||" + host
        clusters.append({"name": cluster, "connect_timeout": "5s", "type": "STRICT_DNS",
                         "dns_lookup_family": "V4_ONLY", "load_assignment": {"cluster_name": cluster,
                         "endpoints": [{"lb_endpoints": [{"endpoint": {"address": address(host, 18081)}}]}]}})
        auth = {"global_auth": True, "in_query": False, "in_header": True, "keys": ["authorization"],
                "consumers": [{"name": key.lower(), "credential": "Bearer " + grants[key]} for key in roles]}
        filters = [wasm("key-auth", group, auth)]
        if native:
            filters.append(wasm("mcp-server", group, {"server": {
                "name": "ail-higress-" + group, "type": "mcp-proxy", "transport": "http", "protocolStrategy": "legacy",
                "passthroughAuthHeader": True, "mcpServerURL": f"http://{host}:18081{path}",
                "timeout": 30000}, "allowTools": names}))
        filters.append({"name": "envoy.filters.http.router", "typed_config": {"@type": TYPE + "http.router.v3.Router"}})
        manager = {"@type": TYPE + "network.http_connection_manager.v3.HttpConnectionManager",
                   "stat_prefix": group, "http_filters": filters,
                   "route_config": {"name": group, "virtual_hosts": [{"name": group, "domains": ["*"],
                                    "routes": [{"name": group, "match": {"path": path},
                                                "route": {"cluster": cluster, "timeout": "150s"}}]}]},
                   "access_log": [{"name": "envoy.access_loggers.stdout", "typed_config": {
                       "@type": "type.googleapis.com/envoy.extensions.access_loggers.stream.v3.StdoutAccessLog",
                       "log_format": {"text_format_source": {"inline_string": group + " %REQ(:METHOD)% %RESPONSE_CODE% %DURATION%ms\\n"}}}}]}
        listeners.append({"name": group, "address": address("0.0.0.0", port),
                          "filter_chains": [{"filters": [{"name": "envoy.filters.network.http_connection_manager",
                                                         "typed_config": manager}]}]})
    return {"static_resources": {"listeners": listeners, "clusters": clusters}}


def resources(name, grants, resource, native):
    ns, gateway = "inference", name + "-hg"
    label = {"app": gateway}
    ports = [{"name": "photo", "port": 18081}, {"name": "release", "port": 18082}]
    yield resource("Secret", ns, gateway, stringData={"bootstrap.json": json.dumps(config(name, grants, native))})
    yield resource("NetworkPolicy", ns, gateway, spec={
        "podSelector": {"matchLabels": label}, "policyTypes": ["Ingress", "Egress"],
        "ingress": [{"from": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "demo"}},
                               "podSelector": {"matchLabels": {"app": name}}}],
                     "ports": [{"port": p["port"]} for p in ports]}],
        "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                             "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                    "ports": [{"port": 53, "protocol": proto} for proto in ("TCP", "UDP")]},
                   {"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": target}},
                            "podSelector": {"matchLabels": {"app": name}}} for target in ("demo", "release-demo")],
                    "ports": [{"port": 18081}]}]})
    yield resource("Service", ns, gateway, spec={"selector": label, "ports": ports})
    policy = {"runAsNonRoot": True, "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    pod = resource("Pod", ns, gateway, spec={
        "restartPolicy": "Never", "activeDeadlineSeconds": 1200, "terminationGracePeriodSeconds": 3,
        "nodeSelector": {"kubernetes.io/hostname": "hiroute-k8s-worker"}, "automountServiceAccountToken": False,
        "securityContext": {"fsGroup": 10001},
        "volumes": [{"name": "plugins", "emptyDir": {"sizeLimit": "64Mi"}},
                    {"name": "bootstrap", "secret": {"secretName": gateway}}],
        "initContainers": [{"name": "stage", "image": "docker.io/library/ail-demo:dev", "imagePullPolicy": "Never",
                            "securityContext": dict(policy, runAsUser=10001), "command": ["sh", "-ec",
                            "until [ -f /plugins/ready ]; do sleep 1; done"],
                            "volumeMounts": [{"name": "plugins", "mountPath": "/plugins"}]}],
        "containers": [{"name": "higress", "image": IMAGE, "imagePullPolicy": "IfNotPresent",
                        "command": ["/usr/local/bin/envoy", "-c", "/cfg/bootstrap.json", "--concurrency", "2",
                                    "--disable-hot-restart", "--log-level", "warning"],
                        "securityContext": dict(policy, runAsUser=1337),
                        "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                                      "limits": {"memory": "1Gi"}},
                        "volumeMounts": [{"name": "plugins", "mountPath": "/plugins", "readOnly": True},
                                         {"name": "bootstrap", "mountPath": "/cfg", "readOnly": True}],
                        "readinessProbe": {"tcpSocket": {"port": 18081}, "periodSeconds": 2}}]})
    pod["metadata"]["labels"].update(label)
    yield pod


def stage(name, files, kubectl):
    pod = name + "-hg"
    for _ in range(45):
        if kubectl("-n", "inference", "get", "pod", pod, "-o",
                   "jsonpath={.status.initContainerStatuses[0].state.running.startedAt}"):
            break
        time.sleep(1)
    else:
        raise RuntimeError("Higress plugin staging did not start")
    cmd = ["kubectl", "-n", "inference", "exec", "-i", pod, "-c", "stage", "--"]
    for path in files:
        # Copy only the verified modules. No model or upstream credentials in the archive.
        with path.open("rb") as data:
            subprocess.run(cmd + ["sh", "-ec", f"cat >/plugins/{path.name}; chmod 444 /plugins/{path.name}"],
                           stdin=data, check=True, timeout=45)
    subprocess.run(cmd + ["touch", "/plugins/ready"], check=True)
    kubectl("-n", "inference", "wait", "--for=condition=Ready", "pod/" + pod, "--timeout=40s")
