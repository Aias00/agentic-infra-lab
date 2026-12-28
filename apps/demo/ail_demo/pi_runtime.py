"""Pi owns the agent loop. Python exposes only the current job's Agentgateway tools."""
from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import agent, gateway
from .config import Settings
from .model_usage import MODEL_PROXY_URL, ModelProxy

TOOLS = {
    "/mcp": {"sandbox_command_run", "image_edit_image"},
    "/release/mcp": {"deployment", "pods", "events", "endpoints"},
}


class PiRuntime:
    def __init__(self, settings: Settings, name: str, traceparent: str, *,
                 system_prompt: str | None = None, mcp_path: str = "/mcp", warm_up: bool = True,
                 model_proxy: ModelProxy | None = None) -> None:
        if not model_proxy or mcp_path not in TOOLS:
            raise ValueError("Pi requires the model relay and a demo MCP endpoint")
        self.settings, self.traceparent, self.path = settings, traceparent, mcp_path
        self.system_prompt = system_prompt
        if mcp_path == "/release/mcp" and self.system_prompt:
            self.system_prompt += "\nGive the finding, supporting evidence and next action in at most three short sentences."
        self.proxy, self.session = model_proxy, secrets.token_hex(16)
        self.process: asyncio.subprocess.Process | None = None
        self.start_ms = 0
        self.report = None
        self.sandbox_id = self.job_id = ""
        self.before_finish: Callable[[str, str], Awaitable[None]] | None = None

    async def _send(self, message):
        if self.process is None or self.process.stdin is None:
            raise RuntimeError("Pi process stopped")
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def _receive(self):
        if self.process is None or self.process.stdout is None:
            raise RuntimeError("Pi process stopped")
        line = await self.process.stdout.readline()
        if not line:
            raise RuntimeError("Pi process stopped")
        return json.loads(line)

    async def start(self):
        began = time.monotonic()
        s = self.settings
        tools = await gateway.list_tools(s.gateway_url, s.mcp_agent_key, traceparent=self.traceparent,
                                         mcp_path=self.path)
        tools = [t for t in tools if t["name"] in TOOLS[self.path]]
        if {t["name"] for t in tools} != TOOLS[self.path]:
            raise RuntimeError("Required Pi tools missing from Agentgateway")
        self.proxy.sessions[self.session] = lambda: self.report
        try:
            self.process = await asyncio.create_subprocess_exec(
                shutil.which("node") or "node", str(Path(__file__).with_name("pi.mjs")), env={},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=1024 * 1024)
            await self._send({"url": f"{MODEL_PROXY_URL}/{self.session}/v1", "model": s.model,
                              "traceparent": self.traceparent, "tools": tools,
                              "diagnosis": self.path == "/release/mcp",
                              "systemPrompt": agent.model_prompt(s, self.system_prompt or agent.persona(s))})
            if (await asyncio.wait_for(self._receive(), 20))["type"] != "ready":
                raise RuntimeError("Pi did not initialize")
        except BaseException:
            await self.close()
            raise
        self.start_ms = int((time.monotonic() - began) * 1000)
        return self

    async def keep_warm(self):
        # The process stays ready without any speculative model traffic.
        pass

    def _allowed(self, name, args):
        if name not in TOOLS[self.path] or not isinstance(args, dict):
            return False
        if self.path == "/release/mcp":
            return not args
        if not self.sandbox_id or not self.job_id:
            return False
        if name == "sandbox_command_run":
            return (args.get("sandbox_id") == self.sandbox_id and args.get("command") in ("normalize", "finish")
                    and args.get("background", False) is False and not args.get("working_directory")
                    and args.keys() <= {"sandbox_id", "command", "background", "working_directory", "connect_if_missing"})
        if self.settings.max_concurrent_jobs > 1:
            return args.keys() == {"prompt", "job_id"} and args["job_id"] == self.job_id
        return args.keys() == {"prompt"}

    async def _call(self, call, on_step):
        name, args, ident = call["name"], call["args"], call["id"]
        if not self._allowed(name, args):
            raise RuntimeError("Pi tool call outside the job scope")
        if name == "sandbox_command_run" and args["command"] == "finish" and self.before_finish:
            # Wait outside the gateway deadline and before the worker starts looking for final.jpg.
            await self.before_finish(self.job_id, self.sandbox_id)
        on_step({"type": "tool/call", "data": {"name": "mcp__tools__" + name, "callId": ident,
                                               "arguments": json.dumps(args)}})
        result = await gateway.call_tool(self.settings.gateway_url, self.settings.mcp_agent_key, name, args,
                                         traceparent=self.traceparent, timeout=150, mcp_path=self.path)
        content = [c for c in result.get("content", []) if c.get("type") == "text"]
        if not content:
            content = [{"type": "text", "text": json.dumps(result.get("structuredContent", {}))}]
        message = {"toolCallId": ident, "content": content, "isError": bool(result.get("isError"))}
        on_step({"type": "tool/result", "data": {"message": message}})
        await self._send(message)

    async def run_prompt(self, prompt, on_step, *, on_model=None):
        self.report = on_model
        try:
            async with asyncio.timeout(self.settings.agent_timeout_seconds):
                await self._send({"prompt": agent.model_prompt(self.settings, prompt)})
                while True:
                    message = await self._receive()
                    if message["type"] == "done":
                        return message["text"]
                    if message["type"] != "call":
                        raise RuntimeError("Pi model turn failed")
                    await self._call(message, on_step)
        finally:
            self.report = None

    async def run(self, instruction, sandbox_id, job_id, on_step=None, *, on_model=None):
        self.sandbox_id, self.job_id = sandbox_id, job_id
        seen = []

        def observe(event):
            step = agent.tool_step(event)
            if step:
                seen.append(step)
            if on_step:
                on_step(step or {"returned": True})

        prompt = agent.task(self.settings, instruction, sandbox_id, job_id)
        reply = await self.run_prompt(prompt, observe, on_model=on_model)
        if agent.needs_reminder(seen):
            if on_step:
                on_step({"tool": "reminder", "detail": "the agent stopped before the last step and was reminded"})
            reply = await self.run_prompt(agent.REMINDER.format(sandbox_id=sandbox_id), observe, on_model=on_model)
        return reply

    async def close(self):
        self.before_finish = None
        self.proxy.sessions.pop(self.session, None)
        process, self.process = self.process, None
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
