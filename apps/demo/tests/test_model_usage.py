import asyncio
import json

import httpx

from ail_demo.model_usage import ModelProxy


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def test_model_proxy_preserves_sse_and_records_the_tool_token_and_final_usage(monkeypatch):
    ticks = iter([10.0, 10.4])
    monkeypatch.setattr("ail_demo.model_usage.monotonic", lambda: next(ticks))
    chunks = (
        b'data: {"choices":[{"delta":{"role":"assistant","content":""}}]}\r\n\r\n',
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":',
        b'{"name":"inspect"}}]}}]}\n\n',
        b'data: {"choices":[],"usage":{"prompt_tokens":25,"completion_tokens":8,'
        b'"total_tokens":33,"prompt_tokens_details":{"cached_tokens":9}},'
        b'"timings":{"prompt_ms":70,"predicted_per_second":31.5}}\n\n',
        b'data: [DONE]\n\n',
    )
    calls = []

    def upstream(request):
        assert str(request.url) == "http://gateway/v1/chat/completions"
        assert request.headers["traceparent"] == "job-trace"
        body = json.loads(request.content)
        assert body["stream_options"] == {"include_usage": True, "example": 1}
        assert body["messages"] == [{"role": "user", "content": "check"}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Chunks(*chunks))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            proxy = ModelProxy("http://gateway", client)
            proxy.sessions["session"] = lambda: calls.append
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app()),
                                         base_url="http://relay") as local:
                reply = await local.post("/session/v1/chat/completions", headers={"traceparent": "job-trace"},
                                         json={"model": "qwen3-4b", "stream": True,
                                               "stream_options": {"example": 1},
                                               "messages": [{"role": "user", "content": "check"}]})
                assert reply.content == b"".join(chunks)

    asyncio.run(run())
    assert calls == [{"model": "qwen3-4b", "ok": True, "input_tokens": 25, "output_tokens": 8,
                      "total_tokens": 33, "cached_tokens": 9, "ttft_ms": 400,
                      "prefill_ms": 70, "tokens_per_second": 31.5}]


def test_model_proxy_tracks_only_active_turns_and_preserves_missing_metrics():
    calls = []
    active = None

    def upstream(request):
        assert "stream_options" not in json.loads(request.content)
        return httpx.Response(200, json={"usage": {"prompt_tokens": 0, "completion_tokens": 0}})

    async def run():
        nonlocal active
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            proxy = ModelProxy("http://gateway", client)
            proxy.sessions["session"] = lambda: active
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app()),
                                         base_url="http://relay") as local:
                assert (await local.post("/unknown/v1/chat/completions", json={})).status_code == 404
                await local.post("/session/v1/chat/completions", json={"model": "qwen3-4b"})
                active = calls.append
                await local.post("/session/v1/chat/completions", json={"model": "qwen3-4b"})

    asyncio.run(run())
    assert calls == [{"model": "qwen3-4b", "ok": True, "input_tokens": 0,
                      "output_tokens": 0, "total_tokens": 0}]


def test_hiroute_uses_mounted_grant_preserving_tools_and_trace(tmp_path):
    from ail_demo.config import Settings
    from ail_demo.agent import build_patch

    (tmp_path / "baseURL").write_text("http://localhost:18317/v1/")
    (tmp_path / "Authorization").write_text("Bearer test-grant")
    conf = Settings(model="native", model_gateway="hiroute", gateway_url="http://tools")
    patch = build_patch(conf, "synthetic-trace", model_url="http://relay/session")
    assert "http://tools/mcp" in str(patch) and "http://relay/session/v1" in str(patch)
    assert "test-grant" not in str(patch)
    calls = []
    tools = [{"type": "function", "function": {"name": "demo_status"}}]

    def upstream(request):
        assert str(request.url) == "http://localhost:18317/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-grant"
        assert request.headers["traceparent"] == "test-trace"
        payload = json.loads(request.content)
        assert "store" not in payload
        assert payload["stream_options"]["include_usage"] is True
        assert payload["tools"] == tools and payload["max_completion_tokens"] == 256
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=Chunks(b'data: {"choices":[]}\n\n', b'data: [DONE]\n\n'))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            proxy = ModelProxy.for_settings(conf, client, tmp_path)
            proxy.sessions["session"] = lambda: calls.append
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app()),
                                         base_url="http://relay") as local:
                path = "/session/v1/chat/completions"
                assert (await local.post(path, json={"model": "other"})).status_code == 400
                result = await local.post(path, headers={"Authorization": "Bearer unused", "traceparent": "test-trace"},
                                          json={"model": "native", "stream": True, "store": False,
                                                "max_completion_tokens": 256, "tools": tools})
                assert result.status_code == 200 and b"test-grant" not in result.content

    asyncio.run(run())
    assert calls == [{"model": "native", "ok": True}]


def test_stream_without_done_never_counts_as_complete():
    calls = []

    def upstream(request):
        assert json.loads(request.content)["store"] is False
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Chunks(b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'))

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            proxy = ModelProxy("http://gateway", client)
            proxy.sessions["session"] = lambda: calls.append
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app()),
                                         base_url="http://relay") as local:
                r = await local.post("/session/v1/chat/completions", json={"model": "example", "store": False,
                                                                           "stream": True})
                assert b"partial" in r.content
    asyncio.run(run())
    assert calls[0]["ok"] is False
