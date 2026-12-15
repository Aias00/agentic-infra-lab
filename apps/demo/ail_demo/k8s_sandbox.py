"""Claims and sandboxd access for the lab's Kubernetes Agent Sandbox backend."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import secrets
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx

NAMESPACE = "ail-agent-sandbox"
POOL = "ail"
API = f"/apis/extensions.agents.x-k8s.io/v1beta1/namespaces/{NAMESPACE}"
CLAIMS = API + "/sandboxclaims"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
MANAGED = "ail-demo"
OWNERS = {"demo-app": "photo", "release-console": "release"}
NAME = re.compile(r"ail-(photo|release)-[0-9a-f]{24}\Z")
RETRIES = 8
TTL_SECONDS = 1800
READY_SECONDS = 120


async def _api(method: str, path: str, body=None, *, missing: bool = False, params=None):
    """Read the projected token for each request, including after token rotation."""
    headers = {"Authorization": "Bearer " + (SERVICE_ACCOUNT / "token").read_text().strip()}
    tls = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    async with httpx.AsyncClient(base_url="https://kubernetes.default.svc", verify=tls,
                                 trust_env=False, timeout=15, follow_redirects=False) as client:
        response = await client.request(method, path, headers=headers, json=body, params=params)
    if missing and response.status_code == 404:
        return None
    if response.is_error:
        # Avoid echoing tokens, response bodies or endpoint details into a page error.
        raise RuntimeError(f"Agent Sandbox API {method} failed with HTTP {response.status_code}")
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
    role = "demo-app" if NAME.fullmatch(name)[1] == "photo" else "release-console"
    return (metadata.get("name") == name and labels.get("ail.owner") == role
            and labels.get("app.kubernetes.io/managed-by") == MANAGED)


async def _resolve(name: str, *, photo_only: bool = False) -> tuple[dict, str]:
    name = _claim_name(name, photo_only=photo_only)
    claim = await _api("GET", CLAIMS + "/" + name)
    if not _owned(claim, name) or claim["metadata"].get("deletionTimestamp"):
        raise RuntimeError("Sandbox claim is not owned by this application")
    state = claim.get("status", {})
    if not any(c.get("type") == "Ready" and c.get("status") == "True"
               for c in state.get("conditions", [])):
        raise RuntimeError("Sandbox claim is not ready")
    addresses = state.get("sandbox", {}).get("podIPs", [])
    if not addresses:
        raise RuntimeError("Ready sandbox claim has no Pod address")
    try:
        ip = ipaddress.ip_address(addresses[0])
    except ValueError as exc:
        raise RuntimeError("Invalid sandbox Pod address") from exc
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        raise RuntimeError("Invalid sandbox Pod address")
    return claim, f"[{ip}]" if ip.version == 6 else str(ip)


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
    _, host = await _resolve(sandbox_id, photo_only=True)
    return await _execute(host, command)


async def _delete(name: str) -> bool:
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
            deleted += await _delete(name)
    return deleted


async def health(settings) -> str:
    pool = await _api("GET", API + "/sandboxwarmpools/" + POOL)
    if pool.get("metadata", {}).get("name") != POOL:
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
    def __init__(self, settings):
        self.settings = settings
        self._id: str | None = None

    @property
    def id(self) -> str:
        if self._id is None:
            raise RuntimeError("Sandbox has not been created")
        return self._id

    async def create(self, *, owner: str = "demo-app") -> str:
        if self._id is not None:
            raise RuntimeError("Sandbox has already been created")
        if owner not in OWNERS:
            raise ValueError("Unsupported sandbox owner")
        self._id = "ail-" + OWNERS[owner] + "-" + secrets.token_hex(12)
        deadline = datetime.now(timezone.utc) + timedelta(seconds=TTL_SECONDS)
        claim = {"apiVersion": "extensions.agents.x-k8s.io/v1beta1", "kind": "SandboxClaim",
                 "metadata": {"name": self.id, "labels": {"ail.owner": owner,
                              "app.kubernetes.io/managed-by": MANAGED}},
                 "spec": {"warmPoolRef": {"name": POOL}, "lifecycle": {
                     "shutdownTime": deadline.strftime("%Y-%m-%dT%H:%M:%SZ"), "shutdownPolicy": "Delete"}}}
        try:
            await _api("POST", CLAIMS, claim)
            async with asyncio.timeout(READY_SECONDS):
                while True:
                    state = await _api("GET", CLAIMS + "/" + self.id)
                    if any(c.get("type") == "Ready" and c.get("status") == "True"
                           for c in state.get("status", {}).get("conditions", [])):
                        await _resolve(self.id)
                        return self.id
                    await asyncio.sleep(.2)
        except BaseException:
            # A POST timeout may still have created the Claim. Its random name is known.
            try:
                await self.destroy()
            except Exception:
                pass
            raise

    async def put(self, path: str, data: bytes, retries: int = RETRIES) -> None:
        relative = _file(path)
        for attempt in range(max(1, min(retries, RETRIES))):
            try:
                _, host = await _resolve(self.id)
                async with httpx.AsyncClient(trust_env=False, timeout=30, follow_redirects=False) as client:
                    response = await client.put(f"http://{host}:8080/v1/files/{relative}", content=data,
                                                headers={"Content-Type": "application/octet-stream"})
                    response.raise_for_status()
                return
            except (httpx.TransportError, httpx.HTTPStatusError):
                if attempt == max(1, min(retries, RETRIES)) - 1:
                    raise
                await asyncio.sleep(1.5)

    async def get(self, path: str) -> bytes | None:
        relative = _file(path)
        _, host = await _resolve(self.id)
        async with httpx.AsyncClient(trust_env=False, timeout=30, follow_redirects=False) as client:
            response = await client.get(f"http://{host}:8080/v1/files/{relative}")
            if response.status_code == 404:
                return None
            return response.raise_for_status().content

    async def run(self, command: str) -> tuple[int, str]:
        _, host = await _resolve(self.id)
        timeout = min(180, max(1, float(self.settings.agent_timeout_seconds)))
        return await _execute(host, command, timeout)

    async def destroy(self) -> None:
        if self._id is not None:
            await _delete(self.id)
            self._id = None
