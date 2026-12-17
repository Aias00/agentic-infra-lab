"""Loopback only. Hold synthetic Watch responses and time a same-client SDK GET."""
import asyncio
import json
from time import monotonic

from aiohttp import web
from aiohttp.test_utils import TestServer

from .sdk_watch import AsyncK8sHelper, Meter, NAMESPACE, client, independent, shared


def snapshot(name):
    return {"metadata": {"name": name, "uid": name, "resourceVersion": "2"},
            "status": {"sandbox": {"name": name}, "conditions": [{"type": "Ready", "status": "True"}]}}


async def measure(n, method, extra_slot=False):
    release = asyncio.Event()
    names = [f"claim-{i}" for i in range(n)]
    received = []

    async def respond(request):
        if request.path.endswith("/probe"):
            received.append(monotonic())
            return web.json_response(snapshot("probe"))
        if "watch" not in request.query:
            return web.json_response({"metadata": {"resourceVersion": "1"}, "items": []})
        selected = request.query.get("fieldSelector")
        targets = [selected.split("=", 1)[1]] if selected else names
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        await response.prepare(request)
        await release.wait()
        for name in targets:
            msg = {"type": "MODIFIED", "object": snapshot(name)}
            await response.write((json.dumps(msg) + "\n").encode())
        return response

    app = web.Application()
    app.router.add_get("/{path:.*}", respond)
    async with TestServer(app, host="127.0.0.1") as server:
        cfg = client.Configuration(host=str(server.make_url("/")).rstrip("/"))
        if extra_slot:
            cfg.connection_pool_maxsize = n + 1
        async with client.ApiClient(cfg) as api:
            meter = Meter(api)
            helper = AsyncK8sHelper(api)
            futures = {name: asyncio.get_running_loop().create_future() for name in names}
            async with asyncio.timeout(30), asyncio.TaskGroup() as tasks:
                if method == "sdk":
                    for name in names:
                        tasks.create_task(independent(helper, name, None, 25, futures[name]))
                else:
                    tasks.create_task(shared(api, "test=loopback", set(names), {}, futures))
                while len(meter.live()) != (n if method == "sdk" else 1):
                    await asyncio.sleep(0.005)
                start = monotonic()
                get = tasks.create_task(helper.get_sandbox_claim("probe", NAMESPACE))
                completed = []
                get.add_done_callback(lambda _: completed.append(monotonic()))
                await asyncio.sleep(0.5)
                released = monotonic()
                release.set()
            if len(received) != 1 or get.result()["metadata"]["name"] != "probe":
                raise RuntimeError("expected one probe GET")
            if any(f.result()[0] != key for key, f in futures.items()):
                raise RuntimeError("wrong binding")
            return dict(method=method, n=n, limit=cfg.connection_pool_maxsize, peak=meter.peak,
                        arrived_before_release=received[0] < released,
                        hold_ms=round((released - start) * 1000, 2),
                        get_ms=round((completed[0] - start) * 1000, 2),
                        arrival_ms=round((received[0] - start) * 1000, 2))


async def main():
    cases = [(99, "sdk", False), (100, "sdk", False), (100, "shared", False), (100, "sdk", True)]
    for i in range(3):
        for args in (cases if i % 2 == 0 else reversed(cases)):
            print(json.dumps({"round": i, **await measure(*args)}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
