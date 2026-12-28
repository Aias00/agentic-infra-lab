"""Adapt the Local manifests to an existing Kind cluster with HiRoute or a dedicated upstream."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / ".out/kind/model.json"
BASE_URL = "http://hiroute-gateway.hiroute-validation.svc.cluster.local:8317/v1"
RELEASE = "components/release-demo/manifests.yaml"


@dataclass(frozen=True)
class Route:
    model: str
    base_url: str = BASE_URL

    def __post_init__(self):
        if (not self.model or self.model in ("qwen3-4b", "image-edit") or "*" in self.model
                or any(c.isspace() for c in self.model)):
            raise SystemExit("Select an exact external model ID.")
        url = urlsplit(self.base_url)
        if self.base_url != BASE_URL and (url.scheme != "https" or not url.hostname or url.username is not None
                                          or url.query or url.fragment or any(c.isspace() for c in self.base_url)):
            raise SystemExit("External baseURL requires HTTPS without credentials, query or fragment.")

    @property
    def secret(self) -> str:
        # An endpoint change must never forward another provider's credential.
        if self.base_url == BASE_URL:
            return "hiroute-api"
        return "ail-model-" + hashlib.sha256(self.base_url.encode()).hexdigest()[:12]


DIRECT_SECRET = "ail-hiroute-direct"


def route() -> Route | None:
    """None means the two applications use their dedicated HiRoute Secret."""
    mode = os.environ.get("AIL_MODEL_GATEWAY", "agentgateway")
    if mode == "hiroute":
        return None
    if mode != "agentgateway":
        raise SystemExit("Unknown AIL_MODEL_GATEWAY")
    # Explicit AIL_MODEL selects the in-cluster HiRoute path even with a local override.
    if "AIL_MODEL" in os.environ or not CONFIG.exists():
        return Route(os.environ.get("AIL_MODEL", "").strip())
    config = json.loads(CONFIG.read_text())
    if set(config) != {"model", "baseURL"} or not all(isinstance(v, str) for v in config.values()):
        raise SystemExit("model.json must contain only model and baseURL strings.")
    return Route(config["model"], config["baseURL"].rstrip("/"))


CLIENTS = ("opensandbox-mcp", "demo-app", "release-console")
MODEL_CLIENTS = ("demo-app", "release-console")


def kueue_queue(backend: str) -> str:
    queue = os.environ.get("AIL_KUEUE_QUEUE", "")
    if queue and (backend != "agent-sandbox" or len(queue) > 63
                  or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", queue)):
        raise SystemExit("AIL_KUEUE_QUEUE requires agent-sandbox and a valid LocalQueue name")
    wait = os.environ.get("AIL_KUEUE_WAIT_SECONDS") or "600"
    if not wait.isdecimal() or not 1 <= int(wait) <= 3600:
        raise SystemExit("AIL_KUEUE_WAIT_SECONDS must be between 1 and 3600")
    return queue


def sandbox_workload() -> str:
    queue = kueue_queue(os.environ.get("AIL_SANDBOX_BACKEND", "opensandbox"))
    docs = list(yaml.safe_load_all((ROOT / "components/agent-sandbox/workload.yaml").read_text()))
    if queue:
        template, pool = deepcopy(docs)
        template["metadata"]["name"] = pool["metadata"]["name"] = "ail-kueue"
        template["spec"]["podTemplate"]["metadata"]["labels"]["kueue.x-k8s.io/queue-name"] = queue
        pool["spec"]["sandboxTemplateRef"]["name"] = "ail-kueue"
        docs.extend([template, pool])
    return yaml.safe_dump_all(docs, sort_keys=False)


def configure_sandbox(pod: dict, name: str, backend: str) -> None:
    queue = kueue_queue(backend)
    container = pod["containers"][0]
    if backend == "agent-sandbox":
        pod["automountServiceAccountToken"] = True
        pod["serviceAccountName"] = "ail-claim-reader" if name == "opensandbox-mcp" else "ail-claims"
        container["image"] = "docker.io/library/ail-demo:agent-sandbox"
        container["env"] = [e for e in container["env"] if e["name"] not in
                            {"AIL_OPENSANDBOX_API_KEY", "OPEN_SANDBOX_API_KEY"}]
        if name == "opensandbox-mcp":
            container["command"] = ["python", "-m", "ail_demo.k8s_mcp"]
            container.pop("args")
    elif backend == "opensandbox":
        # Both serviceAccount and serviceAccountName persist after server-side apply
        # if the field is simply omitted when switching back.
        pod["serviceAccountName"] = "default"
    else:
        raise SystemExit("Unknown AIL_SANDBOX_BACKEND")
    container["env"].append({"name": "AIL_SANDBOX_BACKEND", "value": backend})
    if name in MODEL_CLIENTS:
        container["env"].extend([
            {"name": "AIL_KUEUE_QUEUE", "value": queue},
            {"name": "AIL_KUEUE_WAIT_SECONDS", "value": os.environ.get("AIL_KUEUE_WAIT_SECONDS") or "600"},
        ])


def configure_model(pod: dict, selected: Route | None) -> None:
    app = pod["containers"][0]
    if selected is not None:
        app["env"].extend([{"name": "AIL_MODEL_GATEWAY", "value": "agentgateway"},
                           {"name": "AIL_MODEL", "value": selected.model}])
        return
    app["env"].extend([{"name": "AIL_MODEL_GATEWAY", "value": "hiroute"},
                       {"name": "AIL_MODEL", "valueFrom": {"secretKeyRef": {"name": DIRECT_SECRET, "key": "model"}}}])
    app.setdefault("volumeMounts", []).append({
        "name": "hiroute", "mountPath": "/var/run/ail-hiroute", "readOnly": True})
    pod.setdefault("volumes", []).append({"name": "hiroute", "secret": {"secretName": DIRECT_SECRET}})


def configure_harness(pod: dict, backend: str) -> None:
    harness = os.environ.get("AIL_HARNESS", "deepseek")
    if harness not in ("pi", "deepseek"):
        raise SystemExit("Unknown AIL_HARNESS")
    app = pod["containers"][0]
    app["env"].append({"name": "AIL_HARNESS", "value": harness})
    if harness == "pi":
        app["image"] = f"docker.io/library/ail-demo:pi-{backend}"


def render(path: str, selected: Route | None, *, keep_checkout: bool = False) -> str:
    """Keep the MCP and egress listeners with either model path."""
    backend = os.environ.get("AIL_SANDBOX_BACKEND", "opensandbox")
    docs = []
    if path == "profiles/local/manifests/gateway.yaml":
        docs.append(yaml.safe_load(Path(__file__).with_name("kind-gateway-policy.yaml").read_text()))
    for obj in yaml.safe_load_all((ROOT / path).read_text()):
        if not obj:
            continue
        kind, name = obj["kind"], obj["metadata"]["name"]
        if kind == "AgentgatewayModel" and name == "qwen3-4b":
            if selected is None:
                continue
            obj["metadata"]["name"] = "lab-model"
            obj["spec"].update(match={"model": selected.model}, baseURL=selected.base_url,
                               policies={"auth": {"secretRef": {"name": selected.secret}}})
        if kind == "Deployment":
            if keep_checkout and name == "checkout":
                continue
            pod = obj["spec"]["template"]["spec"]
            # The Kind entry point imports the image on all workers. cp-0 is a K3s-only label.
            if pod.get("nodeSelector") == {"agentic-infra-lab/node": "cp-0"}:
                del pod["nodeSelector"]
            if name in CLIENTS:
                configure_sandbox(pod, name, backend)
            if name in MODEL_CLIENTS:
                configure_model(pod, selected)
                configure_harness(pod, backend)
                if revision := os.environ.get("AIL_CLIENT_REVISION"):
                    metadata = obj["spec"]["template"]["metadata"]
                    metadata.setdefault("annotations", {})["agentic-infra-lab/client-revision"] = revision
        docs.append(obj)
    return yaml.safe_dump_all(docs, sort_keys=False)


if __name__ == "__main__":
    if sys.argv[1:] == ["sandbox-workload"]:
        print(sandbox_workload(), end="")
        sys.exit(0)
    selected = route()
    if sys.argv[1:] == ["secret-name"]:
        print(selected.secret if selected else DIRECT_SECRET)
        sys.exit(0)
    paths = ["profiles/local/manifests/gateway.yaml", "components/demo/manifests/demo-app.yaml", RELEASE]
    if sys.argv[1:] == ["release"]:
        paths = [RELEASE]
    if sys.argv[1:] in (["switch"], ["model"], ["harness"]):
        targets = CLIENTS if sys.argv[1] == "switch" else MODEL_CLIENTS
        for path in paths[1:]:
            for doc in yaml.safe_load_all(render(path, selected)):
                if doc["kind"] == "Deployment" and doc["metadata"]["name"] in targets:
                    print("---")
                    print(yaml.safe_dump(doc, sort_keys=False), end="")
        sys.exit(0)
    for path in paths:
        print("---")
        print(render(path, selected, keep_checkout=os.environ.get("KEEP_CHECKOUT") == "1"), end="")
