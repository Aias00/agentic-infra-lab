"""One trial at a time in a disposable Pod. Only the wait arm delays the finish RPC."""
import asyncio
from dataclasses import replace
from functools import partial
import hashlib
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import time
from unittest.mock import patch

import httpx
from PIL import Image

from ail_demo import agent, gateway, sandboxes, testcard
from ail_demo.config import Settings
from ail_demo.imaging.stub import StubBackend
from ail_demo.model_usage import ModelProxy
from ail_demo.pi_runtime import PiRuntime
from ail_demo.state import State
from ail_demo.telemetry import Telemetry
from ail_demo.worker import Worker


def emit(**row):
    print("RESULT " + json.dumps(row), flush=True)


def milliseconds(start):
    return round((time.monotonic() - start) * 1000)


class PollingWorker(Worker):
    """Keep the original polling control even on images that now wait by default."""

    async def _wait_for_edit(self, job_id: str, sandbox_id: str) -> None:
        pass


class WaitingPi(PiRuntime):
    """Provide the experimental wait for older images without the worker hook."""

    def __init__(self, *args, job, **kwargs):
        super().__init__(*args, **kwargs)
        self.job = job

    async def _call(self, call, on_step):
        args = call["args"]
        if (call["name"] == "sandbox_command_run" and self._allowed(call["name"], args)
                and args["command"] == "finish" and self.job.edit_task is not None):
            if self.job.id != self.job_id or self.job.sandbox_id != self.sandbox_id:
                raise RuntimeError("Edit belongs to another job")
            started = time.monotonic()
            await asyncio.shield(self.job.edit_task)
            self.job.timings["wait"] = self.job.timings.get("wait", 0) + milliseconds(started)
            if not self.job.edited:
                raise RuntimeError("Image edit failed")
        await super()._call(call, on_step)


class TrialSandbox(sandboxes.JobSandbox):
    async def create(self):
        # An application restart sweeps its own (demo-app) sandboxes.
        return await super().create(owner=os.environ["AB_NAME"])


class DelayedEdit(StubBackend):
    """Same photo transformation and delay regardless of the model's wording."""

    def __init__(self, delay_ms):
        super().__init__()
        self.delay_ms = delay_ms
        self.count = 0

    async def edit(self, image, prompt):
        self.count += 1
        await asyncio.sleep(self.delay_ms / 1000)
        return await super().edit(image, "space")


async def trial(conf, relay, context, delay_ms, index, position, arm):
    state = State(conf)
    backend = DelayedEdit(delay_ms)
    worker_type = PollingWorker if arm == "poll" else Worker
    worker = worker_type(conf, state, backend, Telemetry(conf), relay)
    job = state.submit(conf.theme("space").instruction, "space", testcard.draw())
    await state.queue.get()
    context["worker"] = worker
    legacy_wait = arm == "wait" and not hasattr(worker, "_wait_for_edit")
    factory = partial(WaitingPi, job=job) if legacy_wait else agent.new_runtime
    started = time.monotonic()
    try:
        with (patch.object(agent, "new_runtime", factory),
              patch.object(sandboxes, "job_sandbox", TrialSandbox)):
            await worker.run_job(job)
    finally:
        context.pop("worker", None)
        await worker.telemetry.http.aclose()
    elapsed = milliseconds(started)
    size = digest = None
    if job.status == "done":
        path = conf.data_dir / "images" / f"{job.id}.jpg"
        with Image.open(path) as result:
            result.load()
            size = result.size
            digest = hashlib.sha256(result.convert("RGB").tobytes()).hexdigest()
    tools = []
    for step in job.steps:
        if step["tool"] == "image_edit_image":
            tools.append("edit")
        elif step["tool"] == "sandbox_command_run":
            tools.append(step["detail"])
    calls = []
    for call in job.model_usage:
        if call["model"] != conf.model:
            raise RuntimeError("Model changed during trial")
        calls.append({k: call[k] for k in ("ok", "ttft_ms", "input_tokens", "output_tokens",
                                           "total_tokens", "cached_tokens") if k in call})
    emit(index=index, position=position, arm=arm, status=job.status, by=job.finished_by,
         attempts=job.attempts, tools=tools, edit_count=backend.count, calls=calls,
         dimensions=size, rgb_sha256=digest, elapsed_ms=elapsed, visible_ms=job.timings.get("picture"),
         sandbox_ms=job.timings.get("sandbox"), agent_ms=job.timings.get("agent"),
         image_ms=job.timings.get("image_model"), wait_ms=job.timings.get("wait", 0))


async def wait_for_tools(cfg):
    # The Service can lag the Pod's readiness probe. Retry discovery only, never a job.
    for attempt in range(10):
        try:
            tools = await gateway.list_tools(cfg.gateway_url, cfg.mcp_agent_key,
                                             traceparent=None, mcp_path="/mcp")
        except (RuntimeError, httpx.TransportError):
            if attempt == 9:
                raise
            await asyncio.sleep(2)
            continue
        if {t["name"] for t in tools} != {"sandbox_command_run", "image_edit_image"}:
            raise RuntimeError("Unexpected MCP tools")
        return


async def main():
    from servers import photo_app, service

    cfg = Settings()
    if (cfg.warm or cfg.harness != "pi" or cfg.sandbox_backend != "opensandbox"
            or cfg.model_gateway != "hiroute" or cfg.image_backend != "stub"):
        raise RuntimeError("Expected cold Pi with OpenSandbox, HiRoute and the delayed stub")
    cfg = replace(cfg, gateway_url=cfg.gateway_url.rstrip("/") + "/" + os.environ["AB_NAME"],
                  mcp_agent_key=os.environ["AB_AGENT"], mcp_operator_key=os.environ["AB_OPERATOR"])
    rounds, delay = int(os.environ["AGENT_ROUNDS"]), int(os.environ["EDIT_DELAY_MS"])
    context = {}
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        relay = ModelProxy.for_settings(cfg, client)
        servers = [service(photo_app(context)), relay.server()]
        tasks = [asyncio.create_task(server.serve()) for server in servers]
        try:
            async with asyncio.timeout(180):
                while not all(s.started for s in servers) or not Path("/tmp/mcp-start").exists():
                    await asyncio.sleep(.2)
            await wait_for_tools(cfg)
            pi = json.loads(Path("/app/node_modules/@earendil-works/pi-agent-core/package.json").read_text())
            emit(kind="setup", model=cfg.model, pi=pi["version"], opensandbox=version("opensandbox"),
                 rounds=rounds, backend="stub", delay_ms=delay, warm=False,
                 card_sha256=hashlib.sha256(testcard.draw()).hexdigest())
            for index in range(rounds):
                order = ("poll", "wait") if index % 2 == 0 else ("wait", "poll")
                for position, arm in enumerate(order):
                    await trial(cfg, relay, context, delay, index, position, arm)
        finally:
            for server in servers:
                server.should_exit = True
            await asyncio.gather(*tasks)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main())
    except Exception as exc:
        emit(kind="failure", error=type(exc).__name__)
        raise SystemExit(1)
