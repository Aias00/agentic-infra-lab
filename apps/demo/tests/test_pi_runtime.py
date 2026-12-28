"""Pi's process boundary, tool scope and demo state. No network or local SDK required."""
import asyncio
import dataclasses
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from ail_demo import agent, gateway, release_console
from ail_demo.config import Settings
from ail_demo.pi_runtime import TOOLS, PiRuntime
from ail_demo.state import State
from starlette.testclient import TestClient


def runtime(path="/mcp", **kwargs):
    conf = Settings(harness="pi", model="remote", mcp_agent_key="agent-test",
                    mcp_operator_key="operator-test", **kwargs)
    return agent.new_runtime(conf, "test", "trace", model_proxy=SimpleNamespace(sessions={}),
                             mcp_path=path, system_prompt="instructions /no_think")


def test_settings_and_live_consoles(monkeypatch, tmp_path):
    monkeypatch.setenv("AIL_HARNESS", "pi")
    settings = dataclasses.replace(Settings(), data_dir=tmp_path)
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


@pytest.mark.parametrize("prepared", [False, True])
def test_worker_waits_for_sandbox_write_before_finish(monkeypatch, tmp_path, prepared):
    from ail_demo.worker import Worker

    replies = [
        {"type": "ready"},
        {"type": "call", "name": "image_edit_image", "id": "a", "args": {"prompt": "edit"}},
        {"type": "call", "name": "sandbox_command_run", "id": "b",
         "args": {"sandbox_id": "box", "command": "finish"}},
        {"type": "done", "text": "done"},
    ]
    if prepared:
        replies.insert(2, {"type": "done", "text": "early"})
    mock_process(monkeypatch, replies)
    pi = runtime(data_dir=tmp_path, max_concurrent_jobs=1)
    state = State(pi.settings)
    backend = SimpleNamespace(name="stub", mode="stub", real=False, edit=AsyncMock(return_value=b"edited"))
    worker = Worker(pi.settings, state, backend, SimpleNamespace(export=AsyncMock()), pi.proxy)
    job = state.submit("moon", "space", b"photo")
    job.status, job.sandbox_id = "running", "box"
    writing, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def put(path, data):
        if path == "/work/edited.jpg":
            writing.set()
            await release.wait()

    box = SimpleNamespace(get=AsyncMock(return_value=b"normalized"), put=put)
    worker.sandboxes[job.id] = box

    async def rpc(url, key, name, args, **kwargs):
        if name == "image_edit_image":
            return {"structuredContent": await worker.edit_image(**args)}
        calls.append((args["command"], job.edited))
        return {"content": []}

    monkeypatch.setattr(gateway, "call_tool", rpc)
    monkeypatch.setattr(agent, "new_runtime", lambda *a, **kw: pi)

    async def check():
        warm = await pi.start() if prepared else None
        running = asyncio.create_task(worker._agent(job, box, warm))
        try:
            await asyncio.wait_for(writing.wait(), 2)
            assert not calls and not job.finish_called
            release.set()
            assert await asyncio.wait_for(running, 2) is pi
            assert calls == [("finish", True)]
            assert job.finish_called and job.timings["wait"] >= 0
            backend.edit.assert_awaited_once()
        finally:
            release.set()
            await asyncio.gather(running, return_exceptions=True)
            await pi.close()

    asyncio.run(check())


