"""Compare command replay after incomplete SSE with a conservative client policy.

The caller supplies one ready OpenSandbox SDK 1.3.1 sandbox using Server Proxy.
Only uniquely named temporary files are changed. Transport sends count entry to
httpx's transport, while file bytes independently establish executed side effects.
"""
import asyncio
from contextlib import contextmanager
import json
import re
import secrets
import time

import httpx

from ail_demo.config import Settings
from ail_demo.sandboxes import JobSandbox


class BeforeSend(RuntimeError):
    """The experiment stopped the request before calling the transport."""


class CutAfterStdout(httpx.AsyncByteStream):
    """Forward whole SSE events, then stop before the command terminal event."""

    def __init__(self, stream, marker, fault):
        self.stream, self.marker, self.fault = stream, marker, fault

    async def __aiter__(self):
        pending = b""
        stdout = ""
        async for chunk in self.stream:
            pending += chunk
            while boundary := re.search(rb"\r?\n\r?\n", pending):
                frame, pending = pending[:boundary.end()], pending[boundary.end():]
                # The hook runs before SDK normalization. execd 1.3.1 sends bare
                # JSON separated by blank lines, while other servers use SSE data fields.
                data = frame if frame.lstrip().startswith(b"{") else b"\n".join(
                    line[5:].lstrip(b" ") for line in frame.splitlines() if line.startswith(b"data:"))
                try:
                    event = json.loads(data) if data else {}
                except ValueError:
                    event = {}
                if event.get("type") == "stdout":
                    stdout += event.get("text", "")
                yield frame
                if self.marker in stdout:
                    self.fault.cut = True
                    await self.stream.aclose()
                    return
        if pending:
            yield pending

    async def aclose(self):
        await self.stream.aclose()


class CountTransport(httpx.AsyncBaseTransport):
    def __init__(self, original, fault):
        self.original, self.fault = original, fault

    async def handle_async_request(self, request):
        if self.fault.is_command(request):
            self.fault.sends += 1
        return await self.original.handle_async_request(request)


class Fault:
    def __init__(self, case, marker):
        self.case, self.marker = case, marker
        self.attempts = self.sends = self.before_send_failures = 0
        self.cut = False

    @staticmethod
    def is_command(request):
        return request.method == "POST" and request.url.path.endswith("/command")

    async def before(self, request):
        if not self.is_command(request):
            return
        self.attempts += 1
        if self.case == "before_send" and self.attempts == 1:
            self.before_send_failures += 1
            raise BeforeSend("Injected before the transport")

    async def response(self, response):
        if (self.case == "truncated" and self.sends == 1
                and self.is_command(response.request) and response.status_code == 200):
            response.stream = CutAfterStdout(response.stream, self.marker, self)

    @contextmanager
    def installed(self, client):
        transport, mounts = client._transport, client._mounts
        client._transport = CountTransport(transport, self)
        client._mounts = {k: CountTransport(v, self) if v else None for k, v in mounts.items()}
        client.event_hooks["request"].append(self.before)
        client.event_hooks["response"].append(self.response)
        try:
            yield
        finally:
            client.event_hooks["request"].remove(self.before)
            client.event_hooks["response"].remove(self.response)
            client._transport, client._mounts = transport, mounts


async def conservative_run(commands, command, fault):
    """Retry only the injected failure which demonstrably never reached transport."""
    try:
        return await commands.run(command)
    except Exception:
        if fault.before_send_failures == 1 and fault.sends == 0:
            return await commands.run(command)
        raise


async def run_commands(sandbox, rounds, emit):
    if type(rounds) is not int or not 1 <= rounds <= 6:
        raise ValueError("rounds must be between 1 and 6")
    wrapped = JobSandbox(Settings())
    wrapped.sandbox = sandbox
    client = sandbox.commands._sse_client
    for index in range(rounds):
        arms = ("app", "conservative") if index % 2 == 0 else ("conservative", "app")
        for case in ("normal", "before_send", "truncated"):
            for position, arm in enumerate(arms):
                marker = "RETRY_WROTE_" + secrets.token_hex(8)
                path = "/tmp/ail-retry-" + secrets.token_hex(12)
                await sandbox.files.write_file(path, b"")
                fault = Fault(case, marker)
                # The append precedes stdout. Losing the terminal event cannot erase it.
                command = f"printf x >> {path}; printf '{marker}\\n'; sleep 0.3"
                code = None
                error = None
                start = time.monotonic()
                try:
                    with fault.installed(client):
                        try:
                            if arm == "app":
                                code, _ = await wrapped.run(command)
                            else:
                                result = await conservative_run(sandbox.commands, command, fault)
                                code = result.exit_code
                        except Exception as exc:
                            error = type(exc).__name__
                    written = await sandbox.files.read_bytes(path)
                    if any(byte != ord("x") for byte in written):
                        raise RuntimeError("Unexpected side-effect marker")
                    if case == "truncated" and not fault.cut:
                        raise RuntimeError("Stream was not cut after the observed stdout marker")
                    status = ("confirmed" if code is not None and error is None else
                              "uncertain" if fault.sends else "not_sent")
                    if fault.before_send_failures != int(case == "before_send"):
                        raise RuntimeError("Before-send injection mismatch")
                    emit(kind="command", index=index, position=position, case=case, arm=arm,
                         status=status, exit_code=code,
                         attempts=fault.attempts, sends=fault.sends,
                         before_send_failures=fault.before_send_failures, cut=fault.cut,
                         side_effects=len(written), error=error,
                         elapsed_ms=round((time.monotonic() - start) * 1000))
                finally:
                    await sandbox.files.delete_files([path])
