"""Run fixed, local-only workload pairs inside the comparison driver."""
import asyncio
import hashlib
import json
import os
import shlex
import ssl
import sys
from contextlib import asynccontextmanager

import httpx
import compare as base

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


class Trial(base.Box):
    def __init__(self, manager, runtime, mode, index=0):
        super().__init__(manager, ttl=60 if mode == "ttl" else 600)
        self.runtime_class = "gvisor" if runtime == "gvisor" else None
        self.pool_name = "ail-" + runtime
        self.domain = f"ail-runtime-{runtime}.opensandbox-system.svc.cluster.local"
        self.row.update(runtime=runtime, mode=mode, index=index)

    async def start(self):
        await self.first(warm=self.row["mode"] == "warm")
        pod = await base.api("GET", self.pod)
        spec = pod["spec"]
        assert spec["containers"][0]["image"] == base.IMAGE
        assert spec["containers"][0]["resources"]["requests"] == {"cpu": "1", "memory": "512Mi"}
        assert not spec.get("hostNetwork") and not spec.get("hostPID")
        assert not any("hostPath" in v for v in spec.get("volumes", []))
        if self.runtime_class is None:
            assert self.row["kernel_uid"].split()[0] == os.uname().release
        if self.row.get("pool_hit") is False:
            raise RuntimeError("Cold allocation in a warm round")

    async def exercise(self):
        await self.workload()
        rc, result = await self.command("python3 -c " + shlex.quote(COMPUTE))
        assert rc == 0
        values = json.loads(result)
        assert values["digest"] == hashlib.sha256(base.DATA).hexdigest()
        self.row.update(hash_ms=round(values["hash_ms"], 3), small_files_ms=round(values["small_files_ms"], 3))

    async def guardrails(self):
        rc, out = await self.command(await base.check_script())
        assert rc == 0
        self.row["network"] = json.loads(out)
        assert self.row["network"] == [200, 403, "TimeoutError"], self.row["network"]
        rc, _ = await self.command("sh -c 'exit 17'")
        self.row["exit_code"] = rc
        self.row["recovered"] = (await self.command(base.PROBE))[0] == 0
        assert rc == 17 and self.row["recovered"]


@asynccontextmanager
async def launched(box):
    warm_pool = box.manager == "k8s" and box.row["mode"] == "warm"
    try:
        if warm_pool:
            await base.pool(1, box.pool_name)
        try:
            await box.start()
            yield box
        finally:
            await box.cleanup()
    finally:
        if warm_pool:
            await base.pool(0, box.pool_name)


async def sample(manager, runtime, mode, index):
    async with launched(Trial(manager, runtime, mode, index)) as box:
        if mode in ("smoke", "cold"):
            await box.exercise()
        if mode == "checks":
            await box.guardrails()
    base.emit(**box.row)


async def expiry(manager, runtime):
    box = Trial(manager, runtime, "ttl")
    t = base.CLOCK()
    try:
        await box.start()
        async def gone():
            return await base.api("GET", box.pod, missing=True) is None
        await base.wait(gone, 130)
        base.emit(**box.row, ttl_s=box.ttl, elapsed_ms=base.ms(t))
    finally:
        if not box.pod or await base.api("GET", box.pod, missing=True):
            await box.cleanup()
        elif box.channel:
            await box.channel.close()
            await base.api("DELETE", box.claim, missing=True)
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
                base.emit(**box.row)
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
    ctx = ssl.create_default_context(cafile=str(base.SA / "ca.crt"))
    async with httpx.AsyncClient(base_url="https://kubernetes.default.svc", verify=ctx, trust_env=False,
                                timeout=15) as kube, httpx.AsyncClient(trust_env=False, timeout=25) as files:
        base.kube, base.files = kube, files
        await run(manager, mode, int(count))


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
