"""Paired wait strategies for disposable SandboxClaims via a loopback kubectl proxy."""
import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import re
import subprocess
import sys
import time

import httpx

from .lab import API, LABEL, NAMESPACE, Lab, uid

BASE = f"/apis/{API}/namespaces/{NAMESPACE}/sandboxclaims"
METHODS = ("fixed", "backoff", "watch")


def usable(obj, identity):
    if uid(obj) != identity or obj["metadata"].get("deletionTimestamp"):
        raise RuntimeError("claim replaced or deleting")
    state = obj.get("status", {})
    return bool(state.get("sandbox", {}).get("podIPs")) and any(
        c["type"] == "Ready" and c["status"] == "True" for c in state.get("conditions", [])
    )


async def observe(client, obj, method, start):
    name = obj["metadata"]["name"]
    identity = uid(obj)
    rv = obj["metadata"]["resourceVersion"]
    delay = 0.2
    gets = watches = events = received = errors = 0
    refreshing = False
    async with asyncio.timeout(360):
        while not usable(obj, identity):
            try:
                if method != "watch" or refreshing:
                    gets += 1
                    response = await client.get(f"{BASE}/{name}")
                    received += len(response.content)
                    obj = response.raise_for_status().json()
                    rv = obj["metadata"]["resourceVersion"]
                    refreshing = False
                    if usable(obj, identity):
                        break
                    if method != "watch":
                        await asyncio.sleep(delay)
                        if method == "backoff":
                            delay = min(2, delay * 2)
                    continue

                watches += 1
                params = {"fieldSelector": "metadata.name=" + name, "watch": "true",
                          "resourceVersion": rv, "timeoutSeconds": 240}
                async with client.stream("GET", BASE, params=params, timeout=255) as stream:
                    if stream.status_code == 410:
                        refreshing = True
                        continue
                    stream.raise_for_status()
                    async for line in stream.aiter_lines():
                        if not line:
                            continue
                        received += len(line.encode())
                        event = json.loads(line)
                        events += 1
                        if event["type"] == "ERROR":
                            if event["object"].get("code") == 410:
                                refreshing = True
                                break
                            raise RuntimeError("watch returned an error")
                        if event["type"] == "DELETED":
                            raise RuntimeError("claim deleted during watch")
                        obj = event["object"]
                        rv = obj["metadata"]["resourceVersion"]
                        if usable(obj, identity):
                            break
                if not usable(obj, identity) and not refreshing:
                    await asyncio.sleep(0.2)
            except httpx.TransportError:
                errors += 1
                if errors > 5:
                    raise
                await asyncio.sleep(0.2)
        return {"method": method, "wait_ms": round((time.monotonic() - start) * 1000, 2),
                "gets": gets, "watches": watches, "events": events, "errors": errors,
                "body_bytes": received, "claim": obj}


async def compare(client, obj, offset):
    start = time.monotonic()
    order = METHODS[offset:] + METHODS[:offset]
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(observe(client, obj, m, start)) for m in order]
    rows = [task.result() for task in tasks]
    first = min(r["wait_ms"] for r in rows)
    claims = [r.pop("claim") for r in rows]
    versions = [c["metadata"]["resourceVersion"] for c in claims]
    same_version = len(set(versions)) == 1
    ready = [next(c for c in obj["status"]["conditions"] if c["type"] == "Ready") for obj in claims]
    checks = {
        "same_ready_time": len({c["lastTransitionTime"] for c in ready}) == 1,
        "same_ips": len({tuple(c["status"]["sandbox"]["podIPs"]) for c in claims}) == 1,
        "same_binding": len({c["status"]["sandbox"]["name"] for c in claims}) == 1,
        "same_status": all(c["status"] == claims[0]["status"] for c in claims),
    }
    if not all(checks[k] for k in ("same_ready_time", "same_ips", "same_binding")):
        raise RuntimeError("observers reported different readiness transitions or targets")
    for r in rows:
        r["behind_first_ms"] = round(r["wait_ms"] - first, 2)
    return {"same_version": same_version, **checks, "waits": rows}


