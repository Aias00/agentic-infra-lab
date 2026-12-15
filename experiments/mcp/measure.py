"""Measure authenticated MCP discovery and calls from the in-cluster test client.

``routes`` maps gateway/direct and optional Higress to photo/release tuples of URL, agent key and
operator key. Output contains timings and tool metadata digests, never grants,
URLs, sandbox IDs, response text or exception messages.
"""
from __future__ import annotations

import hashlib
import json
import os
from time import perf_counter

import httpx

PROTOCOL = "2025-06-18"
EXPECTED = {
    "photo": {"sandbox_command_run", "image_edit_image"},
    "release": {"deployment", "pods", "events", "endpoints"},
}
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": PROTOCOL, "capabilities": {},
               "clientInfo": {"name": "ail-mcp-compare", "version": "1"}},
}


class ProbeError(Exception):
    """A body-free measurement failure suitable for recorded evidence."""
    def __init__(self, stage, status=None):
        super().__init__(stage)
        self.stage = stage
        self.status = status


def _message(response, stage):
    if not response.is_success:
        raise ProbeError(stage, response.status_code)
    try:
        if response.headers.get("content-type", "").lower().startswith("text/event-stream"):
            for event in response.text.replace("\r\n", "\n").split("\n\n"):
                data = "\n".join(line[5:].lstrip(" ") for line in event.splitlines()
                                 if line.startswith("data:"))
                if not data or data == "[DONE]":
                    continue
                message = json.loads(data)
                if isinstance(message, dict) and ("result" in message or "error" in message):
                    return message
            raise ProbeError(stage + "_missing_result")
        message = response.json()
        if not isinstance(message, dict) or ("result" not in message and "error" not in message):
            raise ProbeError(stage + "_missing_result")
        return message
    except (ValueError, TypeError):
        raise ProbeError(stage + "_invalid_json") from None


class Session:
    """One new TCP client and MCP session, reused for discovery and the timed call."""
    def __init__(self, url, key):
        self.url = url
        self.headers = {"Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json"}
        if key:
            self.headers["Authorization"] = "Bearer " + key
        self.client = httpx.AsyncClient(timeout=45, trust_env=False, follow_redirects=False)
        self.next_id = 2

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    async def initialize(self):
        response = await self.client.post(self.url, headers=self.headers, json=INITIALIZE)
        message = _message(response, "initialize")
        if "error" in message:
            raise ProbeError("initialize_rpc_error", response.status_code)
        result = message.get("result", {})
        if not isinstance(result, dict) or result.get("protocolVersion") != PROTOCOL:
            raise ProbeError("protocol_version")
        self.server_name = result.get("serverInfo", {}).get("name")
        self.headers["MCP-Protocol-Version"] = PROTOCOL
        if session := response.headers.get("mcp-session-id"):
            self.headers["Mcp-Session-Id"] = session
        response = await self.client.post(self.url, headers=self.headers, json={
            "jsonrpc": "2.0", "method": "notifications/initialized"})
        if not response.is_success:
            raise ProbeError("initialized", response.status_code)

    async def rpc(self, method, params=None):
        self.next_id += 1
        request = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            request["params"] = params
        response = await self.client.post(self.url, headers=self.headers, json=request)
        if response.status_code == 400 and method == "tools/call":
            # An unauthorized tool is hidden by Agentgateway (JSON-RPC unknown resource).
            return response.json(), response.status_code
        return _message(response, method), response.status_code

    async def tools(self):
        message, _ = await self.rpc("tools/list", {})
        result = message.get("result", {})
        if "error" in message or not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise ProbeError("tools_list")
        # These small endpoints should fit in one page. Otherwise timing is incomplete.
        if result.get("nextCursor"):
            raise ProbeError("tools_list_pagination")
        tools = result["tools"]
        names = [tool.get("name") if isinstance(tool, dict) else None for tool in tools]
        if any(not isinstance(name, str) for name in names) or len(names) != len(set(names)):
            raise ProbeError("tools_list_names")
        return tools, sorted(names)


