"""HTTP and WebSocket surface: the presenter's console (one page) and its API.

Port 8080 is what the gateway's public listener routes to. The `edit_image` MCP tool is
a second application on port 8081, which no public route points at (see main.py).

Local and Tailscale access use the private network entry directly. Deployments that
explicitly configure a presenter token exchange it for a cookie on the first visit.
"""
from __future__ import annotations

import asyncio
import hmac
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from .config import Settings
from .i18n import K, m
from .state import QueueFull, State

STATIC = Path(__file__).parent / "static"
LAB = Path(__file__).parent
RELEASE_ORIGIN = "http://release-console.demo.svc.cluster.local"
MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"RIFF")  # JPEG, PNG, WebP
# The page loads nothing from anywhere else, and the browser is told to hold it to that.
PAGE_HEADERS = {
    "content-security-policy": "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
                               "connect-src 'self' ws: wss:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
    "permissions-policy": "camera=(self), microphone=(), geolocation=()",
    "referrer-policy": "no-referrer", "cache-control": "no-store", "x-content-type-options": "nosniff"}
NO_TOKEN = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title data-i18n="auth.title">Presenter access · Agentic Infra Lab</title>
<link rel="icon" href="/favicon.ico" type="image/x-icon">
<script src="/static/theme.js"></script>
<link rel="stylesheet" href="/demos/assets/lab.css"><script type="module" src="/demos/assets/lab.js"></script>
<body><main class="wrap intro"><button type="button" class="locale-switch" id="lang" data-i18n-aria="lang.switch"><span lang="en" data-lang="en">EN</span> / <span lang="zh" data-lang="zh">中文</span></button>
<h1 data-i18n="auth.heading">Presenter access required</h1>
<p data-i18n="auth.link">Open the presenter link provided by the operator of this deployment.</p>
<a href="/" data-i18n="rollout.back">All demos</a>
</main></body></html>"""
TOOL_CALLS = ("sandbox_command_run", "image_edit_image")


async def favicon(_: Request) -> FileResponse:
    return FileResponse(STATIC / "favicon.ico", media_type="image/x-icon")


def error(status: int, message: str, code: str | None = None) -> JSONResponse:
    """`error` is for scripts and logs; `code` is the key of the page's own sentence for it (i18n.py)."""
    return JSONResponse({"error": message, **({"code": code} if code else {})}, status_code=status)


