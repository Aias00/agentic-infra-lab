"""Claims and sandboxd access for the lab's Kubernetes Agent Sandbox backend."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import secrets
import ssl
from collections.abc import Callable
from contextlib import nullcontext, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx

NAMESPACE = "ail-agent-sandbox"
POOL = "ail"
KUEUE_POOL = "ail-kueue"
API = f"/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/{NAMESPACE}"
CLAIMS = API + "/sandboxclaims"
PODS = f"/api/v1/namespaces/{NAMESPACE}/pods"
WORKLOADS = f"/apis/kueue.x-k8s.io/v1beta2/namespaces/{NAMESPACE}/workloads"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
MANAGED = "ail-demo"
OWNERS = {"demo-app": "photo", "release-console": "release"}
NAME = re.compile(r"ail-(photo|release)-[0-9a-f]{24}\Z")
RETRIES = 8
TTL_SECONDS = 1800
READY_SECONDS = 360


def _client() -> httpx.AsyncClient:
    tls = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    return httpx.AsyncClient(base_url="https://kubernetes.default.svc", verify=tls,
                             trust_env=False, timeout=15, follow_redirects=False)


def _headers() -> dict[str, str]:
    # The projected token may rotate while a Watch is open.
    return {"Authorization": "Bearer " + (SERVICE_ACCOUNT / "token").read_text().strip()}


class _APIError(RuntimeError):
    def __init__(self, method: str, status: int):
        self.status = status
        super().__init__(f"Agent Sandbox API {method} failed with HTTP {status}")


async def _api(method: str, path: str, body=None, *, missing: bool = False, params=None,
               client: httpx.AsyncClient | None = None):
    async with (_client() if client is None else nullcontext(client)) as session:
        response = await session.request(method, path, headers=_headers(), json=body, params=params)
    if missing and response.status_code == 404:
        return None
    if not response.is_success:
        raise _APIError(method, response.status_code)
    return response.json()


def _claim_name(name: str, *, photo_only: bool = False) -> str:
    if not isinstance(name, str) or not (match := NAME.fullmatch(name)):
        raise ValueError("Invalid lab sandbox ID")
    if photo_only and match[1] != "photo":
        raise ValueError("Only photo sandboxes accept MCP commands")
    return name


def _owned(claim: dict, name: str) -> bool:
    metadata = claim.get("metadata", {})
    labels = metadata.get("labels", {})
    match = NAME.fullmatch(name)
    if not match:
        return False
    role = "demo-app" if match[1] == "photo" else "release-console"
    return (metadata.get("name") == name and labels.get("ail.owner") == role
            and labels.get("app.kubernetes.io/managed-by") == MANAGED)


def _address(claim: dict, name: str, uid: str | None) -> str | None:
    if not _owned(claim, name) or claim["metadata"].get("deletionTimestamp"):
        raise RuntimeError("Sandbox claim is not owned by this application")
    if uid and claim["metadata"].get("uid") != uid:
        raise RuntimeError("Sandbox claim was replaced")
    state = claim.get("status", {})
    if not any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in state.get("conditions", [])):
        return None
    addresses = state.get("sandbox", {}).get("podIPs", [])
    if not addresses:
        return None
    try:
        ip = ipaddress.ip_address(addresses[0])
    except ValueError as exc:
        raise RuntimeError("Invalid sandbox Pod address") from exc
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        raise RuntimeError("Invalid sandbox Pod address")
    return f"[{ip}]" if ip.version == 6 else str(ip)


async def _resolve(name: str, *, photo_only: bool = False, uid: str | None = None) -> str:
    name = _claim_name(name, photo_only=photo_only)
    claim = await _api("GET", CLAIMS + "/" + name)
    host = _address(claim, name, uid)
    if not host:
        raise RuntimeError("Sandbox claim is not ready")
    return host


async def _admission(client: httpx.AsyncClient, claim_uid: str, queue: str) -> bool | None:
    """Return the admission state of the Workload belonging to this Claim's current Pod."""
    pods = await _api("GET", PODS, client=client,
                      params={"labelSelector": f"agents.x-k8s.io/claim-uid={claim_uid}"})
    for pod in pods["items"]:
        metadata = pod["metadata"]
        if metadata.get("deletionTimestamp"):
            continue
        if metadata.get("labels", {}).get("kueue.x-k8s.io/queue-name") != queue:
            raise RuntimeError("Sandbox Pod does not have the configured Kueue queue")
        pod_uid = metadata["uid"]
        workloads = await _api("GET", WORKLOADS, client=client,
                               params={"labelSelector": f"kueue.x-k8s.io/job-uid={pod_uid}"})
        for workload in workloads["items"]:
            wl_metadata = workload["metadata"]
            if wl_metadata.get("deletionTimestamp") or not any(
                ref.get("kind") == "Pod" and ref.get("uid") == pod_uid
                for ref in wl_metadata.get("ownerReferences", [])
            ):
                continue
            return any(c["type"] == "Admitted" and c["status"] == "True"
                       for c in workload.get("status", {}).get("conditions", []))
    return None


