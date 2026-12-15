"""Narrow cross-Kind relays. Each pod serves one role and has its own key."""
import json
import os
import re
import secrets
import uuid

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

TOOLS = {"deployment", "pods", "events", "endpoints"}
CONTROLLER = "http://kagent-controller.kagent.svc.cluster.local:8083/agents/kagent/pi-release"
GATEWAY = "http://inference-gateway.inference.svc.cluster.local"


async def invoke(body):
    if set(body) != {"prompt", "systemPrompt", "traceparent"} or not all(
            isinstance(body[k], str) and 0 < len(body[k]) <= 4096 for k in ("prompt", "systemPrompt")):
        raise ValueError()
    message_id = str(uuid.uuid4())
    message = {"role": "ROLE_USER", "messageId": message_id, "parts": [{"text": json.dumps(body)}]}
    async with httpx.AsyncClient(trust_env=False, timeout=115) as client:
        r = await client.post(CONTROLLER, headers={"A2A-Version": "1.0", "X-User-Id": "pi-release-lab"},
                              json={"jsonrpc": "2.0", "method": "SendMessage", "id": message_id,
                                    "params": {"message": message}})
        r.raise_for_status()
    task = r.json()["result"]["task"]
    state = task["status"]["state"]
    print("A2A", body["traceparent"], state, flush=True)
    if state != "TASK_STATE_COMPLETED":
        raise RuntimeError()
    return json.loads(task["status"]["message"]["parts"][0]["text"])


async def read(path, body):
    from ail_demo import gateway
    from ail_demo.config import _key

    key = _key("AIL_MCP_KEY_AGENT")
    options = {"traceparent": body["traceparent"], "mcp_path": "/release/mcp"}
    if path == "/list" and set(body) == {"traceparent"}:
        tools = await gateway.list_tools(GATEWAY, key, **options)
        return {"tools": [t for t in tools if t["name"] in TOOLS]}
    if (path != "/call" or set(body) != {"traceparent", "name", "arguments"}
            or body["name"] not in TOOLS or body["arguments"] != {}):
        raise ValueError()
    result = await gateway.call_tool(GATEWAY, key, body["name"], {}, timeout=15, **options)
    print("MCP", body["traceparent"], body["name"], "error" if result.get("isError") else "ok", flush=True)
    return result


def create_app(role, key):
    if role not in ("tools", "invoke") or len(key) < 32:
        raise ValueError("Invalid relay configuration")

    async def handle(request: Request):
        auth = request.headers.get("authorization", "").encode()
        if not secrets.compare_digest(auth, ("Bearer " + key).encode()):
            return JSONResponse({"error": "unauthorized"}, 401)
        try:
            payload = bytearray()
            async for block in request.stream():
                payload.extend(block)
                if len(payload) > 32768:
                    return JSONResponse({"error": "too large"}, 413)
            body = json.loads(payload)
            if not isinstance(body, dict) or not re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]", body.get("traceparent", "")):
                raise ValueError()
            result = await invoke(body) if role == "invoke" else await read(request.url.path, body)
            return JSONResponse(result)
        except (ValueError, TypeError):
            return JSONResponse({"error": "invalid request"}, 400)
        except (httpx.HTTPError, RuntimeError, KeyError, IndexError) as exc:
            print(role, type(exc).__name__, flush=True)
            return JSONResponse({"error": "upstream failed"}, 502)

    paths = ["/invoke"] if role == "invoke" else ["/list", "/call"]
    return Starlette(routes=[Route(path, handle, methods=["POST"]) for path in paths])


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(os.environ["ROLE"], os.environ["RELAY_KEY"]),
                host="0.0.0.0", port=8181, proxy_headers=False, access_log=False)