def small_template(source, run):
    spec = source["spec"]
    template = spec["podTemplate"]
    template["metadata"] = {"labels": {LABEL: run}}
    pod = template["spec"]
    if pod["runtimeClassName"] != "gvisor" or pod["automountServiceAccountToken"]:
        raise ValueError("expected the token-free gVisor template")
    container, = pod["containers"]
    container["resources"]["requests"] = {"cpu": "250m", "memory": "512Mi", "ephemeral-storage": "128Mi"}
    container["env"] = []
    return spec


@contextmanager
def proxy(context):
    cmd = ["kubectl", "--context", context, "proxy", "--address=127.0.0.1", "--port=0"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    try:
        match = re.search(r"127\.0\.0\.1:(\d+)", proc.stdout.readline())
        if not match:
            raise RuntimeError("kubectl proxy failed to start")
        yield "http://127.0.0.1:" + match[1]
    finally:
        proc.terminate()
        proc.wait(timeout=10)


async def run_batch(client, lab, batch, width):
    pool = "ail" if width == 1 else lab.run
    created = {}

    async def one(index):
        name = f"{lab.run}-{batch}-{index}"
        expiry = datetime.now(timezone.utc) + timedelta(minutes=10)
        body = {"kind": "SandboxClaim", "apiVersion": API,
                "metadata": {"name": name, "labels": {LABEL: lab.run}},
                "spec": {"warmPoolRef": {"name": pool}, "lifecycle": {
                    "shutdownTime": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"), "shutdownPolicy": "Delete"}}}
        start = time.monotonic()
        result = await client.post(BASE, json=body)
        result.raise_for_status()
        obj = result.json()
        created[name] = uid(obj)
        lab.created["sandboxclaim/" + name] = uid(obj)
        posted = time.monotonic()
        record = await compare(client, obj, (batch + index) % 3)
        return {"batch": batch, "width": width, "index": index,
                "post_ms": round((posted - start) * 1000, 2), **record}

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(i)) for i in range(width)]
        for t in tasks:
            print(json.dumps(t.result()), flush=True)
    finally:
        for name, identity in created.items():
            response = await client.request("DELETE", BASE + "/" + name,
                                            json={"preconditions": {"uid": identity}})
            if response.status_code != 404:
                response.raise_for_status()
        if created:
            refs = [kind + "/" + name for name in created for kind in ("sandboxclaim", "sandbox", "pod")]
            async with asyncio.timeout(100):
                while await asyncio.to_thread(lab.get, *refs):
                    await asyncio.sleep(1)
            for name in created:
                del lab.created["sandboxclaim/" + name]


async def run(lab, url, singles, batches):
    resources = lab.get("sandboxwarmpool/ail", "sandboxtemplate/ail")
    pool = resources["sandboxwarmpool", "ail"]["spec"]
    pod = resources["sandboxtemplate", "ail"]["spec"]["podTemplate"]["spec"]
    if pod["runtimeClassName"] != "gvisor" or pod["automountServiceAccountToken"]:
        raise ValueError("expected the token-free gVisor template")
    if pool["replicas"] != 0 or pool["sandboxTemplateRef"]["name"] != "ail":
        raise ValueError("expected zero-size ail pool")
    if batches:
        lab.setup(small_template)
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=20) as client:
        for batch, width in enumerate([1] * singles + [3] * batches):
            print("Starting batch", batch, "width", width, file=sys.stderr, flush=True)
            await run_batch(client, lab, batch, width)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--context", required=True)
    parser.add_argument("--singles", type=int, choices=range(1, 11), default=6)
    parser.add_argument("--batches", type=int, choices=range(0, 6), default=3)
    args = parser.parse_args()
    lab = Lab(args.context, prefix="wait")
    print("Run label", lab.run, file=sys.stderr, flush=True)
    try:
        with proxy(args.context) as url:
            asyncio.run(run(lab, url, args.singles, args.batches))
    finally:
        if lab.created:
            lab.cleanup()


if __name__ == "__main__":
    main()
