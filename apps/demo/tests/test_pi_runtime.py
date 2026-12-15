"""Pi's process boundary, tool scope and demo state. No network or local SDK required."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from starlette.testclient import TestClient

from ail_demo import agent, gateway, release_console
from ail_demo.config import Settings
from ail_demo.pi_runtime import PiRuntime, TOOLS
from ail_demo.state import State


def runtime(path="/mcp", **kwargs):
    conf = Settings(harness="pi", model="remote", mcp_agent_key="agent-test",
                    mcp_operator_key="operator-test", **kwargs)
    return agent.new_runtime(conf, "test", "trace", model_proxy=SimpleNamespace(sessions={}),
                             mcp_path=path, system_prompt="instructions /no_think")


def test_settings_and_live_consoles(monkeypatch):
    monkeypatch.setenv("AIL_HARNESS", "pi")
    settings = Settings()
    assert State(settings).snapshot()["harness"] == "pi"
    console = release_console.Console(settings)
    with TestClient(console.app()) as client:
        assert client.get("/state").json()["harness"] == "pi"
        console.current = release_console.Run()
        assert client.get("/state").json()["harness"] == "pi"
    with pytest.raises(ValueError, match="relay"):
        agent.new_runtime(settings, "test", "trace")
    with pytest.raises(ValueError, match="AIL_HARNESS"):
        Settings(harness="unknown")
    monkeypatch.delenv("AIL_HARNESS")
    assert isinstance(agent.new_runtime(Settings(), "test", "trace"), agent.Runtime)


def test_scope_is_limited_to_the_job():
    photo = runtime(max_concurrent_jobs=2)
    assert isinstance(photo, PiRuntime)
    photo.sandbox_id, photo.job_id = "box", "job"
    assert photo._allowed("image_edit_image", {"prompt": "edit", "job_id": "job"})
    assert not photo._allowed("image_edit_image", {"prompt": "edit", "job_id": "other"})
    args = {"sandbox_id": "box", "command": "normalize"}
    assert photo._allowed("sandbox_command_run", args)
    for changed in ({"sandbox_id": "other"}, {"command": "finish && true"}, {"background": True},
                    {"working_directory": "/other"}, {"env": {}}):
        assert not photo._allowed("sandbox_command_run", {**args, **changed})
    release = runtime("/release/mcp")
    assert release._allowed("deployment", {})
    assert not release._allowed("repair", {})
    assert not release._allowed("sandbox_command_run", args)
    assert not release._allowed("pods", {"namespace": "other"})


def mock_process(monkeypatch, replies):
    process = Mock(returncode=None, wait=AsyncMock())
    process.stdin.drain = AsyncMock()
    process.stdout.readline = AsyncMock(side_effect=[json.dumps(r).encode() for r in replies])
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(gateway, "list_tools", AsyncMock(return_value=[
        {"name": n} for n in TOOLS["/mcp"] | TOOLS["/release/mcp"] | {"repair"}]))
    monkeypatch.setattr(gateway, "call_tool", AsyncMock(return_value={"structuredContent": {"ready": 0}}))
    return process, spawn


def test_agent_session_keeps_history_and_reports_only_allowed_tools(monkeypatch):
    process, spawn = mock_process(monkeypatch, [
        {"type": "ready"},
        {"type": "call", "name": "image_edit_image", "id": "a", "args": {"prompt": "edit"}},
        {"type": "done", "text": "early"},
        {"type": "call", "name": "sandbox_command_run", "id": "b", "args": {"sandbox_id": "box", "command": "finish"}},
        {"type": "done", "text": "done"},
    ])
    pi = runtime()
    steps = []

    async def check():
        await pi.start()
        await pi.keep_warm()
        assert pi.proxy.sessions[pi.session]() is None
        assert await pi.run("edit", "box", "job", steps.append) == "done"
        await pi.close()
        await pi.close()

    asyncio.run(check())
    assert not pi.proxy.sessions
    process.kill.assert_called_once()
    spawn.assert_awaited_once()
    assert spawn.call_args.kwargs["env"] == {}
    sent = [json.loads(call.args[0]) for call in process.stdin.write.call_args_list]
    assert "agent-test" not in str(sent) and "operator-test" not in str(sent)
    assert "/no_think" not in str(sent)
    assert sent[0]["url"] == f"http://127.0.0.1:8082/{pi.session}/v1"
    assert {tool["name"] for tool in sent[0]["tools"]} == TOOLS["/mcp"]
    assert "finish" in sent[3]["prompt"]
    assert [step.get("tool") for step in steps] == ["image_edit_image", None, "reminder", "sandbox_command_run", None]
    assert all(call.args[1] == "agent-test" and call.kwargs["traceparent"] == "trace"
               for call in gateway.call_tool.await_args_list)


def test_release_call_and_result_match_for_timeline(monkeypatch):
    process, _ = mock_process(monkeypatch, [
        {"type": "ready"}, {"type": "call", "name": "deployment", "id": "a", "args": {}},
        {"type": "done", "text": "diagnosis"},
    ])
    pi = runtime("/release/mcp")
    run = release_console.Run()

    async def check():
        await pi.start()
        assert await pi.run_prompt("check", run.agent_tool) == "diagnosis"
        await pi.close()

    asyncio.run(check())
    assert gateway.call_tool.await_args.kwargs["mcp_path"] == "/release/mcp"
    assert run.steps == ["deployment"] and not run.pending_tools
    assert run.spans[-1]["detail"] == {"ready": 0}
    assert json.loads(process.stdin.write.call_args_list[0].args[0])["diagnosis"] is True


def test_failed_start_does_not_leak_relay_or_child(monkeypatch):
    process, _ = mock_process(monkeypatch, [{"type": "error"}])
    pi = runtime()
    with pytest.raises(RuntimeError, match="initialize"):
        asyncio.run(pi.start())
    assert not pi.proxy.sessions
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()
