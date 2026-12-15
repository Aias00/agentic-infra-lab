"""The photo demo's existing command_run MCP contract for Kubernetes Agent Sandbox."""
import re
import shlex
import socket

from .config import Settings
from .k8s_sandbox import run_mcp


def permitted(command: str, settings: Settings) -> str:
    """Accept the two photo steps, the readiness check and the fixed network drill."""
    if command in ("normalize", "finish", "true"):
        return command
    parts = shlex.split(command)
    if (len(parts) == 5 and parts[:3] == ["python3", "/opt/ail/upload.py", settings.drill_target]
            and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-01", parts[3])
            and parts[4] == f"http://{socket.gethostbyname(settings.egress_host)}:8080/api/drop"):
        return shlex.join(parts)
    raise ValueError("Unsupported sandbox command")


async def command_run(sandbox_id: str, command: str, background: bool = False,
                      connect_if_missing: bool = True) -> dict:
    """Execute normalize or finish in this photo sandbox. Use foreground mode."""
    if background:
        raise ValueError("Only foreground commands are supported")
    status, text = await run_mcp(sandbox_id, permitted(command, Settings()))
    return {"exit_code": status, "text": text}


def serve():
    import uvicorn
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("sandbox")
    server.tool()(command_run)
    app = server.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning", access_log=False)


if __name__ == "__main__":
    serve()
