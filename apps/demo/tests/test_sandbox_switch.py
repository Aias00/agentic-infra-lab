import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from ail_demo import k8s_mcp, k8s_sandbox, pipeline, release_console, sandboxes, worker
from ail_demo.config import Settings
from ail_demo.state import State


def test_kueue_is_opt_in_and_disables_prewarming(monkeypatch):
    monkeypatch.setenv("AIL_KUEUE_QUEUE", "ail")
    with pytest.raises(ValueError, match="requires the agent-sandbox backend"):
        Settings(sandbox_backend="opensandbox")
    settings = Settings(sandbox_backend="agent-sandbox", warm=True)
    assert settings.kueue_queue == "ail"
    assert settings.kueue_wait_seconds == 600
    assert not settings.warm
    with pytest.raises(ValueError, match="AIL_KUEUE_WAIT_SECONDS"):
        Settings(sandbox_backend="agent-sandbox", kueue_wait_seconds=0)


def test_kueue_queue_wait_is_visible_and_never_replayed(tmp_path):
    settings = dataclasses.replace(
        Settings(sandbox_backend="agent-sandbox", kueue_queue="ail"), data_dir=tmp_path
    )
    state = State(settings)
    job = state.submit("edit the photo", None, b"photo")
    job.status, job.stage = "running", "sandbox"

    async def wait_for_quota(*, on_queue):
        on_queue(True)
        sandbox_step = next(step for step in pipeline.steps(job) if step["id"] == "sandbox")
        assert sandbox_step["text"] == {"k": "step.sandbox.queue"}
        raise TimeoutError("Kueue did not admit the sandbox")

    box = SimpleNamespace(create=AsyncMock(side_effect=wait_for_quota), put=AsyncMock())
    runner = worker.Worker(settings, state, None, None)
    with pytest.raises(TimeoutError, match="Kueue did not admit"):
        asyncio.run(runner._prepare(job, box, None))
    box.create.assert_awaited_once()
    box.put.assert_not_called()


def test_manager_is_explicit_and_shared_by_both_consoles(monkeypatch, tmp_path):
    monkeypatch.delenv("AIL_SANDBOX_BACKEND", raising=False)
    assert isinstance(sandboxes.job_sandbox(Settings()), sandboxes.JobSandbox)
    monkeypatch.setenv("AIL_SANDBOX_BACKEND", "agent-sandbox")
    settings = dataclasses.replace(Settings(), data_dir=tmp_path)
    assert isinstance(sandboxes.job_sandbox(settings), k8s_sandbox.K8sSandbox)
    assert State(settings).snapshot()["sandbox_backend"] == "agent-sandbox"
    with TestClient(release_console.Console(settings).app()) as client:
        assert client.get("/state").json()["sandbox_backend"] == "agent-sandbox"
    monkeypatch.setenv("AIL_SANDBOX_BACKEND", "unknown")
    with pytest.raises(ValueError):
        Settings()


def test_mcp_accepts_only_demo_commands(monkeypatch):
    invoke = AsyncMock(return_value=(0, "ready"))
    monkeypatch.setattr(k8s_mcp, "run_mcp", invoke)
    for cmd in ("true", "normalize", "finish"):
        assert asyncio.run(k8s_mcp.command_run("id", cmd)) == {"exit_code": 0, "text": "ready"}
    for cmd in ("echo test", "finish && true", "normalize\nfinish"):
        with pytest.raises(ValueError):
            asyncio.run(k8s_mcp.command_run("id", cmd))
    with pytest.raises(ValueError):
        asyncio.run(k8s_mcp.command_run("id", "finish", background=True))
    assert invoke.await_count == 3


def test_mcp_drill_checks_endpoints_and_trace(monkeypatch):
    settings = Settings()
    monkeypatch.setattr(k8s_mcp.socket, "gethostbyname", lambda host: "10.0.0.5")
    trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    cmd = f"python3 /opt/ail/upload.py {settings.drill_target} {trace} http://10.0.0.5:8080/api/drop"
    assert k8s_mcp.permitted(cmd, settings) == cmd
    for invalid in (cmd.replace(trace, "bad"), cmd.replace("10.0.0.5", "10.0.0.6"), cmd + " extra"):
        with pytest.raises(ValueError):
            k8s_mcp.permitted(invalid, settings)


def test_failed_cleanup_does_not_interrupt_slot_release(caplog):
    box = SimpleNamespace(destroy=AsyncMock(side_effect=RuntimeError("private details")))
    asyncio.run(worker._release_box(box))
    assert "Sandbox cleanup failed" in caplog.text
    assert "private details" not in caplog.text
