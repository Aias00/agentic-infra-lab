"""Remote model use is deliberate and does not inherit Qwen-specific requests."""
import asyncio
import dataclasses
import sys
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from ail_demo import agent, release_console, web
from ail_demo.config import Settings
from ail_demo.state import State


@pytest.mark.parametrize("model,expected", [("qwen3-4b", 2), ("gpt-test", 0)])
def test_only_local_model_is_warmed(tmp_path, monkeypatch, model, expected):
    calls = []
    harness = SimpleNamespace(
        __enter__=lambda: None,
        start_session=lambda: SimpleNamespace(run=lambda prompt: calls.append(prompt)),
        close=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "deepseek_harness", SimpleNamespace(DeepSeekHarness=lambda **kwargs: harness))
    conf = dataclasses.replace(Settings(), model=model, data_dir=tmp_path, warm=True)
    runtime = agent.Runtime(conf, "test", "trace")
    try:
        runtime._start()
        asyncio.run(runtime.keep_warm())
        assert len(calls) == expected
    finally:
        asyncio.run(runtime.close())


def test_external_model_prompts_omit_qwen_switch(tmp_path):
    conf = dataclasses.replace(Settings(), model="gpt-test", data_dir=tmp_path)
    assert "/no_think" not in agent.task(conf, "edit", "box", "job")
    assert "/no_think" not in agent.model_prompt(conf, agent.REMINDER)
    patch = agent.build_patch(conf, "trace", system_prompt=release_console.PROMPT)
    system = next(entry for entry in patch if entry.get("id") == "system-prompt")
    assert "/no_think" not in system["config"]["personaPrefix"]
    runtime = agent.Runtime(conf, "test", "trace")
    prompts = []
    runtime.session = SimpleNamespace(run=lambda prompt, **kwargs:
                                      prompts.append(prompt) or SimpleNamespace(final_response="done"))
    try:
        asyncio.run(runtime.run_prompt("diagnose /no_think", lambda event: None))
        assert prompts == ["diagnose"]
    finally:
        asyncio.run(runtime.close())


def test_external_model_preflight_never_posts_completion(tmp_path, monkeypatch):
    conf = dataclasses.replace(Settings(), model="gpt-test", data_dir=tmp_path, presenter_token="")
    paths = []

    def upstream(request):
        paths.append(request.url.path)
        assert request.url.path != "/v1/chat/completions"
        return httpx.Response(401 if request.url.path == "/mcp" else 200)

    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs:
                        original_client(transport=httpx.MockTransport(upstream)))

    class Telemetry:
        async def counters(self):
            return {"passed": 0}

    with TestClient(web.build(conf, State(conf), telemetry=Telemetry())) as client:
        result = client.get("/api/preflight").json()
    assert result["ok"] is True
    assert result["checks"]["model"]["skipped"] is True
    assert result["checks"]["model"]["ok"] is None
    assert set(paths) == {"/health", "/mcp"}
