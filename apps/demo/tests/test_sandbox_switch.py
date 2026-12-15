import asyncio
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from ail_demo import k8s_mcp, k8s_sandbox, release_console, sandboxes, worker
from ail_demo.config import Settings
from ail_demo.state import State


def test_manager_is_explicit_and_shared_by_both_consoles(monkeypatch):
    monkeypatch.delenv("AIL_SANDBOX_BACKEND", raising=False)
    assert isinstance(sandboxes.job_sandbox(Settings()), sandboxes.JobSandbox)
    monkeypatch.setenv("AIL_SANDBOX_BACKEND", "agent-sandbox")
    settings = Settings()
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
    from types import SimpleNamespace
    box = SimpleNamespace(destroy=AsyncMock(side_effect=RuntimeError("private details")))
    asyncio.run(worker._release_box(box))
    assert "Sandbox cleanup failed" in caplog.text
    assert "private details" not in caplog.text
