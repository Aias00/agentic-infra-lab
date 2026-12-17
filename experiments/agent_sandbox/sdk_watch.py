"""Compare the upstream async Claim waiter and one label-scoped batch Watch.

Use a dedicated namespace template and pool from the previous Claim experiment.
The SDK is installed only in the experiment environment. No API changes.
"""
import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import sys
from time import monotonic

import aiohttp
import httpx
from kubernetes_asyncio import client, watch
from k8s_agent_sandbox.async_k8s_helper import AsyncK8sHelper

from .claim_wait import BASE, proxy, small_template
from .lab import API, LABEL, NAMESPACE, Lab, uid

GROUP, VERSION = API.split("/")
RESOURCE = dict(group=GROUP, version=VERSION, namespace=NAMESPACE, plural="sandboxclaims")


class Meter:
    """Count requests and live HTTP/1.1 response transports on the client side."""
    def __init__(self, api):
        self.responses = []
        self.watches = self.lists = self.peak = self.cuts = 0
        self.resume_at = 0
        rest = api.rest_client
        request = rest.request

        async def measured(method, url, **kwargs):
            if self.resume_at > monotonic():
                await asyncio.sleep(self.resume_at - monotonic())
            streaming = not kwargs.get("_preload_content", True)
            if streaming:
                self.watches += 1
            else:
                self.lists += 1
            response = await request(method, url, **kwargs)
            if streaming:
                self.responses.append(response)
                self.peak = max(self.peak, len(self.live()))
            return response

        rest.request = measured

    def live(self):
        return {r.connection.transport for r in self.responses if r.connection and
                r.connection.transport and not r.connection.transport.is_closing()}

    def disconnect(self):
        self.resume_at = monotonic() + 10
        for transport in self.live():
            transport.abort()
            self.cuts += 1

    def stats(self):
        return dict(watches=self.watches, lists=self.lists, peak=self.peak, cuts=self.cuts,
                    open_after_wait=len(self.live()))


def ready_binding(obj):
    status = obj.get("status", {})
    if any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", [])):
        return status.get("sandbox", {}).get("name")
    return None


async def shared(api, selector, pending, ids, results):
    """A batch prototype for successful, standard v1beta1 Claims only."""
    custom = client.CustomObjectsApi(api)
    rv = None

    def accept(obj, deleted=False):
        name = obj["metadata"]["name"]
        if name not in pending:
            return
        if deleted or obj["metadata"].get("deletionTimestamp") or ids.setdefault(name, uid(obj)) != uid(obj):
            raise RuntimeError("pending claim deleted or replaced")
        if binding := ready_binding(obj):
            pending.remove(name)
            results[name].set_result((binding, monotonic()))

    while pending:
        try:
            if rv is None:
                snapshot = await custom.list_namespaced_custom_object(**RESOURCE, label_selector=selector)
                rv = snapshot["metadata"]["resourceVersion"]
                for obj in snapshot["items"]:
                    accept(obj)
                if not pending:
                    return
            async with watch.Watch() as stream:
                async for event in stream.stream(custom.list_namespaced_custom_object, **RESOURCE,
                                                 label_selector=selector, resource_version=rv,
                                                 timeout_seconds=240):
                    obj = event["object"]
                    rv = obj["metadata"]["resourceVersion"]
                    if event["type"] != "BOOKMARK":
                        accept(obj, event["type"] == "DELETED")
                    if not pending:
                        return
        except client.ApiException as exc:
            if exc.status != 410:
                raise
            rv = None
        except (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, ConnectionError):
            await asyncio.sleep(0.5)


async def independent(helper, name, initial, timeout, result):
    meta = initial["metadata"] if initial else {}
    binding = await helper.wait_for_claim_ready(
        name, NAMESPACE, timeout, resource_version=meta.get("resourceVersion", "0"),
        initial_claim=initial, expected_uid=meta.get("uid"))
    result.set_result((binding, monotonic()))


