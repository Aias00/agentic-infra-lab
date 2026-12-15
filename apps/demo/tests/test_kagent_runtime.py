"""The release-only relay validates tool observations before updating the UI."""
import asyncio
from copy import deepcopy
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.testclient import TestClient

from ail_demo import agent, kagent_runtime, release_console, sandboxes
from ail_demo.config import Settings
from ail_demo.kagent_runtime import KagentRuntime, Relay, checked_response, configured_relay


def settings(**values):
    return Settings(harness="pi", model_gateway="hiroute", model="remote", **values)


def reply(tools=("deployment", "pods", "events")):
    events = []
    for index, name in enumerate(tools):
        ident = str(index)
        events += [
            {"type": "tool/call", "data": {"name": "mcp__tools__" + name, "callId": ident, "arguments": "{}"}},
            {"type": "tool/result", "data": {"message": {"toolCallId": ident, "isError": False,
                                                         "content": [{"type": "text", "text": "{}"}]}}},
        ]
    return {"summary": "Probe mismatch", "events": events, "usage": [{"model": "remote", "ok": True,
            "elapsed_ms": 123, "input_tokens": 20, "output_tokens": 10, "total_tokens": 30}]}


def configured(monkeypatch):
    monkeypatch.setenv("AIL_RELEASE_KAGENT_URL", "http://pi-relay:8080")
    monkeypatch.setenv("AIL_RELEASE_KAGENT_KEY", "relay-key-private")


def test_opt_in_is_release_only_and_key_is_private(monkeypatch):
    monkeypatch.delenv("AIL_RELEASE_KAGENT_URL", raising=False)
    monkeypatch.delenv("AIL_RELEASE_KAGENT_KEY", raising=False)
    assert configured_relay(settings()) is None
    configured(monkeypatch)
    relay = configured_relay(settings())
    assert relay.url == "http://pi-relay:8080" and relay.key not in repr(relay)
    with pytest.raises(ValueError, match="Pi and HiRoute"):
        configured_relay(Settings())
    # The common factory used by the photo worker remains unchanged.
    with pytest.raises(ValueError, match="model relay"):
        agent.new_runtime(settings(), "photo", "trace")
    console = release_console.Console(settings())
    with TestClient(console.app()) as client:
        assert client.get("/state").json()["harness"] == "kagent-pi"
        console.current = release_console.Run()
        assert client.get("/state").json()["harness"] == "kagent-pi"


@pytest.mark.parametrize("url", ["http://user:pass@host:8080", "http://relay/path", "http://relay?secret=1",
                                  "http://relay#path", "file:///tmp/relay", "http://relay:wrong", "http:// relay"])
def test_relay_url_is_a_fixed_origin(monkeypatch, url):
    configured(monkeypatch)
    monkeypatch.setenv("AIL_RELEASE_KAGENT_URL", url)
    with pytest.raises(ValueError, match="configuration"):
        configured_relay(settings())


def test_relay_prompts_match_native_pi_and_callbacks_follow_validation():
    seen, calls, reports = [], [], []
    async def check():
        runtime = KagentRuntime(settings(), Relay("http://pi-relay:8080", "private-key"), "trace", "system /no_think")
        await runtime.start()
        await runtime.client.aclose()
        def handle(request):
            calls.append(request)
            assert not seen and not reports
            return httpx.Response(200, json=reply())
        runtime.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        assert await runtime.run_prompt("question /no_think", seen.append, on_model=reports.append) == "Probe mismatch"
        await runtime.close()
        await runtime.close()
    asyncio.run(check())
    request = calls[0]
    assert str(request.url) == "http://pi-relay:8080/invoke"
    assert request.headers["authorization"] == "Bearer private-key"
    assert json.loads(request.content) == {
        "prompt": "question", "systemPrompt": "system\nGive the finding, supporting evidence and next action in at most three short sentences.",
        "traceparent": "trace"}
    assert len(seen) == 6 and reports == reply()["usage"]


@pytest.mark.parametrize("change", ["args", "write", "duplicate", "missing", "unpaired", "summary", "usage"])
def test_invalid_result_cannot_publish_partial_observations(change):
    data = reply()
    if change == "args":
        data["events"][0]["data"]["arguments"] = '{"namespace":"other"}'
    elif change == "write":
        data["events"][0]["data"]["name"] = "mcp__tools__repair"
    elif change == "duplicate":
        data["events"] += deepcopy(data["events"][:2])
    elif change == "missing":
        data["events"].pop()
    elif change == "unpaired":
        data["events"][1]["data"]["message"]["toolCallId"] = "different"
    elif change == "summary":
        data["summary"] = " "
    else:
        data["usage"][0]["total_tokens"] = -1
    async def check():
        runtime = KagentRuntime(settings(), Relay("http://relay", "private"), "trace", "system")
        runtime.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data)))
        seen, reports = [], []
        with pytest.raises(RuntimeError, match="^kagent diagnosis failed$"):
            await runtime.run_prompt("question", seen.append, on_model=reports.append)
        assert not seen and not reports
        await runtime.close()
    asyncio.run(check())