class BrowserOriginGuard:
    """Allow controls from the lab page and CLI. Reject writes or sockets from other sites."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        socket = scope["type"] == "websocket"
        if socket or (scope["type"] == "http" and scope["method"] not in {"GET", "HEAD", "OPTIONS"}):
            headers = Headers(scope=scope)
            site, origin = headers.get("sec-fetch-site"), headers.get("origin")
            # Fetch Metadata describes the browser-side origin even behind the tailnet HTTPS proxy.
            foreign = site in {"cross-site", "same-site"}
            if site is None and origin:
                foreign = urlsplit(origin).netloc.lower() != headers.get("host", "").lower()
            if foreign:
                if socket:
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await error(403, "cross-origin request")(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build(settings: Settings, state: State, worker=None, telemetry=None, extra_routes=()) -> Starlette:
    tasks: set[asyncio.Task] = set()   # keeps background work referenced until it ends
    drilling: set[asyncio.Task] = set()   # the drill that is under way, if one is

    def is_presenter(request: Request | WebSocket) -> bool:
        if not settings.presenter_token:
            return True
        offered = request.query_params.get("token") or request.cookies.get("ail_presenter") or ""
        return hmac.compare_digest(offered.encode(), settings.presenter_token.encode())

    def with_cookie(request: Request, response: Response) -> Response:
        if settings.presenter_token and request.query_params.get("token") and is_presenter(request):
            # Behind a TLS-terminating entry the request arrives as plain HTTP with this header.
            secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
            response.set_cookie("ail_presenter", settings.presenter_token, httponly=True, samesite="strict",
                                max_age=86400, secure=secure)
        return response

    async def read_photo(request: Request) -> tuple[bytes, dict] | JSONResponse:
        declared = int(request.headers.get("content-length") or 0)
        if declared > settings.max_upload_bytes:
            return error(413, "the photo is too large", K("err.too_large"))
        form = await request.form(max_files=1, max_fields=8)
        upload = form.get("photo")
        if upload is None or isinstance(upload, str):
            return error(400, "no photo", K("err.no_photo"))
        data = await upload.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            return error(413, "the photo is too large", K("err.too_large"))
        if not data.startswith(MAGIC):
            return error(415, "not a JPEG, PNG or WebP image", K("err.not_image"))
        return data, {key: value for key, value in form.items() if isinstance(value, str)}

    async def console(request: Request) -> Response:
        if not is_presenter(request):
            return HTMLResponse(NO_TOKEN, status_code=403, headers=PAGE_HEADERS)
        if request.query_params.get("token") or request.url.path != "/demos/image/":
            # The token goes into a cookie and out of the address: the page is on the big screen.
            return with_cookie(request, RedirectResponse("/demos/image/", status_code=303, headers={"cache-control": "no-store"}))
        return FileResponse(STATIC / "console.html", headers=PAGE_HEADERS)

    async def lab_page(request: Request) -> Response:
        catalog = request.url.path in ("/", "/demos", "/demos/")
        if not catalog and not is_presenter(request):
            return HTMLResponse(NO_TOKEN, status_code=403, headers=PAGE_HEADERS)
        canonical = "/" if catalog else "/demos/release/"
        if request.url.path != canonical or request.query_params.get("token"):
            return with_cookie(request, RedirectResponse(canonical, status_code=303,
                                                          headers={"cache-control": "no-store"}))
        file = "demos.html" if catalog else "release.html"
        if not catalog and state.simulation is not None:
            page = (LAB / file).read_text().replace("<body>", "<body data-release-preview>", 1)
            return HTMLResponse(page, headers=PAGE_HEADERS)
        return FileResponse(LAB / file, headers=PAGE_HEADERS)

    async def lab_asset(request: Request) -> Response:
        asset = request.path_params["asset"]
        if asset not in {"lab.css", "lab.js", "release.js"}:
            return Response(status_code=404)
        return FileResponse(LAB / asset, headers={"cache-control": "no-cache", "x-content-type-options": "nosniff"})

    async def release_api(request: Request) -> Response:
        if not is_presenter(request):
            return error(403, "presenter access required", K("rollout.access"))
        action = request.path_params.get("action")
        if state.simulation is not None:
            if action is None:
                return JSONResponse({"state": "idle"}, headers={"cache-control": "no-store"})
            return error(503, "release drill requires the lab cluster", K("rollout.unavailable"))
        if action is None:
            path, data = "/state", None
        else:
            if action not in {"diagnose", "repair", "reset"}:
                return error(404, "unknown operation", K("rollout.invalid"))
            if request.headers.get("x-release-console") != "1":
                return error(403, "console header required", K("rollout.access"))
            try:
                data = await request.json()
            except ValueError:
                return error(400, "invalid JSON", K("rollout.invalid"))
            if not isinstance(data, dict):
                return error(400, "invalid JSON", K("rollout.invalid"))
            path = "/actions/" + action
        try:
            async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                result = await client.request(request.method, RELEASE_ORIGIN + path, json=data,
                                              headers={"X-Release-Console": "1"})
        except httpx.RequestError:
            return error(503, "Rollout troubleshooting service unavailable", K("rollout.unavailable"))
        return Response(result.content, status_code=result.status_code, media_type="application/json",
                        headers={"cache-control": "no-store"})

    async def healthz(_: Request) -> Response:
        return JSONResponse({"ok": True, "image_backend": state.backend_name, "image_backend_real": state.backend_real,
                             "image_backend_mode": state.backend_mode})

    async def get_state(request: Request) -> Response:
        if not is_presenter(request):
            return error(403, "presenter only")
        return with_cookie(request, JSONResponse(state.snapshot()))

    async def tap(_: Request) -> Response:
        """Act 3 (a): counts and does nothing else. The gateway limits this route."""
        state.taps += 1
        return Response(status_code=204)

    async def drop(_: Request) -> Response:
        """The drill's receiving end. Nothing should ever arrive: if this counts, the guardrail failed."""
        state.drop_hits += 1
        state.publish()
        return Response(status_code=204)

    async def guardrails(request: Request) -> Response:
        if not is_presenter(request):
            return error(403, "presenter only")
        counters = await telemetry.counters() if telemetry else {}
        return JSONResponse({"source": "Prometheus, scraped from the gateway every 5 s", "taps": state.taps, **counters})

    async def trace(request: Request) -> Response:
        """One trace as rows for the timeline: of a job, or of the egress drill. From Jaeger
        when tracing is on and the trace is there; otherwise the application's own timings,
        and the answer says which."""
        if not is_presenter(request):
            return error(403, "presenter only")
        from .telemetry import now_ns, own_rows, simplify, timeline
        trace_id = request.path_params["trace"]
        job = next((j for j in state.jobs.values() if j.trace_id == trace_id), None)
        drill = state.drill if state.drill and state.drill.get("trace_id") == trace_id else None
        if job is None and drill is None:
            return error(404, "no such trace")
        tracing = bool(telemetry and settings.jaeger_url)
        own = m("trace.note.own", why=m("trace.why.late") if tracing else m("trace.why.off"))
        if job is not None:
            # A job is under way until its own span has ended: the picture is shown before that.
            started = bool(job.started_ns)
            running = started and not any(span["id"] == job.span_id for span in job.spans)
            calls = [(step.get("at"), step.get("detail", "")) for step in job.steps if step.get("tool") in TOOL_CALLS]
            waiting = own_rows([], job.started_ns, now_ns(), list(job.open_spans.values())) if running else []
            if running:   # the job's own span is sent when the job ends; until then it runs to now
                waiting.append({"service": "demo-app", "name": "demo app: job", "id": job.span_id, "parent": None,
                                "start": 0.0, "ms": (now_ns() - job.started_ns) / 1e6, "status": "", "outcome": "", "live": True})
            raw = await telemetry.trace(trace_id, job.started_ns // 1_000_000 if running else None) if telemetry and started else None
            if raw:
                rows = simplify(raw)
                known = {row["id"] for row in rows}
                rows += [row for row in waiting if row["id"] not in known]
                source = "trace"
            else:
                # The same spans the application would send to Jaeger, and each tool call as
                # the harness reported it: from the call to its return. One that has not come
                # back yet (or whose return was not reported) is a mark at the moment it was made.
                rows = (own_rows(job.spans, job.started_ns, now_ns()) if started else []) + waiting
                rows += [{"service": "harness", "name": f"tool call: {step['tool']}", "id": f"step-{n}", "parent": None,
                          "start": float(step["at"]), "ms": float(step.get("returned", step["at"]) - step["at"]), "status": "",
                          "outcome": "", "instant": "returned" not in step}
                         for n, step in enumerate(job.steps) if step.get("tool") in TOOL_CALLS and step.get("at") is not None]
                calls = [call for call in calls if call[0] is not None]
                source = "application"
        else:
            running = drill["status"] == "running"
            calls = [(None, m("tl.the_upload"))]
            raw = await telemetry.trace(trace_id) if telemetry else None
            if raw:
                rows, source = simplify(raw), "trace"
            else:
                elapsed = (time.time() - drill["started_at"]) * 1000 if running else drill.get("total_ms") or 0
                rows = [{"service": "demo-app", "name": "demo app: egress drill", "id": "drill", "parent": None,
                         "start": 0.0, "ms": float(elapsed), "status": "", "outcome": "", "live": running}]
                at, creating = drill.get("command_at"), drill.get("sandbox_ms")
                rows.append({"service": "demo-app", "name": "OpenSandbox: a sandbox for the drill", "id": "drill-sandbox",
                             "parent": "drill", "start": 0.0, "ms": float(creating if creating is not None else elapsed),
                             "status": "", "outcome": "", "live": creating is None and running})
                if at is not None:
                    took = drill.get("ms")
                    rows.append({"service": "agentgateway", "name": "tool call: sandbox_command_run", "id": "drill-call",
                                 "parent": "drill", "start": float(at), "ms": float(took if took is not None else elapsed - at),
                                 "status": "200" if took is not None else "", "outcome": "", "live": took is None and running})
                    if drill.get("refused"):
                        host = drill["target"].split("//", 1)[-1].split("/", 1)[0]
                        rows.append({"service": "agentgateway", "name": f"egress refused: {host}", "id": "drill-refused",
                                     "parent": "drill-call", "start": float(at), "ms": 0.0, "status": "403", "outcome": "",
                                     "instant": True})
                source = "application"
        rows = timeline(rows, calls)
        return JSONResponse({"source": source, "note": m(getattr(telemetry, "source_note", K("trace.note.jaeger"))) if source == "trace" else own,
                             "rows": rows, "running": running, "spans": len(rows),
                             "total_ms": max((row["start"] + row["ms"] for row in rows), default=0)})

    async def preflight(request: Request) -> Response:
        """The pre-show check: what the presenter needs to know from far away, in one answer."""
        if not is_presenter(request):
            return error(403, "presenter only")
        import httpx
        checks: dict[str, dict] = {}

        async def probe(name: str, call) -> None:
            started = asyncio.get_running_loop().time()
            try:
                detail = await asyncio.wait_for(call(), timeout=60)
                checks[name] = {"ok": True, "detail": detail}
            except Exception as exc:
                checks[name] = {"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:160]}"}
            checks[name]["ms"] = int((asyncio.get_running_loop().time() - started) * 1000)

        async with httpx.AsyncClient(timeout=50, trust_env=False) as client:
            async def model() -> str:
                reply = await client.post(f"{settings.gateway_url}/v1/chat/completions", json={
                    "model": settings.model, "max_tokens": 8,
                    "messages": [{"role": "user", "content": "Reply with the single word: ready /no_think"}]})
                reply.raise_for_status()
                return "the small model answered through the gateway"

            async def sandboxes() -> str:
                if settings.sandbox_backend == "agent-sandbox":
                    from .k8s_sandbox import health
                    return await health(settings)
                reply = await client.get(f"http://{settings.sandbox_domain}/health")
                reply.raise_for_status()
                return "OpenSandbox server healthy"

            async def tools() -> str:
                reply = await client.post(f"{settings.gateway_url}/mcp", json={})
                if reply.status_code != 401:
                    raise RuntimeError(f"/mcp without a key answered {reply.status_code}, expected 401")
                return "the gateway's tool endpoint is up and asks for a key"

            async def metrics() -> str:
                values = await telemetry.counters()
                if any(v is None for v in values.values()):
                    raise RuntimeError("Prometheus did not answer")
                return "Prometheus answers the gateway counters"

            probes = [probe("sandbox", sandboxes), probe("tools", tools), probe("metrics", metrics)]
            if settings.local_model:
                probes.append(probe("model", model))
            else:
                checks["model"] = {"ok": None, "skipped": True, "ms": 0,
                                   "detail": "External model not called by preflight; verify with an explicit job."}
            await asyncio.gather(*probes)
        last = max(state.jobs.values(), key=lambda j: j.created, default=None)
        return JSONResponse({
            "ok": all(c["ok"] for c in checks.values() if not c.get("skipped")), "checks": checks,
            "harness": settings.harness, "model_gateway": settings.model_gateway, "model": settings.model,
            "image_backend": state.backend_name, "image_backend_real": state.backend_real,
            "image_backend_mode": state.backend_mode,
            "tracing": bool(settings.jaeger_url), "busy": bool(state.running()),
            "prepared": state.prepared, "warm": settings.warm,
            "last_job": {"status": last.status, "error": last.error, "timings": last.timings} if last else None})

    async def create_job(request: Request) -> Response:
        """The console's Start: the photo and the theme in one request. One job at a time:
        a second Start while a job waits or runs is refused, whatever sent it."""
        if not is_presenter(request):
            return error(403, "presenter only")
        if state.waiting():
            return error(409, "a job is running: one at a time", K("err.busy"))
        began = time.monotonic()
        read = await read_photo(request)
        if isinstance(read, JSONResponse):
            return read
        photo, fields = read
        theme = settings.theme(fields.get("theme", ""))
        if theme is None:
            return error(400, "choose a theme", K("err.theme"))
        if state.waiting():   # another request got in while this one was being read
            return error(409, "a job is running: one at a time", K("err.busy"))
        try:
            job = state.submit(theme.instruction, theme.id, photo, origin="page")
        except QueueFull as exc:
            return error(429, str(exc), K("err.queue_full"))
        job.upload_ms = int((time.monotonic() - began) * 1000)
        state.publish()
        return JSONResponse({"id": job.id}, status_code=202)

    async def get_job(request: Request) -> Response:
        if not is_presenter(request):
            return error(403, "presenter only")
        job = state.jobs.get(request.path_params["job"])
        return JSONResponse(job.public()) if job else error(404, "no such job")

    async def image(request: Request) -> Response:
        if not is_presenter(request):
            return error(403, "presenter only")
        stem = request.path_params["name"].removesuffix(".jpg")
        source = stem.endswith("-source")          # the normalised photo, shown beside the result
        job = state.jobs.get(stem.removesuffix("-source"))
        path = settings.data_dir / "images" / f"{job.id}{'-source' if source else ''}.jpg" if job else None
        if path is None or not path.exists():
            return error(404, "no such image")
        return FileResponse(path, media_type="image/jpeg", headers={"cache-control": "no-store"})

    async def control(request: Request) -> Response:
        """Presenter controls: one action per request."""
        if not is_presenter(request):
            return error(403, "presenter only")
        action = request.path_params["action"]
        if action == "photo":
            read = await read_photo(request)
            if isinstance(read, JSONResponse):
                return read
            state.stage_photo = read[0]
        elif action == "testcard":
            # For the checks: a synthetic group picture (nobody real) becomes the stage photo.
            from . import testcard
            state.stage_photo = testcard.draw()
        elif action == "start":
            # For the checks (hack/preshow.sh --job, make verify): a job from the photo set before.
            body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
            theme = settings.theme(str(body.get("theme") or ""))
            if state.stage_photo is None or theme is None:
                return error(409, "needs a photo (control/photo or control/testcard) and a theme")
            try:
                state.submit(theme.instruction, theme.id, state.stage_photo)
            except QueueFull as exc:
                return error(429, str(exc))
        elif action == "drill":
            if worker is None:
                return error(503, "no worker", K("err.no_worker"))
            # The task itself is looked at, not what it has written yet: a second press
            # that arrives before the drill has said it is running must not start another.
            if drilling or (state.drill and state.drill["status"] == "running"):
                return error(409, "a drill is running", K("err.drill_busy"))
            task = asyncio.create_task(worker.drill())
            tasks.add(task)
            drilling.add(task)
            task.add_done_callback(tasks.discard)
            task.add_done_callback(drilling.discard)
        elif action == "purge":
            for job in list(state.jobs.values()):
                if job.status in ("done", "failed"):
                    (settings.data_dir / "images" / f"{job.id}.jpg").unlink(missing_ok=True)
                    (settings.data_dir / "images" / f"{job.id}-source.jpg").unlink(missing_ok=True)
                    del state.jobs[job.id]
            state.stage_photo = None
        else:
            return error(404, "no such control")
        state.publish()
        return JSONResponse(state.snapshot())

    async def socket(websocket: WebSocket) -> None:
        if not is_presenter(websocket):
            await websocket.close(code=4403)
            return
        await websocket.accept()
        inbox: asyncio.Queue[str] = asyncio.Queue(maxsize=1)
        state.clients.add(inbox)
        state.publish()
        try:
            while True:
                await websocket.send_text(await inbox.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            state.clients.discard(inbox)

    return Starlette(middleware=[Middleware(BrowserOriginGuard)], routes=[
        Route("/", lab_page), Route("/favicon.ico", favicon), Route("/screen", console), Route("/healthz", healthz),
        Route("/demos", lab_page), Route("/demos/", lab_page), Route("/demos/assets/{asset}", lab_asset),
        Route("/demos/image/", console), Route("/demos/image", console),
        Route("/demos/release", lab_page),
        Route("/demos/release/", lab_page),
        Route("/demos/release/state", release_api),
        Route("/demos/release/actions/{action}", release_api, methods=["POST"]),
        Route("/api/state", get_state),
        Route("/api/tap", tap, methods=["POST"]), Route("/api/jobs", create_job, methods=["POST"]),
        Route("/api/drop", drop, methods=["POST", "PUT"]),
        Route("/api/guardrails", guardrails), Route("/api/trace/{trace}", trace), Route("/api/preflight", preflight),
        Route("/api/jobs/{job}", get_job), Route("/api/images/{name}", image),
        Route("/api/control/{action}", control, methods=["POST"]), *extra_routes,
        WebSocketRoute("/ws", socket), Mount("/static", StaticFiles(directory=STATIC)),
    ])
