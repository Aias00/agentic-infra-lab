"""Public lab routes. Keep the original demo application's presenter gate."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

ROOT = Path(__file__).parent
CATALOG = ROOT / "catalog"
DEMO = "http://demo-app.demo.svc.cluster.local:8080"
API = "http://ail-kagent-pi-control-plane:32085"
HEADERS = {
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
}
FILES = {"/demos/assets/lab.css": CATALOG / "lab.css"}
for lang in ["en", "zh"]:
    FILES[f"/static/strings.{lang}.json"] = CATALOG / f"strings.{lang}.json"
for asset in ("sre.js", "sre.css", "strings.en.json", "strings.zh.json"):
    FILES["/demos/sre/" + asset] = ROOT / asset


async def asset(request):
    return FileResponse(FILES[request.url.path], headers=HEADERS)


async def page(request):
    path = request.url.path
    catalog = path in ("/", "/demos", "/demos/")
    if path == "/demos/sre":
        return RedirectResponse("/demos/sre/", status_code=308)
    if request.method == "POST":
        origin = request.headers.get("origin")
        if (request.headers.get("x-sre-console") != "1"
                or request.headers.get("sec-fetch-site") in ("cross-site", "same-site")
                or (origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower())):
            return Response(status_code=403)
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            # The release page uses the same presenter cookie. Do not copy it
            # to the coordinator or any actor.
            check = await client.get(DEMO + ("/" if catalog else "/demos/release/"),
                                     params={"token": request.query_params["token"]} if "token" in request.query_params else {},
                                     headers={"Cookie": request.headers.get("cookie", ""),
                                              "X-Forwarded-Proto": request.headers.get("x-forwarded-proto", "http")})
            if check.status_code == 403:
                return Response(status_code=403)
            if check.is_redirect or (catalog and path != "/"):
                response = RedirectResponse("/" if catalog else "/demos/sre/", status_code=303, headers=HEADERS)
                if "set-cookie" in check.headers:
                    response.headers["set-cookie"] = check.headers["set-cookie"]
                return response
            check.raise_for_status()
            if catalog or path == "/demos/sre/":
                return FileResponse(CATALOG / "demos.html" if catalog else ROOT / "index.html", headers=HEADERS)
            payload = None
            if request.method == "POST":
                if not 0 < int(request.headers.get("content-length", "0")) <= 128:
                    return Response(status_code=413)
                payload = await request.json()
                if payload not in ({"language": "zh"}, {"language": "en"}):
                    return Response(status_code=400)
            result = await client.request(request.method, API + ("/diagnose" if payload else "/state"),
                                          headers={"Authorization": "Bearer " + os.environ["SRE_KEY"]}, json=payload)
            if result.status_code not in (200, 202, 409):
                return Response(status_code=502)
            return JSONResponse(result.json(), status_code=result.status_code, headers=HEADERS)
    except httpx.HTTPError:
        return Response(status_code=503)
    except ValueError:
        return Response(status_code=400)


app = Starlette(routes=[Route(path, asset) for path in FILES] + [
    Route(path, page) for path in ("/", "/demos", "/demos/", "/demos/sre", "/demos/sre/", "/demos/sre/state")
] + [Route("/demos/sre/diagnose", page, methods=["POST"])])

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8181, proxy_headers=False, access_log=False)