def _objects(value):
    """Unwrap JSON carried by MCP text blocks without returning their raw content."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _objects(item)
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return
        if isinstance(decoded, (dict, list)):
            yield from _objects(decoded)


def _valid_call(endpoint, message):
    result = message.get("result")
    if "error" in message or not isinstance(result, dict) or result.get("isError"):
        return False
    objects = list(_objects(result))
    if endpoint == "release":
        return any(obj.get("name") == "checkout" and obj.get("namespace") == "release-demo"
                   and isinstance(obj.get("ready"), int) and isinstance(obj.get("desired"), int)
                   and isinstance(obj.get("probe_port"), int) and isinstance(obj.get("container_port"), int)
                   for obj in objects)
    exits = [obj["exit_code"] for obj in objects if "exit_code" in obj]
    if not exits or any(type(code) is not int or code != 0 for code in exits):
        return False
    # A true command has no stdout or stderr. Validate both direct and execd shapes.
    for obj in objects:
        if "exit_code" in obj and obj.get("text", "").strip():
            return False
        for key in ("stdout", "stderr"):
            output = obj.get(key)
            if isinstance(output, str) and output.strip():
                return False
            if isinstance(output, list) and any(isinstance(item, dict) and item.get("text", "").strip()
                                               for item in output):
                return False
    return True


def _failure(exc):
    if isinstance(exc, ProbeError):
        return {"error_stage": exc.stage, **({"http_status": exc.status} if exc.status else {})}
    # httpx exceptions include request URLs in their text. Record only their class.
    return {"error_type": type(exc).__name__}


async def _policy(mode, endpoint, route):
    url, _, operator = route
    row = {"kind": "policy", "mode": mode, "endpoint": endpoint, "ok": False}
    try:
        async with Session(url, "") as session:
            response = await session.client.post(url, headers=session.headers, json=INITIALIZE)
            row["no_auth_status"] = response.status_code
        if mode == "higress":
            async with Session(url, route[1]) as session:
                session.headers["x-envoy-allow-mcp-tools"] = "sandbox_command_run" if endpoint == "photo" else "deployment"
                await session.initialize()
                row["mcp_server"] = session.server_name
                _, row["restricted_tools"] = await session.tools()
                if os.environ.get("HIGRESS_MODE") == "native":
                    expected = ["sandbox_command_run"] if endpoint == "photo" else ["deployment"]
                    if row["mcp_server"] != "ail-higress-" + endpoint or row["restricted_tools"] != expected:
                        raise ProbeError("higress_native_filter")
        async with Session(url, operator) as session:
            try:
                await session.initialize()
                _, names = await session.tools()
                row.update(operator_status=200, operator_tools=names)
                if endpoint == "photo":
                    try:
                        message, status = await session.rpc("tools/call", {
                            "name": "image_edit_image", "arguments": {"prompt": "synthetic permission check"}})
                        error = message.get("error", {})
                        result = message.get("result", {})
                        blocked = (error.get("code") == -32602 and error.get("message") == "unknown resource") or (
                            result.get("isError") is True and any(
                                item.get("text", "").lower() == "unknown tool: image_edit_image"
                                for item in result.get("content", [])))
                    except ProbeError as exc:
                        status = exc.status
                        blocked = status in (401, 403)
                    row.update(forbidden_call_blocked=blocked, forbidden_call_status=status)
                    valid_operator = names == ["sandbox_command_run"] and blocked
                else:
                    valid_operator = names == []
            except ProbeError as exc:
                row.update(operator_status=exc.status, operator_tools=[], operator_error=exc.stage)
                valid_operator = endpoint == "release" and exc.status in (401, 403)
        row["ok"] = row["no_auth_status"] == 401 and valid_operator
    except Exception as exc:
        row.update(_failure(exc))
    return row


def order(routes, index):
    """Rotate the starting arm across paired observations."""
    modes = list(routes)
    offset = index % len(modes)
    return modes[offset:] + modes[:offset]


async def benchmark(routes, sandbox_id, rounds, emit):
    """Return whether every measured call and authorization check passed.

    Caller supplies an idle photo worker and its own sandbox. The only timed
    sandbox command is true. The release tool reads the fixed checkout fixture.
    Failed policy checks stop further measurements before any timed workload.
    """
    if (set(routes) not in ({"gateway", "direct"}, {"gateway", "direct", "higress"})
            or type(rounds) is not int or not 1 <= rounds <= 1000):
        raise ValueError("Expected gateway, direct and optionally Higress, with 1..1000 rounds")
    for endpoints in routes.values():
        if set(endpoints) != set(EXPECTED) or any(len(route) != 3 for route in endpoints.values()):
            raise ValueError("Expected photo and release URL/key/key tuples")
    if not isinstance(sandbox_id, str) or not sandbox_id:
        raise ValueError("A sandbox is required")
    policies = []
    for mode in routes:
        for endpoint in EXPECTED:
            row = await _policy(mode, endpoint, routes[mode][endpoint])
            emit(**row)
            policies.append(row["ok"])
    if not all(policies):
        return False
    passed = True
    for index in range(rounds):
        for mode in order(routes, index):
            for endpoint in EXPECTED:
                url, agent, _ = routes[mode][endpoint]
                row = {"kind": "rpc", "mode": mode, "endpoint": endpoint,
                       "index": index, "ok": False}
                try:
                    async with Session(url, agent) as session:
                        start = perf_counter()
                        await session.initialize()
                        tools, names = await session.tools()
                        row.update(discovery_ms=round((perf_counter() - start) * 1000, 3), tools=names)
                        if set(names) != EXPECTED[endpoint]:
                            raise ProbeError("agent_tool_allowlist")
                        encoded = json.dumps(sorted(tools, key=lambda tool: tool["name"]),
                                             sort_keys=True, separators=(",", ":")).encode()
                        row["schema_sha256"] = hashlib.sha256(encoded).hexdigest()
                        arguments = {"sandbox_id": sandbox_id, "command": "true", "connect_if_missing": True}
                        params = {"name": "sandbox_command_run", "arguments": arguments} if endpoint == "photo" else {
                            "name": "deployment", "arguments": {}}
                        start = perf_counter()
                        message, _ = await session.rpc("tools/call", params)
                        row["call_ms"] = round((perf_counter() - start) * 1000, 3)
                        row["ok"] = _valid_call(endpoint, message)
                except Exception as exc:
                    row.update(_failure(exc))
                emit(**row)
                passed &= row["ok"]
    return passed
