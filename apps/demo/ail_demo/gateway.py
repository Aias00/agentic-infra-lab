"""Calls to Agentgateway's MCP endpoint made by the application itself.

The application and Pi use separate operator and agent credentials.
"""
from __future__ import annotations

import json

import httpx

ACCEPT = "application/json, text/event-stream"


def _result(response: httpx.Response) -> dict:
    """The JSON-RPC message of a Streamable HTTP answer, plain JSON or a one-event stream."""
    if response.status_code >= 400:
        raise RuntimeError(f"gateway /mcp answered HTTP {response.status_code}: {response.text[:200]}")
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        for line in response.text.splitlines():
            if line.startswith("data:"):
                message = json.loads(line[5:])
                if "result" in message or "error" in message:
                    return message
        raise RuntimeError("no JSON-RPC answer in the event stream")
    return response.json()


async def call_tool(gateway_url: str, key: str, tool: str, arguments: dict, *, traceparent: str | None = None,
                    timeout: float = 120.0, mcp_path: str = "/mcp") -> dict:
    return await _request(gateway_url, key, "tools/call", {"name": tool, "arguments": arguments},
                          traceparent, timeout, mcp_path)


async def list_tools(gateway_url: str, key: str, *, traceparent: str, mcp_path: str) -> list[dict]:
    result = await _request(gateway_url, key, "tools/list", {}, traceparent, 15, mcp_path)
    return result["tools"]


async def _request(gateway_url, key, method, params, traceparent, timeout, mcp_path) -> dict:
    """One short MCP session for discovery or a single call."""
    headers = {"Authorization": f"Bearer {key}", "Accept": ACCEPT, "Content-Type": "application/json"}
    if traceparent:
        headers["traceparent"] = traceparent
    url = gateway_url.rstrip("/") + mcp_path
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        init = await client.post(url, headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "ail-demo", "version": "0"}}})
        if "error" in _result(init):
            raise RuntimeError("MCP initialization failed")
        if session := init.headers.get("mcp-session-id"):
            headers["Mcp-Session-Id"] = session
        await client.post(url, headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        answer = _result(await client.post(url, headers=headers, json={
            "jsonrpc": "2.0", "id": 2, "method": method, "params": params}))
        if "error" in answer:
            raise RuntimeError(f"{method}: {answer['error'].get('message', answer['error'])}")
        return answer["result"]


def tool_text(result: dict) -> str:
    """The text a command printed, out of an MCP tool result, whatever shape the server gave it."""
    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("text"), str):
                text = node["text"]
                try:
                    walk(json.loads(text))      # a JSON document carried as text
                except ValueError:
                    found.append(text)
            for key, value in node.items():
                if key != "text":
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(result.get("structuredContent") or result.get("content") or result)
    return "\n".join(dict.fromkeys(found))
