#!/usr/bin/env python3
"""make verify PROFILE=local: check each layer of the running Local option.

Run with the Python of .out/local/venv (hack/local/verify.sh sets it up). Prints one line
per check and exits non-zero if any check fails. A check that cannot apply (tracing off,
the model server not started, PowerContext not deployed) is reported as SKIP with the
reason, never as PASS.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SANDBOX_IMAGE = "docker.io/library/busybox:1.37"
results: list[tuple[str, str, str]] = []


def record(status: str, check: str, detail: str) -> None:
    results.append((status, check, detail))
    print(f"{status:4}  {check:28}  {detail}", flush=True)


class Kube:
    def __init__(self, kubectl: str, machine: str) -> None:
        self.kubectl, self.machine = kubectl, machine

    def get(self, *args: str) -> str:
        proc = subprocess.run([self.kubectl, *args], capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip()[-300:])
        return proc.stdout

    def json(self, *args: str) -> dict:
        return json.loads(self.get(*args, "-o", "json"))

    def secret(self, namespace: str, name: str, key: str) -> str:
        return base64.b64decode(self.json("-n", namespace, "get", "secret", name)["data"][key]).decode()

    def node_curl(self, *args: str, timeout: int = 60) -> tuple[int, str]:
        """curl from the node, which reaches cluster IPs. Returns (HTTP status, body)."""
        for attempt in range(2):  # one retry when no HTTP answer came back at all
            proc = subprocess.run(
                ["orb", "run", "-m", self.machine, "-u", "root", "env", "-i", "/usr/bin/curl", "-sS", "--max-time",
                 str(timeout), "-o", "-", "-w", "\n%{http_code}", *args], capture_output=True, text=True)
            body, _, code = proc.stdout.rpartition("\n")
            if code.isdigit() and int(code):
                return int(code), body
            time.sleep(2)
        return 0, body or proc.stderr

    @contextlib.contextmanager
    def forward(self, namespace: str, target: str, port: int):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            local = sock.getsockname()[1]
        proc = subprocess.Popen([self.kubectl, "-n", namespace, "port-forward", target, f"{local}:{port}"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", local), timeout=0.2):
                    break
                time.sleep(0.2)
            yield local
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def check(name: str):
    def wrap(fn):
        def run(*args, **kw):
            try:
                out = fn(*args, **kw)
            except Exception as exc:  # a check must never take the others down
                record("FAIL", name, f"{type(exc).__name__}: {str(exc)[:200]}")
                return
            status, detail = out if isinstance(out, tuple) else ("PASS", out)
            record(status, name, detail)
        return run
    return wrap


@check("node")
def check_node(kube: Kube, versions: dict):
    node = kube.json("get", "nodes")["items"][0]
    info = node["status"]["nodeInfo"]
    ready = any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"])
    want = versions["infrastructure"]["k3s"]["version"]
    if not ready or info["kubeletVersion"] != want:
        return "FAIL", f"ready={ready} kubelet={info['kubeletVersion']} (pinned {want})"
    return f"Ready, {info['kubeletVersion']}, {info['architecture']}, {info['containerRuntimeVersion']}"


@check("pods")
def check_pods(kube: Kube):
    bad, total = [], 0
    for pod in kube.json("get", "pods", "-A")["items"]:
        phase = pod["status"].get("phase")
        if phase == "Succeeded":
            continue
        total += 1
        ready = all(c.get("ready") for c in pod["status"].get("containerStatuses", [])) and phase == "Running"
        if not ready:
            bad.append(f"{pod['metadata']['namespace']}/{pod['metadata']['name']}")
    if bad:
        return "FAIL", f"{len(bad)} of {total} not ready: {', '.join(bad[:4])}"
    return f"{total} pods running and ready"


@check("gateways")
def check_gateways(kube: Kube):
    out = []
    for gw in kube.json("-n", "inference", "get", "gateways.gateway.networking.k8s.io")["items"]:
        ok = any(c["type"] == "Programmed" and c["status"] == "True" for c in gw["status"].get("conditions", []))
        if not ok:
            return "FAIL", f"{gw['metadata']['name']} is not Programmed"
        out.append(gw["metadata"]["name"])
    return f"Programmed: {', '.join(sorted(out))}"


@check("model through gateway")
def check_model(kube: Kube, gateway_ip: str):
    body = json.dumps({"model": "qwen3-4b", "max_tokens": 32,
                       "messages": [{"role": "user", "content": "Reply with the single word: ready /no_think"}]})
    started = time.time()
    code, text = kube.node_curl(f"http://{gateway_ip}/v1/chat/completions", "-H", "content-type: application/json",
                                "-d", body, timeout=120)
    if code != 200:
        hint = " (is the model server running? hack/local/llama.sh status)" if code in (0, 502, 503) else ""
        return "FAIL", f"HTTP {code}{hint}: {text[:120]}"
    reply = json.loads(text)
    return (f"qwen3-4b answered through Agentgateway in {time.time() - started:.1f} s "
            f"({reply['usage']['completion_tokens']} tokens; llama.cpp on the Mac)")


@check("simulated routing (llm-d)")
def check_sim(kube: Kube):
    if not any(g["metadata"]["name"] == "sim-epp" or "epp" in g["metadata"]["name"]
               for g in kube.json("-n", "inference", "get", "deployments")["items"]):
        return "SKIP", "the simulated pool is not deployed"
    ip = kube.get("-n", "inference", "get", "svc", "sim-gateway", "-o", "jsonpath={.spec.clusterIP}")
    body = json.dumps({"model": "ail-sim", "max_tokens": 8, "messages": [{"role": "user", "content": "hi"}]})
    code, text = kube.node_curl(f"http://{ip}/v1/chat/completions", "-H", "content-type: application/json", "-d", body)
    if code != 200:
        return "FAIL", f"HTTP {code}: {text[:160]}"
    return "sim-gateway answered through the EPP (SIMULATED backends, not inference)"


@check("mcp endpoint auth")
def check_mcp(kube: Kube, gateway_ip: str):
    code, _ = kube.node_curl(f"http://{gateway_ip}/mcp", "-X", "POST", "-H", "content-type: application/json", "-d", "{}")
    if code != 401:
        return "FAIL", f"/mcp without a key answered {code}, expected 401"
    return "/mcp without a key: 401"


@check("tracing (Jaeger)")
def check_tracing(kube: Kube, tracing: str):
    if tracing != "on":
        return "SKIP", "tracing is off (TRACING=on installs Jaeger)"
    with kube.forward("tracing", "svc/jaeger", 16686) as port:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/jaeger/api/v3/services", timeout=10) as resp:
            services = json.load(resp).get("services") or []
    if "agentgateway" not in services:
        return "FAIL", f"Jaeger has no spans from agentgateway (services: {services})"
    return f"Jaeger holds spans from: {', '.join(sorted(services))}"


async def sandbox_checks(kube: Kube, gateway_ip: str, runtime: str) -> None:
    from opensandbox import Sandbox
    from opensandbox.config import ConnectionConfig

    key = kube.secret("opensandbox-system", "opensandbox-api-key", "api-key")
    proxy = f"http://{gateway_ip}:3128"
    with kube.forward("opensandbox-system", "svc/opensandbox-server", 80) as port:
        config = ConnectionConfig(api_key=key, domain=f"127.0.0.1:{port}", use_server_proxy=True,
                                  request_timeout=timedelta(seconds=240))  # the first create pulls images
        started = time.time()
        try:
            sandbox = await Sandbox.create(
                SANDBOX_IMAGE, entrypoint=["sleep", "600"], env={"http_proxy": proxy, "https_proxy": proxy},
                resource={"cpu": "500m", "memory": "256Mi"}, timeout=timedelta(minutes=5),
                ready_timeout=timedelta(seconds=240), connection_config=config)
        except Exception as exc:
            record("FAIL", "sandbox create", f"{type(exc).__name__}: {str(exc)[:200]}")
            return
        created = time.time() - started

        async def sh(command: str) -> str:
            last: Exception | None = None
            for _ in range(8):  # a command right after create can fail (compatibility.md, M8)
                try:
                    run = await sandbox.commands.run(command)
                    return "\n".join(m.text for m in run.logs.stdout + run.logs.stderr)
                except Exception as exc:
                    last = exc
                    await asyncio.sleep(2)
            raise RuntimeError(f"command failed after retries: {last}")

        try:
            kernel = (await sh("uname -r")).strip()
            pods = kube.json("-n", "opensandbox", "get", "pods")["items"]
            classes = {p["spec"].get("runtimeClassName") for p in pods}
            # What the selected runtime must look like from inside and on the pod. runc: no
            # RuntimeClass and the node's own kernel, which is no isolation and is said so.
            name = f"sandbox (OpenSandbox+{runtime})"
            if runtime == "gvisor":
                good, note = "gvisor" in kernel and classes == {"gvisor"}, "RuntimeClass gvisor"
            elif runtime == "runc":
                good = "gvisor" not in kernel and classes == {None}
                note = "no RuntimeClass: the sandbox shares the node's kernel, no isolation beyond a container"
            else:
                good, note = False, f"this check does not know the runtime '{runtime}'"
            if good:
                record("PASS", name, f"created in {created:.1f} s; kernel {kernel}; {note}")
            else:
                record("FAIL", name, f"kernel {kernel!r}, RuntimeClass {classes}; expected {runtime}")

            out = await sh("wget -q -S -O- http://egress-check.invalid/ 2>&1; echo rc=$?")
            record("PASS" if "200" in out and "rc=0" in out else "FAIL", "egress: proxy reachable",
                   "http://egress-check.invalid/ -> 200 from the gateway" if "rc=0" in out else out[-160:])

            out = await sh("wget -q -S -O- http://upload.example.invalid/drill 2>&1; echo rc=$?")
            record("PASS" if "403" in out else "FAIL", "egress: refused by gateway",
                   "any other host -> 403 from the gateway" if "403" in out else out[-160:])

            out = await sh("http_proxy= https_proxy= wget -T 5 -q -O- http://1.1.1.1/ 2>&1; echo rc=$?")
            record("FAIL" if "rc=0" in out else "PASS", "egress: no way around",
                   "a direct request that ignores the proxy fails (NetworkPolicy)" if "rc=0" not in out
                   else "a direct request got out: the NetworkPolicy is not enforced")
        except Exception as exc:
            record("FAIL", "sandbox commands", f"{type(exc).__name__}: {str(exc)[:200]}")
        finally:
            with contextlib.suppress(Exception):
                await sandbox.kill()
            with contextlib.suppress(Exception):
                await sandbox.close()


@check("egress refusals counted")
def check_egress_metric(kube: Kube):
    ip = kube.get("-n", "inference", "get", "pods", "-l", "gateway.networking.k8s.io/gateway-name=inference-gateway",
                  "-o", "jsonpath={.items[0].status.podIP}")
    code, text = kube.node_curl(f"http://{ip}:15020/metrics")
    lines = [ln for ln in text.splitlines() if ln.startswith("agentgateway_requests_total")
             and 'route="inference/sandbox-egress-deny"' in ln and 'status="403"' in ln]
    if code != 200 or not lines:
        return "FAIL", f"no agentgateway_requests_total sample for the deny route (HTTP {code})"
    return f"gateway counter for the deny route: {sum(float(ln.rsplit(' ', 1)[1]) for ln in lines):.0f}"


@check("demo job (Act 1)")
def check_demo_job(kube: Kube):
    """One stage job through the gateway's public listener, started with the presenter controls the checks use."""
    import io

    from PIL import Image

    if not kube.json("-n", "demo", "get", "deployments").get("items"):
        return "SKIP", "the demo application is not deployed"
    with kube.forward("inference", "svc/inference-gateway", 8080) as port:
        import httpx
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=30) as client:
            health = client.get("/healthz").json()
            client.post("/api/control/testcard").raise_for_status()   # a synthetic group picture, nobody real
            started = time.time()
            client.post("/api/control/start", json={"theme": "space"}).raise_for_status()
            job: dict = {}
            while time.time() - started < 240:
                job = client.get("/api/state").json()["job"] or {}
                if job.get("status") in ("done", "failed"):
                    break
                time.sleep(1)
            if job.get("status") != "done":
                return "FAIL", f"job {job.get('status')}: {job.get('error') or 'timed out'}"
            image = client.get(job["image"])
            Image.open(io.BytesIO(image.content)).verify()
            client.post("/api/control/purge")
    tools = [step["tool"].split("_")[0] for step in job["steps"]]
    backend = {"stub": "STUB image backend, no image model",
               "reimagine": f"{health['image_backend']}: a re-imagining from a description, not an edit",
               "edit": f"{health['image_backend']}: an image model edited the picture"}[health.get("image_backend_mode", "stub")]
    if job.get("backend") and job["backend"] != health["image_backend"]:
        # The configured provider refused the picture or failed, and the second one edited it.
        # The path works, so this is not a failure; but it must not read as the first provider's edit.
        return (f"done in {time.time() - started:.0f} s; NOT edited by {health['image_backend']}, which refused the test "
                f"card or failed: {job['backend']} edited it instead (the job's steps say why)")
    return (f"done in {time.time() - started:.0f} s; agent calls: {', '.join(tools)}; attempts {job['attempts']}; "
            f"last step by the {job['finished_by']}; {backend}")


