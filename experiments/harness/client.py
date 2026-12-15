"""Executed only in the disposable client Pod, with one active workflow at a time."""
import asyncio
import dataclasses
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
from ail_demo import agent, gateway, i18n, release_console, testcard
from ail_demo.config import Settings
from ail_demo.imaging import make_backend
from ail_demo.model_usage import ModelProxy
from ail_demo.state import State
from ail_demo.telemetry import Telemetry
from ail_demo.worker import Worker
from servers import photo_app, service

MODEL = "hiroute-kubernetes-fixed-native"
SHORT = "\nGive the finding, supporting evidence and next action in at most three short sentences."
PHOTO_TOOLS = ["sandbox_command_run", "image_edit_image", "sandbox_command_run"]


def emit(**fields):
    print("RESULT " + json.dumps(fields), flush=True)


def ms(start):
    return round((time.monotonic() - start) * 1000)


class Relay(ModelProxy):
    """Equalize output budgets at the relay. Never persist request or response text."""
    sent = 0

    async def forward(self, request):
        body = await request.json()
        if body.get("model") != MODEL or not body.get("stream") or self.sent >= self.limit:
            raise RuntimeError("Unexpected model request or experiment budget exhausted")
        self.sent += 1
        if self.row.get("first_request_ms") is None:
            self.row["first_request_ms"] = ms(self.created)
        body.pop("max_completion_tokens", None)
        body["max_tokens"] = 256 if self.row["task"] == "photo" else 768
        return await super().forward(request)


async def trial(config, relay, context, index, harness, task, position):
    conf = dataclasses.replace(config, harness=harness)
    row = relay.row = dict(index=index, harness=harness, task=task, position=position,
                           goal=False, status="failed", tools=[], runtime_ms=[], calls=[])
    factory = agent.new_runtime

    def instrument(*args, **kwargs):
        # Pi appends this instruction in its adapter. Supply it to DeepSeek as well.
        if task == "diagnose" and harness == "deepseek":
            kwargs["system_prompt"] += SHORT
        if not row["runtime_ms"]:
            relay.created = time.monotonic()
        runtime = factory(*args, **kwargs)
        start = runtime.start

        async def timed():
            began = time.monotonic()
            try:
                return await start()
            finally:
                row["runtime_ms"].append(ms(began))
        runtime.start = timed
        return runtime

    if task == "photo":
        state = State(conf)
        backend = make_backend(conf)
        assert backend.name == "stub" and not backend.real
        worker = Worker(conf, state, backend, Telemetry(conf), relay)
        context["worker"] = worker
        telemetry = worker.telemetry
        job = state.submit(conf.theme("space").instruction, "space", testcard.draw())
        await state.queue.get()
    else:
        console = release_console.Console(conf, relay)
        telemetry = console.telemetry
        job = release_console.Run("zh")
        question = i18n.table("zh")["rollout.question"]
    started = time.monotonic()
    try:
        with patch.object(agent, "new_runtime", instrument):
            if task == "photo":
                await worker.run_job(job)
                row.update(elapsed_ms=ms(started), status=job.status, by=job.finished_by,
                           attempts=job.attempts, visible_ms=job.timings.get("picture"),
                           agent_ms=job.timings.get("agent"), sandbox_ms=job.timings.get("sandbox"),
                           tools=[s["tool"] for s in job.steps])
                if job.status == "done":
                    with Image.open(conf.data_dir / "images" / f"{job.id}.jpg") as pic:
                        row["dimensions"] = list(pic.size)
                        pic.verify()
                    row["goal"] = job.finished_by == "agent" and row["dimensions"] == [1008, 672]
            else:
                await console.diagnose(job, question)
                stages = {s["kind"]: s["ms"] for s in job.timeline()}
                proposal = job.proposal or {}
                row.update(elapsed_ms=ms(started), status=job.state, tools=job.steps,
                           port=[proposal.get("before"), proposal.get("after")],
                           agent_ms=stages.get("diagnose"), sandbox_ms=stages.get("sandbox"),
                           reminder="retry" in stages)
                row["goal"] = bool(job.state == "awaiting_confirmation" and row["port"] == [8081, 8080]
                                   and job.report.get("probe_mismatch"))
    except Exception as exc:
        row.update(elapsed_ms=ms(started), error=type(exc).__name__)
    finally:
        context.pop("worker", None)
        await telemetry.http.aclose()
    for call in job.model_usage:
        assert call["model"] == MODEL
        row["calls"].append({k: call[k] for k in ("ok", "ttft_ms", "input_tokens", "output_tokens",
                                                 "total_tokens", "cached_tokens") if k in call})
    emit(**row)
    return row


async def main():
    conf = Settings()
    assert not conf.warm and conf.sandbox_backend == "opensandbox" and conf.image_backend == "stub"
    assert conf.model_gateway == "hiroute" and conf.model == MODEL
    conf = dataclasses.replace(conf, gateway_url=conf.gateway_url.rstrip("/") + "/" + os.environ["AB_NAME"],
                               mcp_agent_key=os.environ["AB_AGENT"], mcp_operator_key=os.environ["AB_OPERATOR"])
    rounds = int(os.environ["AGENT_ROUNDS"])
    context = {}
    async with httpx.AsyncClient(timeout=90, trust_env=False) as client:
        relay = Relay.for_settings(conf, client)
        relay.limit = rounds * 20
        servers = [service(photo_app(context)), relay.server()]
        tasks = [asyncio.create_task(s.serve()) for s in servers]
        try:
            async with asyncio.timeout(100):
                while not all(s.started for s in servers) or not Path("/tmp/mcp-start").exists():
                    await asyncio.sleep(.2)
            for path, expected in (("/mcp", set(PHOTO_TOOLS)), ("/release/mcp", {"deployment", "pods", "events", "endpoints"})):
                tools = await gateway.list_tools(conf.gateway_url, conf.mcp_agent_key, traceparent=None, mcp_path=path)
                assert {tool["name"] for tool in tools} == expected
            pi_version = json.loads(Path("/app/node_modules/@earendil-works/pi-agent-core/package.json").read_text())["version"]
            emit(kind="setup", model=conf.model, deepseek=version("deepseek-harness-sdk"), pi=pi_version,
                 opensandbox=version("opensandbox"), warm=False, rounds=rounds,
                 card_sha256=hashlib.sha256(testcard.draw()).hexdigest())
            for index in range(rounds):
                order = ("deepseek", "pi") if index % 2 == 0 else ("pi", "deepseek")
                for task in ("photo", "diagnose"):
                    pair = []
                    for position, harness in enumerate(order):
                        pair.append(await trial(conf, relay, context, index, harness, task, position))
                    if not any(row["calls"] and any(c["ok"] for c in row["calls"]) for row in pair):
                        raise RuntimeError("No successful model calls on either side")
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
