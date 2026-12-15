"""A role-bound HTTP tool for the three kagent actors in the private lab."""
import os
import re
import secrets
import json

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

if __package__:
    from .evidence import collect
else:
    from evidence import collect

ROLES = ("kubernetes", "metrics", "logs")


def app_for(keys):
    if len(set(keys.values())) != 3 or any(len(keys[r]) < 32 for r in ROLES):
        raise ValueError("Three distinct keys are required")

    async def observe(request):
        auth = request.headers.get("authorization", "").encode()
        role = next((name for name in ROLES if secrets.compare_digest(auth, ("Bearer " + keys[name]).encode())), None)
        if not role:
            return JSONResponse({}, 401)
        if not 0 < int(request.headers.get("content-length") or 0) <= 256:
            return JSONResponse({}, 413)
        try:
            body = json.loads(await request.body())
            if (not isinstance(body, dict) or set(body) != {"role", "run_id"} or body["role"] != role
                    or not re.fullmatch("[a-f0-9]{32}", body["run_id"])):
                return JSONResponse({}, 403)
        except (ValueError, TypeError):
            return JSONResponse({}, 400)
        try:
            result = await collect(role)
            print("read", body["run_id"], role, result["source"], flush=True)
            return JSONResponse(result)
        except (OSError, ValueError, KeyError, IndexError, TypeError, httpx.HTTPError) as exc:
            print("read failed", role, type(exc).__name__, flush=True)
            return JSONResponse({}, 502)

    return Starlette(routes=[Route("/observe", observe, methods=["POST"])])


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app_for({r: os.environ["KEY_" + r.upper()] for r in ROLES}),
                host="0.0.0.0", port=8181, access_log=False, proxy_headers=False)
