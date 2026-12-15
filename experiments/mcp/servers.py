"""Narrow, authenticated MCP endpoints for both arms of the experiment."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import hmac
import os

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount

from ail_demo.release_tools import reader_app


def authenticated(app, agent_key, operator_app=None, operator_key=None):
    """The direct path must still have role-specific tool lists and calls."""
    @asynccontextmanager
    async def lifespan(_):
        async with AsyncExitStack() as stack:
            for endpoint in (app, operator_app):
                if endpoint:
                    await stack.enter_async_context(endpoint.router.lifespan_context(endpoint))
            yield

    async def dispatch(scope, receive, send):
        auth = dict(scope["headers"]).get(b"authorization", b"")
        if hmac.compare_digest(auth, b"Bearer " + agent_key.encode()):
            target = app
        elif operator_app and hmac.compare_digest(auth, b"Bearer " + operator_key.encode()):
            target = operator_app
        else:
            return await Response(status_code=401)(scope, receive, send)
        if scope["path"] == "/release/mcp":
            scope = dict(scope, path="/mcp", raw_path=b"/mcp")
        await target(scope, receive, send)

    return Starlette(routes=[Mount("/", app=dispatch)], lifespan=lifespan)


def photo_app(context):
    async def sandbox_command_run(sandbox_id: str, command: str, background: bool = False,
                                  connect_if_missing: bool = True) -> dict:
        """Run normalize or finish in the active photo sandbox in the foreground."""
        if background or command not in ("true", "normalize", "finish"):
            raise ValueError("Unsupported operation")
        worker = context.get("worker")
        boxes = list(worker.sandboxes.values()) if worker else [context.get("probe")]
        box = next((box for box in boxes if box and box.id == sandbox_id), None)
        if box is None:
            raise ValueError("No matching experiment sandbox")
        code, text = await box.run(command)
        return {"exit_code": code, "text": text}

    async def image_edit_image(prompt: str) -> dict:
        """Start the photo edit. Send the instruction as one English sentence."""
        if not context.get("worker"):
            context["unexpected_edit"] = True
            return {"ok": False, "error": "No active job"}
        return await context["worker"].edit_image(prompt)

    def server(operator):
        mcp = MCPServer("photo")
        mcp.tool()(sandbox_command_run)
        if not operator:
            mcp.tool()(image_edit_image)
        return mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")

    return authenticated(server(False), os.environ["PHOTO_AGENT"], server(True), os.environ["PHOTO_OPERATOR"])


def service(app):
    return uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=18081,
                                        log_level="warning", access_log=False))


if __name__ == "__main__":
    asyncio.run(service(authenticated(reader_app(), os.environ["READER_AGENT"])).serve())
