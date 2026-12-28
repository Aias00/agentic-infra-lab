"""Run in the ephemeral comparison client, never in an agent or a sandbox."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import io
import json
import os
import secrets
import shlex
import socket
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import grpc
import httpx
import process_pb2 as pb  # generated locally from the pinned sandboxd proto
from opensandbox import Sandbox
from opensandbox.config import ConnectionConfig
from PIL import Image
from track_creates import creating

if not __debug__:
    raise RuntimeError("Run with assertions enabled")

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
NS = "ail-compare"
EXT = "/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/" + NS
CLAIMS = EXT + "/sandboxclaims"
IMAGE = "docker.io/library/ail-demo:dev"
GATEWAY = os.environ["GATEWAY"]
PROXY = "http://" + GATEWAY + ":3128"
ENV = {k: PROXY for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}
RUN = os.environ["COMPARISON_RUN"]
MB = 1024 * 1024
CLOCK = time.monotonic
PROBE = 'python3 -c \'import os;print(os.uname().release,os.getuid())\''
DATA = bytes(range(256)) * (8 * MB // 256)
PIC = io.BytesIO()
Image.new("RGB", (2048, 1536), (17, 100, 222)).save(PIC, "JPEG")


def emit(**row):
    print(json.dumps(row), flush=True)


def ms(t):
    return round((CLOCK() - t) * 1000, 2)


async def api(method, path, body=None, missing=False):
    headers = {"Authorization": "Bearer " + (SA / "token").read_text()}
    if method == "PATCH":
        headers["Content-Type"] = "application/merge-patch+json"
    r = await kube.request(method, path, json=body, headers=headers)
    if missing and r.status_code == 404:
        return None
    if r.is_error:
        raise RuntimeError(f"{method} {path} HTTP {r.status_code} {r.json().get('reason')}")
    return r.json()


async def wait(fn, timeout=65):
    async with asyncio.timeout(timeout):
        while not (value := await fn()):
            await asyncio.sleep(.1)
    return value


async def pool(size, name):
    path = EXT + "/sandboxwarmpools/" + name
    await api("PATCH", path, {"spec": {"replicas": size}})

    async def ready():
        p = await api("GET", path)
        return p.get("status", {}).get("readyReplicas", 0) == size
    await wait(ready)


RUNTIMES = ("runc", "gvisor")
COMPUTE = """
import hashlib, json, pathlib, time
data = open('/work/payload', 'rb').read()
t = time.perf_counter_ns()
for _ in range(32):
    digest = hashlib.sha256(data).hexdigest()
cpu = (time.perf_counter_ns() - t) / 1e6
t = time.perf_counter_ns()
for i in range(256):
    p = pathlib.Path('/work') / ('probe-' + str(i))
    p.write_bytes(data[:4096])
    assert p.read_bytes() == data[:4096]
    p.unlink()
