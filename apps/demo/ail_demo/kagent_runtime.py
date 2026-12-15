"""Release-only client for the authenticated kagent Pi relay."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
import time
from urllib.parse import urlsplit

import httpx

from . import agent

TOOLS = {"deployment", "pods", "events", "endpoints"}
MAX_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Relay:
    url: str
    key: str = field(repr=False)


def configured_relay(settings) -> Relay | None:
    url = os.environ.get("AIL_RELEASE_KAGENT_URL", "")
    key = os.environ.get("AIL_RELEASE_KAGENT_KEY", "")
    if not url and not key:
        return None
    parsed = urlsplit(url)
    if (not url or not key or parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or any(c.isspace() for c in url + key)):
        raise ValueError("Invalid release kagent relay configuration")
    try:
        parsed.port
    except ValueError:
        raise ValueError("Invalid release kagent relay configuration") from None
    if settings.harness != "pi" or settings.model_gateway != "hiroute":
        raise ValueError("The release kagent relay requires Pi and HiRoute")
    return Relay(url.rstrip("/"), key)


def checked_response(payload, *, request_window=None):
    """Check the observed calls before publishing any steps or model usage."""
    if not isinstance(payload, dict) or set(payload) != {"summary", "events", "usage"}:
        raise ValueError("Invalid kagent result")
    summary, events, usage = (payload[k] for k in ("summary", "events", "usage"))
    if not isinstance(summary, str) or not summary.strip() or not isinstance(events, list) or not isinstance(usage, list):
        raise ValueError("Invalid kagent result")
    if len(events) > 100 or len(usage) > 12:
        raise ValueError("Invalid kagent result")
    pending = None
    seen = set()
    checked = []
    last_at = None
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
            raise ValueError("Invalid kagent tool event")
        data = event["data"]
        at_ms = event.get("at_ms")
        if "at_ms" in event:
            if (type(at_ms) is not int or not 0 <= at_ms <= (1 << 53) - 1 or request_window is None
                    or not request_window[0] <= at_ms <= request_window[1]
                    or (last_at is not None and at_ms < last_at)):
                raise ValueError("Invalid kagent tool timestamp")
            last_at = at_ms
        if event.get("type") == "tool/call":
            name, ident = data.get("name"), data.get("callId")
            if (pending is not None or not isinstance(ident, str) or not ident or ident in seen
                    or name not in {"mcp__tools__" + t for t in TOOLS}
                    or not isinstance(data.get("arguments"), str) or json.loads(data["arguments"]) != {}):
                raise ValueError("Invalid kagent tool call")
            pending = ident
            seen.add(ident)
            checked.append({"type": "tool/call", "data": {"name": name, "callId": ident, "arguments": "{}"}})
        elif event.get("type") == "tool/result":
            message = data.get("message")
            if (not isinstance(message, dict) or pending is None or message.get("toolCallId") != pending
                    or type(message.get("isError")) is not bool):
                raise ValueError("Invalid kagent tool result")
            content = message.get("content")
            if (not isinstance(content, list) or not content or any(not isinstance(c, dict)
                    or c.get("type") != "text" or not isinstance(c.get("text"), str) for c in content)):
                raise ValueError("Invalid kagent tool content")
            checked.append({"type": "tool/result", "data": {"message": {
                "toolCallId": pending, "isError": message["isError"],
                "content": [{"type": "text", "text": c["text"]} for c in content]}}})
            pending = None
        else:
            raise ValueError("Invalid kagent tool event")
        if "at_ms" in event:
            checked[-1]["at_ms"] = at_ms
    if pending is not None or not seen:
        raise ValueError("Incomplete kagent tool events")
    reports = []
    for record in usage:
        if (not isinstance(record, dict) or not isinstance(record.get("model"), str)
                or type(record.get("ok")) is not bool):
            raise ValueError("Invalid kagent model usage")
        result = {"model": record["model"], "ok": record["ok"]}
        for key in ("elapsed_ms", "ttft_ms", "input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
            if key in record:
                value = record[key]
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise ValueError("Invalid kagent model usage")
                if key.endswith("tokens") and type(value) is not int:
                    raise ValueError("Invalid kagent token count")
                result[key] = value
        reports.append(result)
    return summary, checked, reports


class KagentRuntime:
    def __init__(self, settings, relay: Relay, traceparent: str, system_prompt: str):
        self.settings, self.relay, self.traceparent = settings, relay, traceparent
        self.system_prompt = system_prompt + "\nGive the finding, supporting evidence and next action in at most three short sentences."
        self.client = None
        self.started_at = 0.0
        self.start_ms = 0

    async def start(self):
        self.client = httpx.AsyncClient(timeout=self.settings.agent_timeout_seconds, trust_env=False,
                                        follow_redirects=False)
        self.started_at = time.monotonic()
        return self

    async def run_prompt(self, prompt, on_step, *, on_model=None):
        if self.client is None:
            raise RuntimeError("kagent runtime has not started")
        try:
            request_started_ms = time.time_ns() // 1_000_000
            async with self.client.stream("POST", self.relay.url + "/invoke",
                    headers={"Authorization": "Bearer " + self.relay.key}, json={
                        "prompt": agent.model_prompt(self.settings, prompt),
                        "systemPrompt": agent.model_prompt(self.settings, self.system_prompt),
                        "traceparent": self.traceparent}) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise ValueError("kagent result too large")
            request_finished_ms = time.time_ns() // 1_000_000
            summary, events, usage = checked_response(json.loads(body),
                request_window=(request_started_ms, request_finished_ms))
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            raise RuntimeError("kagent diagnosis failed") from None
        for event in events:
            on_step(event)
        if on_model:
            for record in usage:
                on_model(record)
        return summary

    async def close(self):
        client, self.client = self.client, None
        if client:
            await client.aclose()
