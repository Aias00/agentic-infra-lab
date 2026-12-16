"""Create and clean up a run-specific template, zero-size pool and claims."""
import json
import secrets
import subprocess
import sys
import time

NAMESPACE = "ail-agent-sandbox"
LABEL = "lab.one-shot-run"
API = "extensions.agents.x-k8s.io/v1beta1"


def uid(obj):
    return obj["metadata"]["uid"]


def owned(child, parent):
    return any(ref.get("controller") and ref["uid"] == uid(parent)
               for ref in child["metadata"].get("ownerReferences", []))


class Lab:
    def __init__(self, context, prefix="once"):
        if subprocess.check_output(["kubectl", "config", "current-context"], text=True).strip() != context:
            raise ValueError("active context differs from --context")
        self.context = context
        self.run = prefix + "-" + secrets.token_hex(5)
        self.created = {}

    def kubectl(self, *args, body=None, namespace=NAMESPACE, timeout=40):
        cmd = ["kubectl", "--context", self.context, "-n", namespace, f"--request-timeout={timeout - 10}s", *args]
        return subprocess.check_output(cmd, input=body, text=True, timeout=timeout).strip()

    def create(self, kind, name, spec):
        item = {"apiVersion": API, "kind": kind, "spec": spec,
                "metadata": {"name": name, "labels": {LABEL: self.run}}}
        ref = f"{kind.lower()}/{name}"
        result = self.kubectl("create", "--validate=false", "-f", "-", "-o", "json", body=json.dumps(item))
        self.created[ref] = uid(json.loads(result))

    def setup(self, build_template):
        source = json.loads(self.kubectl("get", "sandboxtemplate/ail", "-o", "json"))
        self.create("SandboxTemplate", self.run, build_template(source, self.run))
        self.create("SandboxWarmPool", self.run, {"replicas": 0, "sandboxTemplateRef": {"name": self.run}})

    def get(self, *refs):
        raw = self.kubectl("get", *refs, "--ignore-not-found", "-o", "json")
        if not raw:
            return {}
        obj = json.loads(raw)
        return {(i["kind"].lower(), i["metadata"]["name"]): i for i in obj.get("items", [obj])}

    def cleanup(self):
        for ref, original in reversed(self.created.items()):
            for obj in self.get(ref).values():
                if uid(obj) != original or obj["metadata"]["labels"].get(LABEL) != self.run:
                    raise RuntimeError("refusing to remove unrelated object")
                self.kubectl("delete", ref, "--wait=false", "--ignore-not-found")
        refs = list(self.created)
        for ref in self.created:
            if ref.startswith("sandboxclaim/"):
                refs.extend(ref.replace("sandboxclaim", k) for k in ("sandbox", "pod"))
        deadline = time.monotonic() + 120
        while self.get(*refs):
            if time.monotonic() > deadline:
                raise TimeoutError("cleanup incomplete")
            time.sleep(2)
        print("Verified cleanup", self.run, file=sys.stderr)
