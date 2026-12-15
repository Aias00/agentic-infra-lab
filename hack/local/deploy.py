#!/usr/bin/env python3
"""Apply the steps of profiles/local/profile.yaml to the cluster in the OrbStack machine.

The same step list `make virtual-test` renders (hack/virtual_test.py); this applies it:
CRD manifests and repository manifests with `kubectl apply --server-side`, charts with
`helm upgrade --install` at the versions pinned in versions.yaml. Idempotent.

Secrets that are deliberately not in the repository are generated here on first deploy
and left alone afterwards. Their values are never printed. The image provider's key is
read from the environment (IMAGE_API_KEY) when present; without it the Secret holds a
placeholder and the demo application uses its local stub.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "hack"))
from virtual_test import Fetcher, steps_for  # noqa: E402
import kind_hiroute  # noqa: E402

PROFILE = "local"


def log(msg: str) -> None:
    print(f"[local] {msg}", file=sys.stderr, flush=True)


class Cluster:
    def __init__(self, kubectl: str, *, shared: bool = False) -> None:
        self.apply_flags = [] if shared else ["--force-conflicts"]
        self.kubectl = kubectl

    def run(self, *args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run([self.kubectl, *args], input=stdin, text=True, capture_output=True)
        if check and proc.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args[:4])}...: {proc.stderr.strip()[-600:]}")
        return proc

    def apply(self, text: str) -> None:
        # CRDs first and established, so that custom resources in the same step apply.
        docs = [d for d in yaml.safe_load_all(text) if d]
        crds = [d for d in docs if d.get("kind") == "CustomResourceDefinition"]
        rest = [d for d in docs if d.get("kind") != "CustomResourceDefinition"]
        if crds:
            self.run("apply", "--server-side", *self.apply_flags, "-f", "-", stdin=yaml.safe_dump_all(crds))
            self.run("wait", "--for=condition=Established", "crd", "--all", "--timeout=60s")
        if rest:
            self.run("apply", "--server-side", *self.apply_flags, "-f", "-", stdin=yaml.safe_dump_all(rest))

    def secret_exists(self, namespace: str, name: str) -> bool:
        return self.run("-n", namespace, "get", "secret", name, check=False).returncode == 0

    def put_secret(self, namespace: str, name: str, data: dict[str, str], replace: bool = False) -> bool:
        """Create a Secret; an existing one is kept unless `replace`. True if written."""
        if not replace and self.secret_exists(namespace, name):
            return False
        doc = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
               "metadata": {"name": name, "namespace": namespace,
                            "labels": {"app.kubernetes.io/managed-by": "agentic-infra-lab"}},
               "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}
        self.run("apply", "-f", "-", stdin=json.dumps(doc))
        return True


def token() -> str:
    return secrets.token_urlsafe(32)


def api_key(entry: str) -> str:
    """The key of one entry (agent, operator) of inference/mcp-api-keys.

    An entry is a JSON object, as the gateway reads it (components/agentgateway/manifests/mcp.yaml):
    {"key": "...", "metadata": {"role": "agent"}}. A client of the gateway's /mcp presents the key
    as its bearer token, so the application's Secret gets the key alone and nothing else of the
    entry (owner decision 2026-12-10; the application read the whole object until then, config.py
    still accepts both).
    """
    document = json.loads(entry)
    if not isinstance(document, dict) or not isinstance(document.get("key"), str) or not document["key"]:
        raise ValueError("an entry is not an object with a key")
    return document["key"]


def ensure_secrets(cluster: Cluster, step_ids: set[str]) -> None:
    """The Secrets each step reads, created before it. Never printed."""
    made = []
    if "monitoring" in step_ids:
        made += [cluster.put_secret("monitoring", "grafana-admin", {"admin-user": "admin", "admin-password": token()})
                 and "monitoring/grafana-admin"]
    if "opensandbox" in step_ids:
        made += [cluster.put_secret("opensandbox-system", "opensandbox-api-key", {"api-key": token()})
                 and "opensandbox-system/opensandbox-api-key"]
    if "powercontext" in step_ids:
        made += [cluster.put_secret("powercontext", "powercontext", {"bearer-token": token()})
                 and "powercontext/powercontext"]
    if "mcp" in step_ids:
        keys = {role: json.dumps({"key": token(), "metadata": {"role": role}}) for role in ("agent", "operator")}
        made += [cluster.put_secret("inference", "mcp-api-keys", keys) and "inference/mcp-api-keys"]
    if "gateway" in step_ids:
        # The gateway's own Secret for the `image-edit` route gets the key only when the
        # route is what is used (AIL_IMAGE_BACKEND=gateway). Otherwise a placeholder, so
        # that the key sits in one place.
        key = os.environ.get("IMAGE_API_KEY", "")
        if key and os.environ.get("AIL_IMAGE_BACKEND") == "gateway":
            cluster.put_secret("inference", "external-image-api", {"Authorization": "Bearer " + key}, replace=True)
            log("secret inference/external-image-api set from IMAGE_API_KEY")
        else:
            # Written every time, not only when missing: a key left there by an earlier
            # deploy (or by a switch away from `gateway`) must not stay as a second copy.
            existed = cluster.secret_exists("inference", "external-image-api")
            cluster.put_secret("inference", "external-image-api", {"Authorization": "Bearer unset"}, replace=True)
            made += [not existed and "inference/external-image-api (placeholder)"]
    if "demo-app" in step_ids:
        # What the application needs from Secrets of other namespaces, copied on every
        # deploy so that it follows them.
        def read(namespace: str, name: str, key: str) -> str:
            doc = json.loads(cluster.run("-n", namespace, "get", "secret", name, "-o", "json").stdout)
            return base64.b64decode(doc["data"][key]).decode()

        key = os.environ.get("IMAGE_API_KEY", "")
        # Which backend runs (the same rule as the application's imaging.resolve_kind): with a
        # key and nothing configured, Alibaba Model Studio (`dashscope`), the provider the
        # owner chose; without a key, the stub.
        azure = {name: os.environ.get(env, "") for name, env in (
            ("azure-endpoint", "AZURE_IMAGE_ENDPOINT"), ("azure-deployment", "AZURE_IMAGE_DEPLOYMENT"),
            ("azure-key", "AZURE_IMAGE_KEY"))}
        has_azure = all(azure.values())
        for name, secret in (("IMAGE_API_KEY", key), ("AZURE_IMAGE_KEY", azure["azure-key"])):
            if not secret:
                continue
            # The keys belong in the git-ignored .env.local. If a tracked file holds one, stop
            # before it travels any further; the file is named, the key is not printed.
            held = subprocess.run(["git", "-C", str(ROOT), "grep", "-lIF", "-e", secret, "--", "."],
                                  capture_output=True, text=True).stdout.split()
            if held:
                sys.exit(f"{name} is in a tracked file: " + ", ".join(held) + ". Take it out, and revoke the key "
                         "if that file was ever committed.")
        # Which backend runs (the same rule as the application's imaging.resolve_kind):
        # nothing configured: Azure if its three settings are present, else Alibaba Model
        # Studio if its key is, else the stub. A backend without its credentials: the stub.
        wanted = os.environ.get("AIL_IMAGE_BACKEND", "")
        backend = wanted or ("azure" if has_azure else "dashscope" if key else "stub")
        if backend == "azure":
            backend = "azure" if has_azure else "stub"
        elif backend not in ("stub", "gateway") and not key:
            backend = "stub"
        try:
            mcp = {role: api_key(read("inference", "mcp-api-keys", role)) for role in ("agent", "operator")}
        except ValueError as exc:
            sys.exit(f"inference/mcp-api-keys: {exc}")
        data = {"mcp-agent": mcp["agent"],
                "mcp-operator": mcp["operator"],
                # OpenSandbox's key is the entry itself: copied as it is.
                "opensandbox-api-key": read("opensandbox-system", "opensandbox-api-key", "api-key"),
                "image-backend": backend,
                "image-model": os.environ.get("AIL_IMAGE_MODEL", ""),
                "image-base-url": os.environ.get("AIL_IMAGE_BASE_URL", ""),
                "warm": os.environ.get("AIL_WARM", ""),
                "image-pixels": os.environ.get("AIL_IMAGE_PIXELS", ""),
                "vision-model": os.environ.get("AIL_ZHIPU_VISION_MODEL", "")}
        fallback_mode = os.environ.get("AIL_IMAGE_FALLBACK") or "on"
        fallback = backend == "azure" and bool(key) and fallback_mode == "on"
        data["image-fallback"] = fallback_mode
        data["azure-quality"] = os.environ.get("AIL_AZURE_IMAGE_QUALITY", "")
        race = max(1, min(int(os.environ.get("AIL_AZURE_RACE") or 1), 6))
        data["azure-race"] = str(race)
        # Deliberate and temporary (owner decision, 2026-11-29): the providers' keys sit in
        # the application's Secret, not at the gateway. docs/design.md, section 10.
        # Only what the chosen backend needs goes in.
        if backend == "azure":
            data.update(azure)
        if key and (fallback or backend not in ("stub", "gateway", "azure")):
            data["image-api-key"] = key
        before = (json.loads(cluster.run("-n", "demo", "get", "secret", "demo-app", "-o", "json").stdout).get("data", {})
                  if cluster.secret_exists("demo", "demo-app") else None)
        cluster.put_secret("demo", "demo-app", data, replace=True)
        after = json.loads(cluster.run("-n", "demo", "get", "secret", "demo-app", "-o", "json").stdout).get("data", {})
        if before is not None and before != after:
            # The application reads these settings when it starts. Without a restart a changed
            # provider or key would not take effect (found 2026-11-29: it did not).
            if cluster.run("-n", "demo", "rollout", "restart", "deployment/demo-app", check=False).returncode == 0:
                log("the demo application's settings changed: it is being restarted")
        if wanted and backend == "stub" and wanted != "stub":
            log(f"AIL_IMAGE_BACKEND={wanted} but its credentials are missing: the stub runs instead")
        note = {"stub": " (no paid API is called)",
                "azure": f" (Azure, deployment {azure['azure-deployment']}, a REAL provider: it edits the photo; every job "
                         f"is {race} billed call{'s, sent at once, the first picture used' if race > 1 else ''}" + ("; if it refuses or fails, Alibaba Model Studio edits instead, billed "
                                                 "to that key)" if fallback else "; no second provider)"),
                "dashscope": " (Alibaba Model Studio, a REAL provider: it edits the photo; every job is one billed call)",
                "zhipu": " (REAL provider, every job is billed. A RE-IMAGINING, not an edit: a new picture drawn "
                         "from a description of the photo)"}
        log(f"image backend of the demo application: {backend}"
            + note.get(backend, " (REAL provider: every job is one billed call)"))
    for name in filter(None, made):
        log(f"secret created: {name}")


def node_has_image(machine: str, image: str) -> bool:
    proc = subprocess.run(["orb", "run", "-m", machine, "-u", "root", "k3s", "ctr", "-n", "k8s.io", "images", "ls", "-q"],
                          capture_output=True, text=True)
    return any(line.strip().endswith(image) for line in proc.stdout.splitlines())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", choices=["bootstrap", "deploy"], required=True)
    parser.add_argument("--kubectl", required=True)
    parser.add_argument("--runtime", default="gvisor")
    parser.add_argument("--tracing", default="off", choices=["on", "off"])
    parser.add_argument("--machine", default=os.environ.get("AIL_MACHINE", "ail-local"))
    parser.add_argument("--skip", default=os.environ.get("AIL_SKIP_STEPS", ""),
                        help="comma-separated step ids to leave out (AIL_SKIP_STEPS)")
    parser.add_argument("--only", default="", help="comma-separated step ids; apply nothing else")
    parser.add_argument("--kind-hiroute", action="store_true", help="use the Kind entry point and HiRoute model route")
    args = parser.parse_args()

    versions = yaml.safe_load((ROOT / "versions.yaml").read_text())
    definition = yaml.safe_load((ROOT / "profiles" / PROFILE / "profile.yaml").read_text())
    fetcher = Fetcher(ROOT / ".out" / "virtual-test" / "cache")
    cluster = Cluster(args.kubectl, shared=args.kind_hiroute)
    skip = {s for s in args.skip.split(",") if s}
    only = {s for s in args.only.split(",") if s}

    if args.kind_hiroute:
        if cluster.run("config", "current-context").stdout.strip() != "kind-hiroute-k8s":
            raise RuntimeError("expected the project Kind kubeconfig for hiroute-k8s")
        # The runtime is installed and tested separately. No unpublished memory image.
        skip.update({"gvisor", "powercontext"})
        if args.target == "deploy":
            route = kind_hiroute.route()
            namespace, secret = ("inference", route.secret) if route else ("demo", kind_hiroute.DIRECT_SECRET)
            if not cluster.secret_exists(namespace, secret):
                raise RuntimeError(f"missing {namespace}/{secret} Secret with Authorization header")
    steps = [s for s in steps_for(definition, args.runtime, args.tracing) if s["target"] == args.target]
    if only:
        steps = [s for s in steps if s["id"] in only]
    known = {s["id"] for s in definition["steps"]}
    for name in (skip | only) - known:
        log(f"warning: no step named '{name}' in the {PROFILE} profile")

    # PowerContext has no published image. Its step applies only when the image was built
    # and imported into the node (hack/local/powercontext-image.sh); otherwise it is
    # skipped, loudly, and the demo runs without the memory close-out.
    for step in steps:
        if step["id"] == "powercontext" and "powercontext" not in skip:
            image = versions["components"]["powercontext"]["images_unpublished"][0]
            if not node_has_image(args.machine, image):
                log(f"SKIP powercontext: image {image} is not on the node (no published image; not built)")
                skip.add("powercontext")

    # The demo image is built from apps/demo and imported, never pulled.
    for step in steps:
        if not args.kind_hiroute and step["id"] == "demo-app" and "demo-app" not in skip:
            image = versions["components"]["demo-app"]["images_unpublished"][0]
            if not node_has_image(args.machine, image):
                raise RuntimeError(f"image {image} is not on the node; run hack/local/build-image.sh first")

    steps = [s for s in steps if s["id"] not in skip]
    ensure_secrets(cluster, {s["id"] for s in steps})

    for step in steps:
        sid, started = step["id"], time.time()
        if "crds" in step:
            entry = versions["crds"][step["crds"]]
            for url in entry["manifests"]:
                cluster.apply(fetcher.manifest(url).read_text())
        elif "manifests" in step:
            for manifest in step["manifests"]:
                if args.kind_hiroute and sid in ("gateway", "demo-app"):
                    cluster.apply(kind_hiroute.render(manifest, route))
                else:
                    cluster.apply((ROOT / manifest).read_text())
        else:
            comp = versions["components"][step["component"]]
            spec = comp["extra_charts"][step["chart"]] if step.get("chart") else comp["chart"]
            chart_dir = fetcher.chart(spec)
            for namespace in step.get("runtime_namespaces", []):
                cluster.run("get", "namespace", namespace)
            cmd = ["helm", "upgrade", "--install", step["release"], str(chart_dir), "--namespace", step["namespace"],
                   "--wait", "--timeout", "10m"]
            for values in step.get("values", []):
                cmd += ["--values", str(ROOT / values)]
            if args.kind_hiroute and sid == "monitoring":
                cmd += ["--set", "prometheus.prometheusSpec.storageSpec.volumeClaimTemplate.spec.storageClassName=standard"]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise RuntimeError(f"step {sid}: helm: {proc.stderr.strip()[-1200:]}")
        log(f"step {sid}: applied ({time.time() - started:.0f} s)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
