"""One sandbox per job, selected by the deployment (docs/demo.md, section 3).

Creating, filling and deleting sandboxes is the application's work, not a tool call.
Every sandbox gets the gateway's egress listener as its HTTP proxy, by address, because
sandboxes have no DNS.
"""
from __future__ import annotations

import asyncio
import socket
from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from opensandbox import Sandbox
    from .k8s_sandbox import K8sSandbox

from .config import Settings

# Every sandbox this application creates carries this, so that a new instance can find
# and delete what an earlier one left behind (a sandbox started ahead outlives a restart).
OWNED = {"ail.owner": "demo-app"}


def job_sandbox(settings: Settings) -> JobSandbox | K8sSandbox:
    if settings.sandbox_backend == "agent-sandbox":
        from .k8s_sandbox import K8sSandbox
        return K8sSandbox(settings)
    return JobSandbox(settings)


async def sweep(settings: Settings) -> int:
    """Deletes this application's sandboxes left from an earlier instance. Called once at
    start, before anything is created: with one replica, every one found is left over."""
    if settings.sandbox_backend == "agent-sandbox":
        from .k8s_sandbox import sweep as sweep_claims
        return await sweep_claims(settings)
    from opensandbox import SandboxManager
    from opensandbox.config import ConnectionConfig
    from opensandbox.models.sandboxes import SandboxFilter

    config = ConnectionConfig(api_key=settings.sandbox_api_key, domain=settings.sandbox_domain,
                              use_server_proxy=True, request_timeout=timedelta(seconds=30))
    manager = await SandboxManager.create(config)
    try:
        found = await manager.list_sandbox_infos(SandboxFilter(metadata=OWNED, page_size=100))
        for info in found.sandbox_infos:
            try:
                await manager.kill_sandbox(info.id)
            except Exception:
                pass
        return len(found.sandbox_infos)
    finally:
        await manager.close()


RETRIES = 8  # a command right after create can fail (docs/compatibility.md, M8)


class JobSandbox:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.sandbox: Sandbox | None = None

    @property
    def id(self) -> str:
        assert self.sandbox is not None
        return self.sandbox.id

    async def create(self, *, owner: str = OWNED["ail.owner"]) -> str:
        from opensandbox import Sandbox
        from opensandbox.config import ConnectionConfig

        address = await asyncio.to_thread(socket.gethostbyname, self.settings.egress_host)
        proxy = f"http://{address}:3128"
        config = ConnectionConfig(api_key=self.settings.sandbox_api_key, domain=self.settings.sandbox_domain,
                                  use_server_proxy=True, request_timeout=timedelta(seconds=120))
        self.sandbox = await Sandbox.create(
            self.settings.sandbox_image, entrypoint=["sleep", "2100"], metadata={"ail.owner": owner},
            env={"http_proxy": proxy, "https_proxy": proxy, "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy},
            resource={"cpu": "1", "memory": "512Mi"},
            # Half an hour: a sandbox started ahead waits for its job (worker.MAX_PREPARED_AGE is shorter).
            timeout=timedelta(minutes=30),
            ready_timeout=timedelta(seconds=120), connection_config=config)
        return self.sandbox.id

    async def _retry(self, call, retries: int = RETRIES):
        last: Exception | None = None
        for _ in range(retries):
            try:
                return await call()
            except Exception as exc:
                last = exc
                if retries > 1:
                    await asyncio.sleep(1.5)
        raise RuntimeError(f"sandbox not reachable: {last}")

    async def put(self, path: str, data: bytes, retries: int = RETRIES) -> None:
        await self._retry(lambda: self.sandbox.files.write_file(path, data), retries)

    async def get(self, path: str) -> bytes | None:
        try:
            return await self.sandbox.files.read_bytes(path)
        except Exception:
            return None

    async def run(self, command: str) -> tuple[int, str]:
        execution = await self._retry(lambda: self.sandbox.commands.run(command))
        text = "\n".join(m.text for m in execution.logs.stdout + execution.logs.stderr)
        return (execution.exit_code or 0), text

    async def destroy(self) -> None:
        if self.sandbox is None:
            return
        try:
            await self.sandbox.kill()
            await self.sandbox.close()
        except Exception:
            pass
        self.sandbox = None