def test_finish_wait_is_scoped_and_cancellable(monkeypatch, tmp_path):
    from ail_demo.worker import Worker

    pi = runtime(data_dir=tmp_path, max_concurrent_jobs=2)
    state = State(pi.settings)
    worker = Worker(pi.settings, state, None, None, pi.proxy)
    job = state.submit("moon", "space", b"photo")
    other = state.submit("moon", "space", b"other")
    job.sandbox_id, other.sandbox_id = "box", "other"
    pi.job_id, pi.sandbox_id = job.id, "box"
    pi.before_finish = worker._wait_for_edit
    pi._send = AsyncMock()
    rpc = AsyncMock(return_value={"content": []})
    monkeypatch.setattr(gateway, "call_tool", rpc)
    step = Mock()

    def command(name="finish", box="box"):
        return pi._call({"name": "sandbox_command_run", "id": "call",
                         "args": {"command": name, "sandbox_id": box}}, step)

    async def check():
        await command("normalize")
        await command()  # No edit started: the sandbox can still report an ordering error.
        assert rpc.await_count == 2
        rpc.reset_mock()
        step.reset_mock()
        job.edit_task = asyncio.create_task(asyncio.Event().wait())
        try:
            with pytest.raises(RuntimeError, match="outside the job scope"):
                await command(box="other")
            pi.job_id = other.id
            with pytest.raises(RuntimeError, match="another job"):
                await command()
            pi.job_id = job.id
            waiting = asyncio.create_task(command())
            await asyncio.sleep(0)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert not job.edit_task.done()
            rpc.assert_not_called()
            step.assert_not_called()
        finally:
            job.edit_task.cancel()
            await asyncio.gather(job.edit_task, return_exceptions=True)
            await pi.close()
        assert pi.before_finish is None

    asyncio.run(check())


def test_edit_failure_does_not_send_finish_or_retry(monkeypatch, tmp_path):
    from ail_demo.worker import Worker

    mock_process(monkeypatch, [
        {"type": "ready"},
        {"type": "call", "name": "image_edit_image", "id": "a", "args": {"prompt": "edit"}},
        {"type": "call", "name": "sandbox_command_run", "id": "b",
         "args": {"sandbox_id": "box", "command": "finish"}},
    ])
    pi = runtime(data_dir=tmp_path)
    state = State(pi.settings)
    worker = Worker(pi.settings, state, None, None, pi.proxy)
    job = state.submit("moon", "space", b"photo")
    job.sandbox_id = "box"

    async def fail(*args, **kwargs):
        job.edit_error = "image unavailable"
        job.edit_task = asyncio.create_task(asyncio.sleep(0))
        return {"content": []}

    gateway.call_tool.side_effect = fail

    async def check():
        await pi.start()
        try:
            with pytest.raises(RuntimeError, match="image unavailable"):
                await worker._agent(job, None, pi)
            assert job.attempts == 1 and not job.finish_called
            gateway.call_tool.assert_awaited_once()
        finally:
            await pi.close()

    asyncio.run(check())


def test_cancelling_pi_agent_does_not_leave_a_pending_finish(monkeypatch, tmp_path):
    from ail_demo.worker import Worker

    mock_process(monkeypatch, [
        {"type": "ready"},
        {"type": "call", "name": "image_edit_image", "id": "a", "args": {"prompt": "edit"}},
        {"type": "call", "name": "sandbox_command_run", "id": "b",
         "args": {"sandbox_id": "box", "command": "finish"}},
        {"type": "done", "text": "done"},
    ])
    pi = runtime(data_dir=tmp_path)
    state = State(pi.settings)
    worker = Worker(pi.settings, state, None, None, pi.proxy)
    job = state.submit("moon", "space", b"photo")
    job.sandbox_id = "box"
    waiting, release = asyncio.Event(), asyncio.Event()

    async def edit(*args, **kwargs):
        job.edit_task = asyncio.create_task(release.wait())
        return {"content": []}

    gateway.call_tool.side_effect = edit
    wait_for_edit = worker._wait_for_edit

    async def observe_wait(*args):
        waiting.set()
        await wait_for_edit(*args)

    worker._wait_for_edit = observe_wait

    async def check():
        await pi.start()
        agent_task = asyncio.create_task(worker._agent(job, None, pi))
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            agent_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await agent_task
            assert not job.edit_task.done()
            assert pi.report is None
            job.edited = True
            release.set()
            await job.edit_task
            gateway.call_tool.assert_awaited_once()
        finally:
            release.set()
            await pi.close()

    asyncio.run(check())
