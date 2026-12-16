"""Offline stream-boundary, retry and side-effect accounting tests."""
import asyncio
import json
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from experiments.retry.commands import CutAfterStdout, Fault, run_commands


def event(kind, text=None, newline=b"\n"):
    data = {"type": kind}
    if text is not None:
        data["text"] = text
    return b"data: " + json.dumps(data).encode() + newline + newline


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks, self.closed = chunks, False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_chunk_boundary_and_both_sse_line_endings(self):
        for newline in (b"\n", b"\r\n"):
            first = event("init", newline=newline)
            stdout = event("stdout", "wrote", newline)
            whole = first + stdout + event("execution_complete", newline=newline)
            for split in range(1, len(whole)):
                with self.subTest(newline=newline, split=split):
                    fault = Fault("truncated", "wrote")
                    stream = Stream([whole[:split], whole[split:]])
                    data = b"".join([v async for v in CutAfterStdout(stream, "wrote", fault)])
                    self.assertEqual(data, first + stdout)
                    self.assertTrue(stream.closed and fault.cut)

    async def test_execd_bare_json_before_sdk_normalization(self):
        stdout = b'{"type":"stdout","text":"wrote"}\n\n'
        stream = Stream([stdout[:-1], b'\n{"type":"execution_complete","exit_code":0}\n\n'])
        fault = Fault("truncated", "wrote")
        result = b"".join([v async for v in CutAfterStdout(stream, "wrote", fault)])
        self.assertEqual(result, stdout)
        self.assertTrue(fault.cut)

    async def test_stdout_can_span_multiple_events(self):
        stream = Stream([event("stdout", "wr") + event("stdout", "ote") + event("execution_complete")])
        fault = Fault("truncated", "wrote")
        result = b"".join([v async for v in CutAfterStdout(stream, "wrote", fault)])
        self.assertNotIn(b"execution_complete", result)
        self.assertTrue(fault.cut)

    async def test_only_observed_stdout_triggers_the_cut(self):
        whole = event("init", "wrote") + event("stdout", "different") + event("execution_complete")
        fault = Fault("truncated", "wrote")
        result = b"".join([v async for v in CutAfterStdout(Stream([whole]), "wrote", fault)])
        self.assertEqual(result, whole)
        self.assertFalse(fault.cut)

    async def test_multiline_data_and_comments(self):
        first = b': heartbeat\n\ndata: {"type":"stdout",\ndata: "text":"wrote"}\n\n'
        fault = Fault("truncated", "wrote")
        result = b"".join([v async for v in CutAfterStdout(Stream([first + event("execution_complete")]), "wrote", fault)])
        self.assertEqual(result, first)
        self.assertTrue(fault.cut)


class Files:
    def __init__(self):
        self.data = {}

    async def write_file(self, path, data):
        self.data[path] = data

    async def read_bytes(self, path):
        return self.data[path]

    async def delete_files(self, paths):
        for path in paths:
            del self.data[path]


class Commands:
    def __init__(self, files, omit_marker=False):
        self.files, self.sent, self.omit_marker = files, 0, omit_marker
        self._sse_client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), trust_env=False)

    def handle(self, request):
        self.sent += 1
        command = json.loads(request.content)["command"]
        path = re.search(r" >> (\S+);", command)[1]
        marker = re.search(r"printf '(RETRY_WROTE_[a-f0-9]+)", command)[1]
        self.files.data[path] += b"x"
        payload = event("init") + event("stdout", "unmatched" if self.omit_marker else marker + "\n") + event("execution_complete")
        return httpx.Response(200, stream=Stream([payload]), headers={"content-type": "text/event-stream"})

    async def run(self, command):
        try:
            async with self._sse_client.stream("POST", "http://sandbox/proxy/44772/command", json={"command": command}) as response:
                content = await response.aread()
        except Exception as exc:
            # The SDK converts pre-send errors. The conservative arm must use
            # verified dispatch accounting instead of relying on exception class.
            raise RuntimeError("SDK-converted error") from exc
        if b'"execution_complete"' not in content:
            raise RuntimeError("Incomplete stream")
        return SimpleNamespace(exit_code=0, logs=SimpleNamespace(stdout=[], stderr=[]))


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.files = Files()
        self.commands = Commands(self.files)
        self.box = SimpleNamespace(commands=self.commands, files=self.files)

    async def asyncTearDown(self):
        await self.commands._sse_client.aclose()

    async def test_controls_and_replay_are_counted_by_transport_and_file(self):
        rows = []
        async def no_delay(_):
            pass
        with patch("ail_demo.sandboxes.asyncio.sleep", no_delay):
            await run_commands(self.box, 2, lambda **row: rows.append(row))
        self.assertEqual(len(rows), 12)
        self.assertEqual([r["arm"] for r in rows[:2]], ["app", "conservative"])
        self.assertEqual([r["arm"] for r in rows[6:8]], ["conservative", "app"])
        for row in rows:
            replay = row["case"] == "truncated" and row["arm"] == "app"
            uncertain = row["case"] == "truncated" and row["arm"] == "conservative"
            self.assertEqual(row["sends"], 2 if replay else 1)
            self.assertEqual(row["side_effects"], row["sends"])
            self.assertEqual(row["status"], "uncertain" if uncertain else "confirmed")
            self.assertEqual(row["exit_code"], None if uncertain else 0)
            self.assertEqual(row["cut"], row["case"] == "truncated")
            self.assertEqual(row["attempts"], row["sends"] + row["before_send_failures"])
        self.assertEqual(self.commands.sent, sum(r["sends"] for r in rows))
        self.assertFalse(self.files.data)
        client = self.commands._sse_client
        self.assertFalse(client.event_hooks["request"] or client.event_hooks["response"])
        self.assertIsInstance(client._transport, httpx.MockTransport)
        self.assertNotIn("RETRY_WROTE_", json.dumps(rows))
        self.assertNotIn("/tmp/ail-retry-", json.dumps(rows))

    async def test_unobserved_injection_fails_instead_of_proving_safety(self):
        self.commands.omit_marker = True
        rows = []
        with self.assertRaisesRegex(RuntimeError, "not cut"):
            await run_commands(self.box, 1, lambda **row: rows.append(row))
        self.assertEqual(len(rows), 4)
        self.assertFalse(self.files.data)
        self.assertFalse(self.commands._sse_client.event_hooks["request"])

    async def test_invalid_rounds_do_no_work(self):
        for rounds in (0, -1, 7, True, 1.5):
            with self.assertRaises(ValueError):
                await run_commands(self.box, rounds, lambda **row: None)
        self.assertEqual(self.commands.sent, 0)
        self.assertFalse(self.files.data)

    async def test_hook_cleanup_after_exception(self):
        client = self.commands._sse_client
        transport, mounts = client._transport, client._mounts
        with self.assertRaisesRegex(ValueError, "abort"):
            with Fault("normal", "marker").installed(client):
                raise ValueError("abort")
        self.assertIs(client._transport, transport)
        self.assertIs(client._mounts, mounts)
        self.assertFalse(client.event_hooks["request"] or client.event_hooks["response"])


if __name__ == "__main__":
    unittest.main()
