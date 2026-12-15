"""Observe Harness calls and send them to the selected model gateway."""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route

from .config import Settings

MODEL_PROXY_PORT = 8082
MODEL_PROXY_URL = f"http://127.0.0.1:{MODEL_PROXY_PORT}"
Report = Callable[[dict], None]


def fields(value) -> dict:
    return value if isinstance(value, dict) else {}


def items(value) -> list:
    return value if isinstance(value, list) else []


def has_output(delta: dict) -> bool:
    if any(delta.get(key) for key in ("content", "reasoning_content", "refusal")):
        return True
    return any(fields(call).get("id") or any(fields(fields(call).get("function")).values())
               for call in items(delta.get("tool_calls")))


class Completion:
    def __init__(self, model: str):
        self.started = monotonic()
        self.record = {"model": model, "ok": False}
        self.pending = b""
        self.data: list[bytes] = []
        self.error = False
        self.done = False

    def read(self, payload: bytes, *, streaming: bool) -> None:
        try:
            event = fields(json.loads(payload))
        except ValueError:
            return
        self.error |= "error" in event
        if streaming and "ttft_ms" not in self.record and any(
            has_output(fields(fields(choice).get("delta"))) for choice in items(event.get("choices"))
        ):
            self.record["ttft_ms"] = round((monotonic() - self.started) * 1000)
        usage, timings = fields(event.get("usage")), fields(event.get("timings"))
        for key, value in (
            ("input_tokens", usage.get("prompt_tokens")),
            ("output_tokens", usage.get("completion_tokens")),
            ("total_tokens", usage.get("total_tokens")),
            ("cached_tokens", fields(usage.get("prompt_tokens_details")).get("cached_tokens")),
        ):
            if type(value) is int and value >= 0:
                self.record[key] = value
        for key, value in (("prefill_ms", timings.get("prompt_ms")),
                           ("tokens_per_second", timings.get("predicted_per_second"))):
            if type(value) in (int, float) and 0 <= value < math.inf:
                self.record[key] = value

    def feed(self, chunk: bytes) -> None:
        *lines, self.pending = (self.pending + chunk).split(b"\n")
        for line in lines:
            line = line.rstrip(b"\r")
            if line.startswith(b"data:"):
                self.data.append(line[5:].removeprefix(b" "))
            elif not line and self.data:
                payload = b"\n".join(self.data)
                if payload == b"[DONE]":
                    self.done = True
                else:
                    self.read(payload, streaming=True)
                self.data.clear()

    def finish(self, report: Report, ok: bool) -> None:
        self.record["ok"] = ok and not self.error
        if "total_tokens" not in self.record and {"input_tokens", "output_tokens"} <= self.record.keys():
            self.record["total_tokens"] = self.record["input_tokens"] + self.record["output_tokens"]
        report(self.record)


class ModelResponse(StreamingResponse):
    """Close the upstream even when the Harness disconnects before reading the body."""
    def __init__(self, upstream: httpx.Response, completion: Completion | None, report: Report | None):
        self.upstream = upstream
        self.completion, self.report = completion, report
        self.sse = upstream.headers.get("content-type", "").lower().startswith("text/event-stream")
        self.finished = False
        headers = {key: upstream.headers[key] for key in ("content-type", "retry-after")
                   if key in upstream.headers}
        super().__init__(self.forward_body(), status_code=upstream.status_code, headers=headers)

    async def forward_body(self):
        upstream, completion = self.upstream, self.completion
        if completion and upstream.is_success and not self.sse:
            raw = await upstream.aread()
            completion.read(raw, streaming=False)
            yield raw
        else:
            async for chunk in upstream.aiter_bytes():
                if completion and upstream.is_success:
                    completion.feed(chunk)
                yield chunk
        self.finished = True

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()
                await self.upstream.aclose()
            finally:
                if self.completion and self.report:
                    finished = self.completion.done if self.sse else self.finished
                    self.completion.finish(self.report, finished and self.upstream.is_success)


class ModelProxy:
    def __init__(self, gateway_url: str, client: httpx.AsyncClient):
        self.url = gateway_url.rstrip("/") + "/v1/chat/completions"
        self.client = client
        self._authorization: str | None = None
        self._model: str | None = None
        self.sessions: dict[str, Callable[[], Report | None]] = {}

    @classmethod
    def for_settings(cls, settings: Settings, client: httpx.AsyncClient,
                     directory: Path = Path("/var/run/ail-hiroute")) -> ModelProxy:
        proxy = cls(settings.gateway_url, client)
        if settings.model_gateway == "hiroute":
            base = (directory / "baseURL").read_text().strip().rstrip("/")
            auth = (directory / "Authorization").read_text().strip()
            url = urlsplit(base)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                    or url.path != "/v1" or url.fragment or url.query or any(c.isspace() for c in base)):
                raise ValueError("HiRoute baseURL must be a /v1 HTTP(S) endpoint")
            if not auth.startswith("Bearer ") or not auth[7:] or any(c.isspace() for c in auth[7:]):
                raise ValueError("Invalid HiRoute bearer configuration")
            proxy.url = base + "/chat/completions"
            proxy._authorization = auth
            proxy._model = settings.model
        return proxy

    def app(self):
        return Starlette(routes=[Route("/{session}/v1/chat/completions", self.forward, methods=["POST"])])

    def server(self):
        import uvicorn

        return uvicorn.Server(uvicorn.Config(self.app(), host="127.0.0.1", port=MODEL_PROXY_PORT,
                                              proxy_headers=False, log_level="warning", access_log=False))

    async def forward(self, request: Request):
        session = self.sessions.get(request.path_params["session"])
        if session is None:
            return PlainTextResponse("Unknown model session", 404)
        report = session()
        try:
            payload = fields(await request.json())
        except ValueError:
            return PlainTextResponse("Invalid completion request", 400)
        model = payload.get("model")
        if not isinstance(model, str):
            return PlainTextResponse("Model name required", 400)
        if self._model is not None and model != self._model:
            return PlainTextResponse("Model not configured for this relay", 400)
        completion = Completion(model) if report else None
        if completion and payload.get("stream"):
            payload["stream_options"] = {**fields(payload.get("stream_options")), "include_usage": True}
        headers = {key: request.headers[key] for key in ("authorization", "traceparent", "tracestate")
                   if key in request.headers}
        if self._authorization is not None:
            # This HiRoute route rejects the Harness default with CLIENT_PROTOCOL_UNREPRESENTABLE.
            # Never silently discard a request to store a completion.
            if payload.get("store") is False:
                del payload["store"]
            headers["authorization"] = self._authorization
        upstream_request = self.client.build_request("POST", self.url, json=payload, headers=headers)
        try:
            upstream = await self.client.send(upstream_request, stream=True, follow_redirects=False)
        except httpx.RequestError:
            if completion:
                completion.finish(report, False)
            return PlainTextResponse("Model gateway unavailable", 502)

        return ModelResponse(upstream, completion, report)
