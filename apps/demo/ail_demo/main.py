"""Entry point: the web application on 8080 and the `edit_image` MCP tool on 8081."""
from __future__ import annotations

import asyncio
import logging

import httpx
import uvicorn
from mcp.server.mcpserver import MCPServer

from . import web
from .config import Settings
from .telemetry import Telemetry
from .imaging import make_backend
from .model_usage import ModelProxy
from .state import State
from .worker import Worker


def tool_app(worker: Worker):
    server = MCPServer("image", instructions="Edits the current job's photo with the image model.")

    if worker.settings.max_concurrent_jobs > 1:
        @server.tool()
        async def edit_image(prompt: str, job_id: str) -> dict:
            """Start the edit of a job's photo by the image model. Returns at once; the edit runs on.

            prompt: one English sentence saying what to change.
            job_id: the job_id from your instructions.
            """
            return await worker.edit_image(prompt, job_id or None)
    else:
        # One job at a time: the tool finds the job itself. A job_id parameter that the
        # model has no value for it fills with something else (the sandbox id, 34 tokens).
        @server.tool()
        async def edit_image(prompt: str) -> dict:
            """Start the edit of the photo by the image model. Returns at once; the edit runs on.

            prompt: one English sentence saying what to change.
            """
            return await worker.edit_image(prompt, None)

    return server.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")


async def serve() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # httpx logs every request's URL at INFO; the image provider's result URLs are signed.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # The application asks the sandbox for files that may not be there yet; the SDK logs each miss with a traceback.
    logging.getLogger("opensandbox").setLevel(logging.CRITICAL)
    settings = Settings()
    backend = make_backend(settings)
    state = State(settings)
    state.backend_name, state.backend_real, state.backend_mode = backend.name, backend.real, backend.mode
    tele = Telemetry(settings)
    log = logging.getLogger("ail")
    log.info("image backend: %s, mode %s (%s)%s", backend.name, backend.mode,
             "real provider" if backend.real else "STUB, no image model",
             f"; if it refuses or fails: {backend.fallback.name}" if getattr(backend, "fallback", None) else "")
    log.info("jobs at once: %d; tracing: %s", settings.max_concurrent_jobs, "on" if settings.jaeger_url else "off")
    async with httpx.AsyncClient(timeout=settings.agent_timeout_seconds, trust_env=False) as client:
        proxy = ModelProxy.for_settings(settings, client)
        worker = Worker(settings, state, backend, tele, proxy)
        servers = [proxy.server(),
                   uvicorn.Server(uvicorn.Config(web.build(settings, state, worker, tele), host="0.0.0.0", port=8080, log_level="warning")),
                   uvicorn.Server(uvicorn.Config(tool_app(worker), host="0.0.0.0", port=8081, log_level="warning"))]
        await asyncio.gather(*(s.serve() for s in servers), worker.run_forever())


if __name__ == "__main__":
    asyncio.run(serve())