print(json.dumps(dict(hash_ms=cpu, small_files_ms=(time.perf_counter_ns() - t) / 1e6, digest=digest)))
"""


class Trial:
    def __init__(self, manager, runtime, mode, index=0):
        self.manager = manager
        self.name = RUN + "-" + secrets.token_hex(3)
        self.ttl = 60 if mode == "ttl" else 600
        self.runtime_class = "gvisor" if runtime == "gvisor" else None
        self.pool_name = "ail-" + runtime
        self.domain = f"ail-runtime-{runtime}.opensandbox-system.svc.cluster.local"
        self.osb = self.channel = self.pod = None
        self.claim_created = False
        self.claim = CLAIMS + "/" + self.name
        self.row = dict(manager=manager, runtime=runtime, mode=mode, index=index)

    async def provision(self):
        start = CLOCK()
        if self.manager == "open":
            with creating() as metadata:
                self.osb = await Sandbox.create(
                    IMAGE, entrypoint=["sleep", "2100"], metadata=metadata,
                    timeout=timedelta(seconds=self.ttl), ready_timeout=timedelta(seconds=60),
                    resource={"cpu": "1", "memory": "512Mi"}, env=ENV,
                    connection_config=ConnectionConfig(
                        domain=self.domain,
                        api_key=os.environ["AIL_OPENSANDBOX_API_KEY"], use_server_proxy=True))
            self.pod = "/api/v1/namespaces/opensandbox/pods/" + self.osb.id + "-0"
        else:
            deadline = datetime.now(timezone.utc) + timedelta(seconds=self.ttl)
            await api("POST", CLAIMS, {
                "apiVersion": "extensions.agents.x-k8s.io/v1beta1", "kind": "SandboxClaim",
                "metadata": {"name": self.name, "labels": {"ail.run": RUN}},
                "spec": {"warmPoolRef": {"name": self.pool_name}, "lifecycle": {
                    "shutdownTime": deadline.strftime("%Y-%m-%dT%H:%M:%SZ"), "shutdownPolicy": "Delete"}}})
            self.claim_created = True

            async def ready():
                state = (await api("GET", self.claim)).get("status", {})
                if any(c["type"] == "Ready" and c["status"] == "True" for c in state.get("conditions", [])):
                    return state["sandbox"]
            sandbox = await wait(ready)
            self.pod = f"/api/v1/namespaces/{NS}/pods/" + sandbox["name"]
            ip = sandbox["podIPs"][0]
            self.rest = f"http://{ip}:8080/v1/files/"
            self.channel = grpc.aio.insecure_channel(ip + ":9090", options=[("grpc.enable_http_proxy", 0)])
            self.execute = self.channel.unary_unary(
                "/process.v1.ProcessService/Execute",
                request_serializer=pb.ExecuteRequest.SerializeToString,
                response_deserializer=pb.ExecuteResponse.FromString,
            )
        self.row["manager_ready_ms"] = ms(start)

    async def command(self, cmd):
        if self.osb:
            result = await self.osb.commands.run(cmd)
            if result.exit_code is None and result.error:
                raise RuntimeError("OpenSandbox reported an error without an exit code")
            return result.exit_code or 0, "".join(x.text for x in result.logs.stdout).strip()
        request = pb.ExecuteRequest(config=pb.ProcessConfig(command=["/bin/sh", "-c", cmd]))
        result = await self.execute(request, timeout=15)
        return result.exit_code, result.stdout.decode().strip()

    async def start(self):
        warm = self.row["mode"] == "warm"
        async with asyncio.timeout(85):
            if warm and self.manager == "open":
                await self.provision()
            if warm and self.manager == "k8s":
                before = await api("GET", f"/api/v1/namespaces/{NS}/pods")
                ready_pods = {p["metadata"]["name"] for p in before["items"]
                              if not p["metadata"].get("deletionTimestamp") and any(
                                  c["type"] == "Ready" and c["status"] == "True"
                                  for c in p["status"].get("conditions", []))}
            start = CLOCK()
            if not self.osb:
                await self.provision()
            retries = 0
            for attempt in range(21):
                try:
                    code, output = await self.command(PROBE)
                    break
                except Exception:
                    if attempt == 20:
                        raise
                    retries += 1
                    await asyncio.sleep(.1)
            self.row.update(first_ms=ms(start), retries=retries, kernel_uid=output)
            assert code == 0 and output.endswith(" 10001"), (code, output)
            assert ("gvisor" in output) == (self.runtime_class == "gvisor"), output
            pod = await api("GET", self.pod)
            if warm and self.manager == "k8s":
                self.row["pool_hit"] = pod["metadata"]["name"] in ready_pods
            spec = pod["spec"]
            assert spec.get("runtimeClassName") == self.runtime_class and spec["nodeName"] == os.environ["WORKER"]
            assert spec["containers"][0]["resources"]["limits"] == {"cpu": "1", "memory": "512Mi"}
            assert not spec["automountServiceAccountToken"]
            self.row.update(pod=pod["metadata"]["name"], image=pod["status"]["containerStatuses"][0]["imageID"])
        assert spec["containers"][0]["image"] == IMAGE
        assert spec["containers"][0]["resources"]["requests"] == {"cpu": "1", "memory": "512Mi"}
        assert not spec.get("hostNetwork") and not spec.get("hostPID")
        assert not any("hostPath" in v for v in spec.get("volumes", []))
        if self.runtime_class is None:
            assert self.row["kernel_uid"].split()[0] == os.uname().release
        if self.row.get("pool_hit") is False:
            raise RuntimeError("Cold allocation in a warm round")

    async def put(self, name, data):
        if self.osb:
            await self.osb.files.write_file("/work/" + name, data)
        else:
            r = await files.put(self.rest + name, content=data, headers={"Content-Type": "application/octet-stream"})
            r.raise_for_status()

    async def get(self, name):
        if self.osb:
            return await self.osb.files.read_bytes("/work/" + name)
        r = await files.get(self.rest + name)
        return r.raise_for_status().content

    async def workload(self):
        self.row["exec_ms"] = []
        for _ in range(5):
            t = CLOCK()
            code, output = await self.command(PROBE)
            self.row["exec_ms"].append(ms(t))
            assert code == 0 and output == self.row["kernel_uid"]
        for size in [1, 8]:
            data = DATA[:size * MB]
            t = CLOCK()
            await self.put("payload", data)
            self.row[f"put{size}_ms"] = ms(t)
            t = CLOCK()
            result = await self.get("payload")
            self.row[f"get{size}_ms"] = ms(t)
            assert result == data
        cmd = """python3 -c 'import hashlib;print(hashlib.sha256(open("/work/payload","rb").read()).hexdigest())'"""
        code, value = await self.command(cmd)
        assert code == 0 and value == hashlib.sha256(DATA).hexdigest()
        t = CLOCK()
        await self.put("in.jpg", PIC.getvalue())
        code, out = await self.command("normalize")
        assert code == 0 and json.loads(out)["ok"], (code, out[:90])
        photo = await self.get("normalized.jpg")
        self.row.update(normalize_ms=ms(t), sha256=hashlib.sha256(photo).hexdigest())
        with Image.open(io.BytesIO(photo)) as image:
            assert image.size == (1536, 1152)
            image.verify()

    async def cleanup(self):
        start = CLOCK()
        if self.osb:
            try:
                await self.osb.kill()
                self.row["delete_ack_ms"] = ms(start)
            finally:
                await self.osb.close()
        elif self.claim_created:
            await api("DELETE", self.claim, missing=True)
            self.row["delete_ack_ms"] = ms(start)
            if self.channel:
                await self.channel.close()
        if self.pod:
            async def gone():
                return await api("GET", self.pod, missing=True) is None
            await wait(gone, 90)
            self.row["pod_gone_ms"] = ms(start)

    async def exercise(self):
        await self.workload()
        rc, result = await self.command("python3 -c " + shlex.quote(COMPUTE))
        assert rc == 0
        values = json.loads(result)
        assert values["digest"] == hashlib.sha256(DATA).hexdigest()
        self.row.update(hash_ms=round(values["hash_ms"], 3), small_files_ms=round(values["small_files_ms"], 3))

    async def guardrails(self):
        rc, out = await self.command(await check_script())
        assert rc == 0
        self.row["network"] = json.loads(out)
        assert self.row["network"] == [200, 403, "TimeoutError"], self.row["network"]
        rc, _ = await self.command("sh -c 'exit 17'")
        self.row["exit_code"] = rc
        self.row["recovered"] = (await self.command(PROBE))[0] == 0
        assert rc == 17 and self.row["recovered"]


async def check_script():
    # Control target reachable by the trusted driver. Never send data outside the lab.
    server = socket.gethostbyname("opensandbox-server.opensandbox-system.svc.cluster.local")
    control = f"http://{server}/health"
    assert (await files.get(control)).status_code == 200
    script = f"""