async def _wait_admitted(client: httpx.AsyncClient, name: str, uid: str, queue: str,
                         wait_seconds: int, on_queue: Callable[[bool], None] | None) -> dict:
    queued = False
    delay = 0.2
    try:
        async with asyncio.timeout(wait_seconds):
            while True:
                try:
                    claim = await _api("GET", f"{CLAIMS}/{name}", client=client)
                    _address(claim, name, uid)  # Confirm the Claim still exists and is ours.
                    admission = await _admission(client, uid, queue)
                except _APIError as exc:
                    if exc.status not in (429, 500, 502, 503, 504):
                        raise
                except httpx.TransportError:
                    pass
                else:
                    waiting = admission is False
                    if waiting != queued:
                        queued = waiting
                        if on_queue is not None:
                            on_queue(queued)
                    if admission is True:
                        return claim
                await asyncio.sleep(delay)
                delay = min(2, delay * 2)
    except TimeoutError as exc:
        raise TimeoutError(f"Kueue did not admit the sandbox within {wait_seconds} seconds") from exc


async def _wait_ready(client: httpx.AsyncClient, name: str, uid: str, claim: dict) -> None:
    if _address(claim, name, uid):
        return
    version = claim["metadata"].get("resourceVersion")
    delay = 0.2
    # Resume from the creation response so a fast Ready transition cannot be missed.
    while version:
        params = {"watch": "true", "fieldSelector": "metadata.name=" + name,
                  "resourceVersion": version, "timeoutSeconds": READY_SECONDS}
        try:
            async with client.stream("GET", CLAIMS, headers=_headers(), params=params,
                                     timeout=READY_SECONDS + 5) as stream:
                if not stream.is_success:
                    raise _APIError("WATCH", stream.status_code)
                async for line in stream.aiter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    obj = event["object"]
                    if event["type"] == "ERROR":
                        raise _APIError("WATCH", obj.get("code", 500))
                    if event["type"] == "DELETED":
                        raise RuntimeError("Sandbox claim was deleted")
                    if event["type"] in ("ADDED", "MODIFIED") and _address(obj, name, uid):
                        return
                    version = obj["metadata"]["resourceVersion"]
                    delay = 0.2
        except _APIError as exc:
            if exc.status == 403:
                break
            if exc.status == 410:
                # The server discarded this version. Refresh before opening a new stream.
                claim = await _api("GET", CLAIMS + "/" + name, client=client)
                if _address(claim, name, uid):
                    return
                version = claim["metadata"].get("resourceVersion")
            elif exc.status not in (429, 500, 502, 503, 504):
                raise
        except httpx.TransportError:
            # Only reconnect the read stream. Never replay the create request.
            pass
        await asyncio.sleep(delay)
        delay = min(2, delay * 2)

    # Older installations grant GET but not Watch. Avoid a fixed-rate polling loop.
    delay = 0.2
    while True:
        claim = await _api("GET", CLAIMS + "/" + name, client=client)
        if _address(claim, name, uid):
            return
        await asyncio.sleep(delay)
        delay = min(2, delay * 2)


async def _execute(host: str, command: str, timeout: float = 150) -> tuple[int, str]:
    # The generated proto and gRPC wheels are installed in the runtime image only.
    import grpc

    from . import process_pb2 as pb

    async with grpc.aio.insecure_channel(host + ":9090", options=[("grpc.enable_http_proxy", 0)]) as channel:
        execute = channel.unary_unary(
            "/process.v1.ProcessService/Execute", request_serializer=pb.ExecuteRequest.SerializeToString,
            response_deserializer=pb.ExecuteResponse.FromString)
        result = await execute(pb.ExecuteRequest(config=pb.ProcessConfig(command=["/bin/sh", "-c", command])),
                               timeout=timeout)
    return result.exit_code, "\n".join(filter(None, (result.stdout.decode(errors="replace"),
                                                   result.stderr.decode(errors="replace"))))


async def run_mcp(sandbox_id: str, command: str) -> tuple[int, str]:
    """Resolve a current, owned photo Claim through the MCP Pod's GET-only grant."""
    host = await _resolve(sandbox_id, photo_only=True)
    return await _execute(host, command)


async def _delete(name: str, expected_uid: str | None = None) -> bool:
    name = _claim_name(name)
    path = CLAIMS + "/" + name
    claim = await _api("GET", path, missing=True)
    if claim is None:
        return False
    if not _owned(claim, name):
        raise RuntimeError("Refusing to delete a sandbox owned by another application")
    uid = claim["metadata"].get("uid")
    if not uid:
        raise RuntimeError("Sandbox claim has no UID")
    if expected_uid and uid != expected_uid:
        return False
    await _api("DELETE", path, {"preconditions": {"uid": uid}}, missing=True)
    return True


