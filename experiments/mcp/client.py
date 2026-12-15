"""Run the existing two demo workflows with only the MCP destination varied."""
import asyncio
import dataclasses
import json
import logging
import os
from pathlib import Path
import time

import httpx
from PIL import Image

from ail_demo import i18n, release_console, sandboxes, testcard
from ail_demo.config import Settings
from ail_demo.imaging import make_backend
from ail_demo.model_usage import ModelProxy
from ail_demo.state import State
from ail_demo.telemetry import Telemetry
from ail_demo.worker import Worker

from measure import benchmark, order
from servers import photo_app, service


def emit(**fields):
    print("RESULT " + json.dumps(fields), flush=True)


def endpoints(settings):
    env = os.environ
    name = env["AB_NAME"]
    gateway = settings.gateway_url.rstrip("/") + "/" + name
    routes = {
        "gateway": {tool: (gateway + path, env["AB_AGENT"], env["AB_OPERATOR"])
                    for tool, path in (("photo", "/mcp"), ("release", "/release/mcp"))},
        "direct": {
            "photo": (f"http://{name}.demo.svc.cluster.local:18081/mcp", env["PHOTO_AGENT"], env["PHOTO_OPERATOR"]),
            "release": (f"http://{name}.release-demo.svc.cluster.local:18081/release/mcp", env["READER_AGENT"], env["PHOTO_OPERATOR"]),
        },
    }
    if env.get("HIGRESS_MODE"):
        proxy = f"http://{name}-hg.inference.svc.cluster.local"
        routes["higress"] = {
            "photo": (proxy + ":18081/mcp", env["PHOTO_AGENT"], env["PHOTO_OPERATOR"]),
            "release": (proxy + ":18082/release/mcp", env["READER_AGENT"], env["PHOTO_OPERATOR"]),
        }
    return routes


def usage(calls):
    return {"calls": len(calls), "ok_calls": sum(c["ok"] for c in calls),
            "tokens": sum(c["total_tokens"] for c in calls) if calls and all("total_tokens" in c for c in calls) else None,
            "input_tokens": sum(c.get("input_tokens", 0) for c in calls)}


async def workflow(settings, proxy, context, mode, endpoint, route, index):
    url, agent, operator = route
    path = "/mcp" if endpoint == "photo" else "/release/mcp"
    conf = dataclasses.replace(settings, gateway_url=url.removesuffix(path), mcp_agent_key=agent,
                               mcp_operator_key=operator)
    row = dict(kind="demo", mode=mode, endpoint=endpoint, index=index, ok=False)
    telemetry = None
    start = time.monotonic()
    try:
        if endpoint == "photo":
            state = State(conf)
            backend = make_backend(conf)
            assert backend.name == "stub" and not backend.real
            worker = Worker(conf, state, backend, Telemetry(conf), proxy)
            telemetry = worker.telemetry
            context["worker"] = worker
            theme = conf.theme("space")
            job = state.submit(theme.instruction, "space", testcard.draw())
            await state.queue.get()
            start = time.monotonic()
            await worker.run_job(job)
            tools = [s["tool"] for s in job.steps]
            if job.status == "done":
                with Image.open(conf.data_dir / "images" / f"{job.id}.jpg") as pic:
                    pic.verify()
            row.update(status=job.status, by=job.finished_by, attempts=job.attempts,
                       tools=tools, visible_ms=job.timings.get("picture"), sandbox_ms=job.timings.get("sandbox"),
                       ok=job.status == "done" and job.finished_by == "agent", **usage(job.model_usage))
        else:
            console = release_console.Console(conf, proxy)
            telemetry = console.telemetry
            run = release_console.Run("zh")
            start = time.monotonic()
            await console.diagnose(run, i18n.table("zh")["rollout.question"])
            proposal = run.proposal or {}
            ports = [proposal.get("before"), proposal.get("after")]
            row.update(status=run.state, tools=run.steps, port=ports,
                       sandbox_ms=next((s["ms"] for s in run.timeline() if s["kind"] == "sandbox"), None),
                       ok=run.state == "awaiting_confirmation" and ports == [8081, 8080], **usage(run.model_usage))
    except Exception as exc:
        row["error"] = type(exc).__name__
    finally:
        context.pop("worker", None)
        if telemetry:
            await telemetry.http.aclose()
    row["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    if row.get("ok") and (not row.get("calls") or row.get("calls") != row.get("ok_calls")):
        row["ok"] = False
    emit(**row)


async def main():
    conf = Settings()
    assert not conf.warm and conf.sandbox_backend == "opensandbox"
    if int(os.environ["AGENT_ROUNDS"]):
        assert conf.model_gateway == "hiroute"
    assert conf.image_backend == "stub"
    routes = endpoints(conf)
    context = {}
    async with httpx.AsyncClient(timeout=conf.agent_timeout_seconds, trust_env=False) as client:
        proxy = ModelProxy.for_settings(conf, client)
        servers = [service(photo_app(context)), proxy.server()]
        tasks = [asyncio.create_task(s.serve()) for s in servers]
        try:
            async with asyncio.timeout(120):
                while not all(s.started for s in servers):
                    await asyncio.sleep(.1)
                emit(kind="ready", model=conf.model if int(os.environ["AGENT_ROUNDS"]) else None,
                     higress=os.environ.get("HIGRESS_MODE"))
                while not Path("/tmp/mcp-start").exists():
                    await asyncio.sleep(.2)
            probe = sandboxes.job_sandbox(conf)
            context["probe"] = probe
            try:
                await probe.create(owner="ail-mcp-probe")
                passed = await benchmark(routes, probe.id, int(os.environ["RPC_ROUNDS"]), emit)
                if not passed or context.get("unexpected_edit"):
                    raise RuntimeError("MCP contract or timing probe failed")
            finally:
                context.pop("probe", None)
                await probe.destroy()
            for index in range(int(os.environ["AGENT_ROUNDS"])):
                for mode in order(routes, index):
                    for endpoint in ("photo", "release"):
                        await workflow(conf, proxy, context, mode, endpoint, routes[mode][endpoint], index)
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