import urllib.request as u, urllib.error, json
def check(url, proxy):
    try:
        with u.build_opener(*([] if proxy else [u.ProxyHandler({{}})])).open(url, timeout=3) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (TimeoutError, urllib.error.URLError) as e:
        return type(getattr(e, 'reason', e)).__name__
print(json.dumps([check('http://egress-check.invalid/',True),check('http://denied.example.invalid/',True),check('{control}',False)]))
"""
    return "python3 -c " + shlex.quote(script)


@asynccontextmanager
async def launched(box):
    warm_pool = box.manager == "k8s" and box.row["mode"] == "warm"
    try:
        if warm_pool:
            await pool(1, box.pool_name)
        try:
            await box.start()
            yield box
        finally:
            await box.cleanup()
    finally:
        if warm_pool:
            await pool(0, box.pool_name)


async def sample(manager, runtime, mode, index):
    async with launched(Trial(manager, runtime, mode, index)) as box:
        if mode in ("smoke", "cold"):
            await box.exercise()
        if mode == "checks":
            await box.guardrails()
    emit(**box.row)


async def expiry(manager, runtime):
    box = Trial(manager, runtime, "ttl")
    t = CLOCK()
    try:
        await box.start()

        async def gone():
            return await api("GET", box.pod, missing=True) is None
        await wait(gone, 130)
        emit(**box.row, ttl_s=box.ttl, elapsed_ms=ms(t))
    finally:
        if not box.pod or await api("GET", box.pod, missing=True):
            await box.cleanup()
        elif box.channel:
            await box.channel.close()
            await api("DELETE", box.claim, missing=True)
        elif box.osb:
            await box.osb.close()


async def together(*jobs):
    for result in await asyncio.gather(*jobs, return_exceptions=True):
        if isinstance(result, BaseException):
            raise result


async def run(manager, mode, count):
    if mode == "idle":
        async with launched(Trial(manager, "runc", mode)) as a, launched(Trial(manager, "gvisor", mode)) as b:
            for box in (a, b):
                emit(**box.row)
            await asyncio.sleep(100)
    elif mode == "ttl":
        await together(*(expiry(manager, r) for r in RUNTIMES))
    else:
        for i in range(count):
            for runtime in RUNTIMES if i % 2 == 0 else reversed(RUNTIMES):
                if mode == "pair":
                    await together(*(sample(manager, runtime, mode, i) for _ in range(2)))
                else:
                    await sample(manager, runtime, mode, i)


async def main(manager, mode, count):
    if manager not in ("open", "k8s") or mode not in ("smoke", "cold", "warm", "pair", "checks", "idle", "ttl"):
        raise ValueError("unknown manager or mode")
    global kube, files
    ctx = ssl.create_default_context(cafile=str(SA / "ca.crt"))
    async with httpx.AsyncClient(base_url="https://kubernetes.default.svc", verify=ctx, trust_env=False,
                                timeout=15) as kube, httpx.AsyncClient(trust_env=False, timeout=25) as files:
        await run(manager, mode, int(count))


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