async def sweep(settings) -> int:
    """Only the single photo application sweeps its own leftover Claims."""
    result = await _api("GET", CLAIMS, params={
        "labelSelector": "ail.owner=demo-app,app.kubernetes.io/managed-by=" + MANAGED})
    deleted = 0
    for claim in result.get("items", []):
        name = claim.get("metadata", {}).get("name", "")
        if NAME.fullmatch(name) and name.startswith("ail-photo-") and _owned(claim, name):
            deleted += await _delete(name, claim["metadata"].get("uid"))
    return deleted


async def health(settings) -> str:
    name = KUEUE_POOL if getattr(settings, "kueue_queue", "") else POOL
    pool = await _api("GET", API + "/sandboxwarmpools/" + name)
    if pool.get("metadata", {}).get("name") != name:
        raise RuntimeError("Agent Sandbox pool is unavailable")
    return "Kubernetes Agent Sandbox pool answers"


def _file(path: str) -> str:
    if not isinstance(path, str) or not path.startswith("/work/") or "\x00" in path:
        raise ValueError("Sandbox files must be beneath /work")
    relative = path[len("/work/"):]
    if not relative or any(part in ("..", ".", "") for part in relative.split("/")):
        raise ValueError("Invalid sandbox file path")
    return quote(str(PurePosixPath(relative)), safe="/")


class K8sSandbox:
    def __init__(self, settings) -> None:
        self.settings = settings
        self._id: str | None = None
        self._uid: str | None = None

    @property
    def id(self) -> str:
        if self._id is None:
            raise RuntimeError("Sandbox has not been created")
        return self._id

    async def create(self, *, owner: str = "demo-app", on_queue: Callable[[bool], None] | None = None) -> str:
        if self._id is not None:
            raise RuntimeError("Sandbox has already been created")
        if owner not in OWNERS:
            raise ValueError("Unsupported sandbox owner")
        self._id = "ail-" + OWNERS[owner] + "-" + secrets.token_hex(12)
        queue = getattr(self.settings, "kueue_queue", "")
        wait_seconds = self.settings.kueue_wait_seconds if queue else 0
        pool = KUEUE_POOL if queue else POOL
        deadline = datetime.now(UTC) + timedelta(seconds=TTL_SECONDS + wait_seconds)
        claim = {"apiVersion": "extensions.agents.x-k8s.io/v1beta1", "kind": "SandboxClaim",
                 "metadata": {"name": self.id, "labels": {"ail.owner": owner,
                              "app.kubernetes.io/managed-by": MANAGED}},
                 "spec": {"warmPoolRef": {"name": pool}, "lifecycle": {
                     "shutdownTime": deadline.strftime("%Y-%m-%dT%H:%M:%SZ"), "shutdownPolicy": "Delete"}}}
        try:
            async with _client() as client:
                try:
                    created = await _api("POST", CLAIMS, claim, client=client)
                except _APIError as exc:
                    # A 409 identifies an existing Claim. Never roll it back.
                    if exc.status == 409:
                        self._id = None
                    raise
                self._uid = created["metadata"]["uid"]
                if not self._uid:
                    raise RuntimeError("Sandbox claim has no UID")
                if queue:
                    created = await _wait_admitted(client, self.id, self._uid, queue, wait_seconds, on_queue)
                async with asyncio.timeout(READY_SECONDS):
                    await _wait_ready(client, self.id, self._uid, created)
            return self.id
        except BaseException:
            # A POST timeout may still have created the Claim. Its random name is known.
            with suppress(Exception):
                await self.destroy()
            raise

    async def put(self, path: str, data: bytes, retries: int = RETRIES) -> None:
        relative = _file(path)
        attempts = max(1, min(retries, RETRIES))
        for attempt in range(attempts):
            try:
                host = await _resolve(self.id, uid=self._uid)
                async with httpx.AsyncClient(trust_env=False, timeout=30, follow_redirects=False) as client:
                    response = await client.put(f"http://{host}:8080/v1/files/{relative}", content=data,
                                                headers={"Content-Type": "application/octet-stream"})
                    response.raise_for_status()
                return
            except (httpx.TransportError, httpx.HTTPStatusError):
                if attempt == attempts - 1:
                    raise
                await asyncio.sleep(1.5)

    async def get(self, path: str) -> bytes | None:
        relative = _file(path)
        host = await _resolve(self.id, uid=self._uid)
        async with httpx.AsyncClient(trust_env=False, timeout=30, follow_redirects=False) as client:
            response = await client.get(f"http://{host}:8080/v1/files/{relative}")
            if response.status_code == 404:
                return None
            return response.raise_for_status().content

    async def run(self, command: str) -> tuple[int, str]:
        host = await _resolve(self.id, uid=self._uid)
        timeout = min(180, max(1, float(self.settings.agent_timeout_seconds)))
        return await _execute(host, command, timeout)

    async def destroy(self) -> None:
        if self._id is not None:
            await _delete(self.id, self._uid)
            self._id = self._uid = None