def test_redirects_and_upstream_errors_do_not_expose_credentials():
    async def check():
        for status in (302, 401, 500):
            requests = []
            runtime = KagentRuntime(settings(), Relay("http://relay", "private-key"), "trace", "system")
            def handle(request):
                requests.append(request)
                return httpx.Response(status, headers={"Location": "https://other.example"}, text="private-provider-error")
            runtime.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with pytest.raises(RuntimeError, match="^kagent diagnosis failed$"):
                await runtime.run_prompt("question", lambda _: None)
            assert len(requests) == 1
            await runtime.close()
    asyncio.run(check())


@pytest.mark.parametrize("timestamp", [None, True, 1.5, -1, (1 << 53), 99, 201])
def test_tool_timestamps_are_safe_and_inside_request_window(timestamp):
    data = reply(("deployment",))
    data["events"][0]["at_ms"] = timestamp
    with pytest.raises(ValueError, match="timestamp"):
        checked_response(data, request_window=(100, 200))


def test_tool_timestamps_preserve_observed_duration_and_reject_reordering():
    data = reply(("deployment",))
    for event, at_ms in zip(data["events"], (110, 123)):
        event["at_ms"] = at_ms
    assert checked_response(data, request_window=(100, 200))[1] == data["events"]
    data["events"][1]["at_ms"] = 109
    with pytest.raises(ValueError, match="timestamp"):
        checked_response(data, request_window=(100, 200))


def test_runtime_checks_timestamps_against_the_http_request(monkeypatch):
    times = iter((100_000_000, 200_000_000))
    monkeypatch.setattr(kagent_runtime.time, "time_ns", lambda: next(times))
    data = reply(("deployment",))
    for event, at_ms in zip(data["events"], (110, 123)):
        event["at_ms"] = at_ms
    async def check():
        runtime = KagentRuntime(settings(), Relay("http://relay", "private"), "trace", "system")
        runtime.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data)))
        seen = []
        await runtime.run_prompt("question", seen.append)
        assert [event["at_ms"] for event in seen] == [110, 123]
        await runtime.close()
    asyncio.run(check())


@pytest.mark.parametrize("stage", ["diagnose", "retry"])
def test_replayed_tools_keep_their_stage_and_observed_times(monkeypatch, stage):
    clock = [2_000_000_000]
    monkeypatch.setattr(release_console, "now_ns", lambda: clock[0])
    run = release_console.Run()
    with run.stage(stage):
        # The completed response arrives after its remote tool observations.
        clock[0] = 2_050_000_000
        for event, at_ms in zip(reply(("deployment",))["events"], (2010, 2023)):
            run.agent_tool({**event, "at_ms": at_ms})
    with run.stage("snapshot"):
        clock[0] += 1_000_000
    outer, tool, snapshot = run.spans
    assert tool["parent"] == outer["id"] != snapshot["id"]
    assert (tool["start_ns"], tool["end_ns"]) == (2_010_000_000, 2_023_000_000)
    timeline = next(row for row in run.timeline() if row["kind"] == "agent_tool")
    assert (timeline["start"], timeline["ms"]) == (10, 13)


def test_managed_diagnosis_still_validates_sandbox_and_requires_confirmation(monkeypatch):
    configured(monkeypatch)
    conf = settings()
    console = release_console.Console(conf)
    run = release_console.Run("zh")
    evidence = {"deployment": {"ready": 0, "desired": 1, "probe_port": 8081, "container_port": 8080, "version": "12"},
                "pods": {}, "events": {}, "endpoints": {}}
    report = {"workload_healthy": False, "probe_failure_event": True, "pods_not_ready": ["checkout"], "ready_endpoints": 0}
    class Runtime:
        start = AsyncMock()
        close = AsyncMock()
        async def run_prompt(self, prompt, on_step, **kwargs):
            for event in reply()["events"]:
                on_step(event)
            return "Probe mismatch"
    runtime = Runtime()
    box = type("Box", (), {"create": AsyncMock(return_value="box"), "put": AsyncMock(),
                           "run": AsyncMock(return_value=(0, json.dumps(report))), "destroy": AsyncMock()})()
    monkeypatch.setattr(release_console, "KagentRuntime", lambda *args: runtime)
    monkeypatch.setattr(sandboxes, "job_sandbox", lambda _: box)
    console.read = AsyncMock(side_effect=lambda name, _: evidence[name])
    console.trace = AsyncMock()
    asyncio.run(console.diagnose(run, "diagnose"))
    assert run.state == "awaiting_confirmation"
    assert run.proposal == {"before": 8081, "after": 8080, "version": "12"}
    diagnose = next(span for span in run.spans if span["name"] == "diagnose")
    assert all(span["parent"] == diagnose["id"] for span in run.spans if span["name"] == "agent_tool")
    box.run.assert_awaited_once()
    assert box.put.await_count == 2
    box.destroy.assert_awaited_once()
    runtime.close.assert_awaited_once()