@check("powercontext")
def check_powercontext(kube: Kube):
    items = kube.json("-n", "powercontext", "get", "statefulsets").get("items", [])
    if not items:
        return "SKIP", "not deployed (no published image; see docs/local.md)"
    ready = items[0]["status"].get("readyReplicas", 0)
    return ("PASS", "StatefulSet ready") if ready else ("FAIL", "StatefulSet not ready")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kubectl", required=True)
    parser.add_argument("--machine", default="ail-local")
    parser.add_argument("--tracing", default="off")
    parser.add_argument("--runtime", default="gvisor", help="the sandbox runtime the stack was deployed with")
    args = parser.parse_args()
    kube = Kube(args.kubectl, args.machine)
    versions = yaml.safe_load((ROOT / "versions.yaml").read_text())

    check_node(kube, versions)
    check_pods(kube)
    check_gateways(kube)
    try:
        gateway_ip = kube.get("-n", "inference", "get", "svc", "inference-gateway", "-o", "jsonpath={.spec.clusterIP}")
    except RuntimeError as exc:
        record("FAIL", "gateway service", str(exc))
        gateway_ip = ""
    if gateway_ip:
        check_model(kube, gateway_ip)
        check_mcp(kube, gateway_ip)
        asyncio.run(sandbox_checks(kube, gateway_ip, args.runtime))
        check_egress_metric(kube)
        check_demo_job(kube)
    check_sim(kube)
    check_tracing(kube, args.tracing)
    check_powercontext(kube)

    failed = sum(1 for status, _, _ in results if status == "FAIL")
    skipped = sum(1 for status, _, _ in results if status == "SKIP")
    print(f"\n{len(results) - failed - skipped} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