async def post(c, lab, name, batch):
    expiry = datetime.now(timezone.utc) + timedelta(minutes=10)
    body = {"kind": "SandboxClaim", "apiVersion": API,
            "metadata": {"name": name, "labels": {LABEL: lab.run, "lab.batch": batch}},
            "spec": {"warmPoolRef": {"name": lab.run}, "lifecycle": {
                "shutdownTime": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"), "shutdownPolicy": "Delete"}}}
    response = await c.post(BASE, json=body)
    obj = response.raise_for_status().json()
    lab.created["sandboxclaim/" + name] = uid(obj)
    return obj


async def remove(c, lab, names):
    async def delete(name):
        identity = lab.created["sandboxclaim/" + name]
        r = await c.request("DELETE", BASE + "/" + name, json={"preconditions": {"uid": identity}})
        if r.status_code != 404:
            r.raise_for_status()
    await asyncio.gather(*(delete(name) for name in names))
    refs = [kind + "/" + name for name in names for kind in ("sandboxclaim", "sandbox", "pod")]
    async with asyncio.timeout(100):
        while await asyncio.to_thread(lab.get, *refs):
            await asyncio.sleep(1)
    for name in names:
        del lab.created["sandboxclaim/" + name]


async def wait_open(meters, count):
    async with asyncio.timeout(35):
        while len(meters[0].live()) < count or not meters[1].live():
            await asyncio.sleep(0.01)


async def count_ready(c, selector, ids):
    snapshot = (await c.get(BASE, params={"labelSelector": selector})).raise_for_status().json()
    items = snapshot["items"]
    if {o["metadata"]["name"]: uid(o) for o in items} != ids:
        raise RuntimeError("unexpected objects in reference snapshot")
    return sum(bool(ready_binding(o)) for o in items)


async def trial(c, lab, url, index, mode, size):
    batch = f"b{index}"
    names = [f"{lab.run}-{batch}-{i}" for i in range(size)]
    selector = f"{LABEL}={lab.run},lab.batch={batch}"
    rolling = mode == "rolling"
    limits = 1500 if rolling else 420
    ids, timings, extra = {}, [], {}
    futures = [{n: asyncio.get_running_loop().create_future() for n in names} for _ in range(2)]
    config = client.Configuration(host=url)
    async with client.ApiClient(config) as a, client.ApiClient(config) as b:
        meters = [Meter(a), Meter(b)]
        helper = AsyncK8sHelper(a)
        async with asyncio.timeout(limits), asyncio.TaskGroup() as tasks:
            for offset in range(0, size, 3):
                group = names[offset:offset + 3]
                if not rolling:
                    created = await asyncio.gather(*(post(c, lab, n, batch) for n in group))
                    ids.update({n: uid(obj) for n, obj in zip(group, created)})
                started = monotonic()
                if offset == 0:
                    individual = [independent(helper, name, None if rolling else created[i],
                                              limits, futures[0][name]) for i, name in enumerate(names)]
                    multiplex = shared(b, selector, set(names), ids, futures[1])
                    for coro in ([multiplex] + individual if index % 2 else individual + [multiplex]):
                        tasks.create_task(coro)
                    if rolling or mode == "disconnect":
                        await wait_open(meters, size)
                    if mode == "disconnect":
                        extra["ready_before_cut"] = await count_ready(c, selector, ids)
                        for meter in meters:
                            meter.disconnect()
                        await asyncio.sleep(8)
                        extra["ready_during_cut"] = await count_ready(c, selector, ids)
                        extra["confirmed_before_resume"] = all(monotonic() < m.resume_at for m in meters)
                if rolling:
                    created = await asyncio.gather(*(post(c, lab, n, batch) for n in group))
                for name, obj in zip(group, created):
                    left, right = await asyncio.gather(*(f[name] for f in futures))
                    if ids[name] != uid(obj) or left[0] != right[0] or left[0] != name:
                        raise RuntimeError("observers disagree with zero-pool claim binding")
                    timings.append([round((t - started) * 1000, 2) for _, t in (left, right)])
                await remove(c, lab, group)
                if rolling:
                    print("Confirmed and removed", len(timings), file=sys.stderr, flush=True)
        return dict(mode=mode, batch=index, n=size, sdk=meters[0].stats(), shared=meters[1].stats(),
                    paired_ms=timings, **extra)


async def run(lab, url, rolling):
    lab.setup(small_template)
    plan = [("rolling", rolling)] if rolling else [("normal", 1)] + [("normal", 3)] * 4 + [("disconnect", 3)]
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=20) as c:
        for index, (mode, n) in enumerate(plan):
            print("Starting", index, mode, n, file=sys.stderr, flush=True)
            print(json.dumps(await trial(c, lab, url, index, mode, n)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--context", required=True)
    parser.add_argument("--rolling", type=int, choices=[3, 100])
    args = parser.parse_args()
    logging.disable(logging.WARNING)
    lab = Lab(args.context, prefix="sdk")
    print("Experiment", lab.run, file=sys.stderr, flush=True)
    try:
        with proxy(args.context) as url:
            asyncio.run(run(lab, url, args.rolling))
    finally:
        if lab.created:
            lab.cleanup()


if __name__ == "__main__":
    main()
