"""Tests of the demo application that need no cluster, no model and no network."""
import asyncio
import base64
import dataclasses
import io
import json

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from ail_demo import agent, web
from ail_demo.config import Settings
from ail_demo.imaging import AVOID, KEEP_PEOPLE, BackendError, adapters, make_backend
from ail_demo.state import QueueFull, State


def jpeg(size=(64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, "JPEG")
    return buffer.getvalue()


def settings(tmp_path, **changes) -> Settings:
    return dataclasses.replace(Settings(), data_dir=tmp_path, presenter_token="secret-token", **changes)


def test_queue_is_bounded(tmp_path):
    state = State(settings(tmp_path, max_queue_length=2))
    state.submit("x", None, b"p")
    state.submit("x", None, b"p")
    with pytest.raises(QueueFull):
        state.submit("x", None, b"p")


# -- the application has one user: everything but three paths needs the presenter token
def test_everything_needs_the_token_and_the_token_leaves_the_address(tmp_path):
    conf = settings(tmp_path)
    state = State(conf)
    client = TestClient(web.build(conf, state), follow_redirects=False)
    job = state.submit("x", None, b"p")
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / f"{job.id}.jpg").write_bytes(jpeg())
    assert client.get("/demos/image/").status_code == 403 and "secret-token" not in client.get("/demos/image/").text
    for path in ("/api/state", f"/api/jobs/{job.id}", f"/api/images/{job.id}.jpg", "/api/guardrails", "/api/preflight",
                 f"/api/trace/{job.trace_id}", "/screen"):
        assert client.get(path).status_code == 403, path
    for path in ("/api/jobs", "/api/control/drill", "/api/control/purge", "/api/control/photo"):
        assert client.post(path).status_code == 403, path
    with pytest.raises(Exception):
        with client.websocket_connect("/ws"):
            pass
    assert client.post("/api/control/purge?token=wrong").status_code == 403
    # what answers without it gives nothing out: a health word, and two counters
    assert set(client.get("/healthz").json()) == {"ok", "image_backend", "image_backend_real", "image_backend_mode"}
    assert client.post("/api/tap").status_code == 204 and client.post("/api/drop").status_code == 204
    assert (state.taps, state.drop_hits) == (1, 1)
    # the vote, the phone page and what the phones reported are gone
    presenter = TestClient(web.build(conf, state), cookies={"ail_presenter": "secret-token"})
    for path in ("/api/vote", "/api/tap-report", "/api/control/vote-open", "/api/control/view", "/static/phone.html"):
        assert presenter.post(path).status_code in (404, 405), path

    # the link carries the token once; the page is then loaded without it, so it is not on the big screen
    first = client.get("/?token=secret-token")
    assert first.status_code == 303 and first.headers["location"] == "/" and "ail_presenter=secret-token" in first.headers["set-cookie"]
    assert "httponly" in first.headers["set-cookie"].lower()
    page = client.get("/demos/image/")
    assert page.status_code == 200 and "secret-token" not in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"
    assert client.get("/screen").headers["location"] == "/demos/image/"          # the old address of the big screen
    assert client.get("/api/state").json()["job"]["id"] == job.id
    with client.websocket_connect("/ws") as socket:
        assert socket.receive_json()["job"]["id"] == job.id


def test_private_entry_works_without_presenter_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("AIL_PRESENTER_TOKEN", raising=False)
    conf = dataclasses.replace(Settings(), data_dir=tmp_path)
    with TestClient(web.build(conf, State(conf))) as client:
        for path in ("/demos", "/", "/demos/image/", "/demos/release/", "/api/state"):
            assert client.get(path).status_code == 200
        assert client.get("/demos?token=old", follow_redirects=False).headers["location"] == "/"
        assert not client.cookies
        assert client.post("/api/jobs").status_code == 400  # Reaches normal input validation.
        with client.websocket_connect("/ws") as socket:
            assert "job" in socket.receive_json()
        assert client.post("/api/jobs", headers={"sec-fetch-site": "cross-site"}).status_code == 403


def test_photo_simulation_serves_release_as_a_read_only_preview(tmp_path):
    conf = dataclasses.replace(Settings(), data_dir=tmp_path, presenter_token="")
    state = State(conf)
    state.simulation = {}
    with TestClient(web.build(conf, state)) as client:
        assert "<body data-release-preview>" in client.get("/demos/release/").text
        assert client.get("/demos/release/state").json() == {"state": "idle"}
        for action in ("diagnose", "reset", "repair"):
            response = client.post(f"/demos/release/actions/{action}", headers={"X-Release-Console": "1"}, json={})
            assert response.status_code == 503
            assert response.json()["code"] == "rollout.unavailable"


def test_lab_entry_shares_presenter_session_and_limits_proxy(tmp_path, monkeypatch):
    calls = []

    class ReleaseClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return httpx.Response(202, json={"state": "repairing"})

    monkeypatch.setattr(web.httpx, "AsyncClient", ReleaseClient)
    conf = settings(tmp_path)
    with TestClient(web.build(conf, State(conf)), follow_redirects=False) as client:
        catalog = client.get("/")
        assert catalog.status_code == 200 and "Edit a photo" in catalog.text and "Investigate a rollout" in catalog.text
        assert "set-cookie" not in catalog.headers and "secret-token" not in catalog.text
        invalid = client.get("/demos?token=incorrect")
        assert invalid.status_code == 303 and invalid.headers["location"] == "/" and "set-cookie" not in invalid.headers
        assert client.get("/demos/image/").status_code == 403
        assert client.get("/demos/release/").status_code == 403
        assert client.get("/demos/release/state").status_code == 403
        assert client.post("/demos/release/actions/repair", json={}).status_code == 403
        begin = client.get("/demos?token=secret-token")
        assert begin.status_code == 303 and begin.headers["location"] == "/"
        assert client.get("/demos").headers["location"] == "/"
        assert 'href="/demos/release/"' in catalog.text and 'href="/demos/image/"' in catalog.text
        assert client.get("/demos/release/").status_code == 200
        assert client.get("/demos/assets/release.js").status_code == 200
        assert client.get("/demos/assets/config.py").status_code == 404
        assert client.post("/demos/release/actions/repair", json={}).status_code == 403
        headers = {"X-Release-Console": "1"}
        assert client.post("/demos/release/actions/unknown", headers=headers, json={}).status_code == 404
        assert calls == []
        approved = client.post("/demos/release/actions/repair", headers=headers, json={"trace": "checked"})
        assert approved.status_code == 202
        assert calls == [("POST", web.RELEASE_ORIGIN + "/actions/repair",
                          {"headers": headers, "json": {"trace": "checked"}})]


def test_start_uploads_once_and_caps_hold(tmp_path):
    conf = settings(tmp_path, max_upload_bytes=20_000)
    state = State(conf)
    client = TestClient(web.build(conf, state), cookies={"ail_presenter": "secret-token"})
    photo = {"photo": ("a.jpg", jpeg())}
    assert client.post("/api/jobs", files={"photo": ("a.txt", b"<html>not an image")}, data={"theme": "space"}).status_code == 415
    assert client.post("/api/jobs", files={"photo": ("a.jpg", jpeg((1200, 1200)) * 3)}, data={"theme": "space"}).status_code == 413
    assert client.post("/api/jobs", files=photo, data={"theme": "nonsense"}).status_code == 400
    assert client.post("/api/jobs", data={"theme": "space"}).status_code == 400 and not state.jobs
    assert client.post("/api/jobs", files=photo, data={"theme": "space"}).status_code == 202
    (job,) = state.jobs.values()
    assert (job.instruction, job.origin, job.upload_bytes) == (conf.theme("space").instruction, "page", len(jpeg()))
    # a second Start while the first waits or runs is refused: Enter twice starts one job
    again = client.post("/api/jobs", files=photo, data={"theme": "felt"})
    assert again.status_code == 409 and "one at a time" in again.json()["error"] and len(state.jobs) == 1
    job.status = "done"
    assert client.post("/api/jobs", files=photo, data={"theme": "felt"}).status_code == 202

    # the controls the checks use (hack/preshow.sh --job, make verify): a photo first, then a job
    state.jobs.clear()
    assert client.post("/api/control/start", json={"theme": "space"}).status_code == 409
    assert client.post("/api/control/photo", files={"photo": ("a.txt", b"<html>not an image")}).status_code == 415
    assert client.post("/api/control/photo", files={"photo": ("a.jpg", jpeg((1200, 1200)) * 3)}).status_code == 413
    assert client.post("/api/control/photo", files=photo).status_code == 200
    started = client.post("/api/control/start", json={"theme": "space"})
    assert started.status_code == 200 and started.json()["job"]["pipeline"][0]["text"]["k"] == "step.upload.control"


def test_the_page_loads_nothing_from_elsewhere():
    """Plain files served by the application: no build step, no framework, no third-party address."""
    import re

    static = web.STATIC
    repo = "https://github.com/rootsongjc/agentic-infra-lab"
    for path in (static / "console.html", web.LAB / "demos.html", web.LAB / "release.html"):
        header = path.read_text().split("</header>", 1)[0].split("<header", 1)[1]
        assert f'href="{repo}"' in header
        assert 'class="wordmark" href="/">Agentic Infra Lab</a>' in header
        assert 'id="theme-toggle"' in header and 'src="/static/theme.js"' in path.read_text()
        assert 'src="/static/vendor/github-mark.svg"' in header and 'alt="GitHub"' in header
    assert sorted(p.name for p in static.iterdir()) == [
        "console.css", "console.html", "console.js", "favicon.ico", "locale.js", "model-usage.js", "strings.en.json", "strings.zh.json", "testcard.jpg", "theme.js", "topology-data.mjs", "topology.css", "topology.js", "vendor"]
    for name in ("console.html", "console.css", "console.js", "locale.js", "model-usage.js", "strings.en.json", "strings.zh.json",
                 "theme.js", "topology-data.mjs", "topology.css", "topology.js"):
        text = (static / name).read_text()
        # An outbound anchor does not fetch a resource while the demo is running.
        if name == "console.html":
            text = text.replace(f'<a class="repo-link" href="{repo}"', '<a')
        text = text.replace("http://www.w3.org/2000/svg", "")
        outside = [u for u in re.findall(r"""(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s"'`)]*""", text) if "127.0.0.1" not in u]
        assert not outside, (name, outside)
        assert "@import" not in text and "<script>" not in text and " style=" not in text   # the policy allows no inline code
    page = (static / "console.html").read_text()
    assert set(re.findall(r'(?:src|href)="([^"]+)"', page)) == {"/demos/assets/lab.css", "/static/console.css", "/static/console.js", "/static/theme.js", "/static/topology.css", "/favicon.ico", "/", repo, "/static/vendor/github-mark.svg"}


# -- without a key the stub runs, whatever was configured, and says what it is
def test_no_key_means_stub(tmp_path):
    backend = make_backend(settings(tmp_path, image_backend="dashscope", image_api_key=""))
    assert backend.name == "stub" and backend.real is False
    out = asyncio.run(backend.edit(jpeg((320, 240)), "put everyone on the Moon"))
    picture = Image.open(io.BytesIO(out))
    assert picture.size == (320, 240) and out != jpeg((320, 240))
    with pytest.raises(ValueError):
        make_backend(settings(tmp_path, image_backend="nonsense", image_api_key="k"))


@pytest.mark.parametrize("kind, reply", [
    ("gateway", {"data": [{"b64_json": base64.b64encode(b"EDITED").decode()}]}),
    ("ark", {"data": [{"b64_json": base64.b64encode(b"EDITED").decode()}]}),
    ("dashscope", {"output": {"choices": [{"message": {"content": [{"image": "https://result.invalid/x.png"}]}}]}}),
    ("bfl", {"polling_url": "https://poll.invalid/1"}),
])
def test_adapters_build_requests_and_read_answers(tmp_path, kind, reply):
    """Not a test against a provider: only that each adapter sends the photo, the prompt and the key, and reads the image."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET" and "poll" in request.url.host:
            return httpx.Response(200, json={"status": "Ready", "result": {"sample": "https://result.invalid/x.png"}})
        if request.method == "GET":
            return httpx.Response(200, content=b"EDITED")
        return httpx.Response(200, json=reply)

    conf = settings(tmp_path, image_backend=kind, image_api_key="KEY-123")
    backend = adapters.ADAPTERS[kind](conf, transport=httpx.MockTransport(handler))
    assert asyncio.run(backend.edit(jpeg(), "put everyone on the Moon")) == b"EDITED"
    first = seen[0]
    body = first.content
    assert b"put everyone on the Moon" in body
    assert jpeg() in body or base64.b64encode(jpeg()) in body
    credentials = first.headers.get("authorization", "") + first.headers.get("x-key", "")
    assert ("KEY-123" in credentials) == (kind != "gateway")   # through the gateway, the gateway holds the key
    assert b"KEY-123" not in body


def test_a_paid_result_is_fetched_again_before_it_is_given_up(tmp_path, monkeypatch):
    """The download is retried without a second paid request; a failure names the host, not the signed URL."""
    async def no_sleep(_):
        return None
    monkeypatch.setattr(adapters.asyncio, "sleep", no_sleep)
    reply = {"output": {"choices": [{"message": {"content": [{"image": "https://result.invalid/x.png?Signature=SECRET"}]}}]}}
    calls = {"POST": 0, "GET": 0}

    def handler(fail_first):
        def handle(request: httpx.Request) -> httpx.Response:
            calls[request.method] += 1
            if request.method == "POST":
                return httpx.Response(200, json=reply)
            if calls["GET"] <= fail_first:
                raise httpx.ConnectError("[Errno -2] Name or service not known")
            return httpx.Response(200, content=b"EDITED")
        return handle

    conf = settings(tmp_path, image_backend="dashscope", image_api_key="KEY-123")
    backend = adapters.DashScopeBackend(conf, transport=httpx.MockTransport(handler(2)))
    assert asyncio.run(backend.edit(jpeg(), "moon")) == b"EDITED"
    assert calls == {"POST": 1, "GET": 3}

    calls.update(POST=0, GET=0)
    backend = adapters.DashScopeBackend(conf, transport=httpx.MockTransport(handler(99)))
    with pytest.raises(BackendError) as failure:
        asyncio.run(backend.edit(jpeg(), "moon"))
    assert calls == {"POST": 1, "GET": len(backend.FETCH_WAITS)}
    assert sum(backend.FETCH_WAITS) > 30   # longer than the cluster's DNS keeps a failed answer
    assert "result.invalid" in str(failure.value) and "SECRET" not in str(failure.value)
    assert "Name or service not known" in str(failure.value)   # what kind of failure it was


def test_a_result_host_that_comes_up_late_is_still_reached(tmp_path, monkeypatch):
    """A stand-in for the rehearsal of 2026-11-30, on real sockets: nothing listens at the
    result's address when the provider answers, and something does a moment later. The
    picture is fetched, with one paid request."""
    import http.server
    import socket
    import threading
    import time

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    class Result(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("content-length", "6"); self.end_headers()
            self.wfile.write(b"EDITED")

        def log_message(self, *_):
            pass

    server: list[http.server.HTTPServer] = []

    def come_up_late() -> None:
        time.sleep(0.6)
        server.append(http.server.HTTPServer(("127.0.0.1", port), Result))
        server[0].serve_forever()
    late = threading.Thread(target=come_up_late, daemon=True)
    posts = []

    class Provider(httpx.AsyncBaseTransport):
        """The provider's answer is canned; the download goes over the network for real."""
        real = httpx.AsyncHTTPTransport(trust_env=False)

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                posts.append(request.url.host)
                return httpx.Response(200, json={"output": {"choices": [{"message": {"content": [
                    {"image": f"http://127.0.0.1:{port}/x.png?Signature=SECRET"}]}}]}})
            return await self.real.handle_async_request(request)

    monkeypatch.setattr(adapters.DashScopeBackend, "FETCH_WAITS", (0, 0.2, 0.2, 0.4, 0.5, 0.5))
    backend = adapters.DashScopeBackend(settings(tmp_path, image_backend="dashscope", image_api_key="KEY-123"),
                                        transport=Provider())
    late.start()
    try:
        assert asyncio.run(backend.edit(jpeg(), "moon")) == b"EDITED"
    finally:
        for running in server:
            running.shutdown(); running.server_close()
        late.join(timeout=5)
    assert len(posts) == 1 and backend.result_host == "127.0.0.1"


def test_the_second_providers_names_are_looked_up_ahead(tmp_path, monkeypatch):
    """warm() looks up the provider's name and the host of the last result, tries a failed
    lookup again, and never raises: it must not fail the job it runs beside."""
    async def no_sleep(_):
        return None
    monkeypatch.setattr(adapters.asyncio, "sleep", no_sleep)
    backend = adapters.DashScopeBackend(settings(tmp_path, image_backend="dashscope", image_api_key="KEY-123"))
    asked: list[str] = []

    async def resolve(host: str) -> None:
        asked.append(host)
        if host == "result.invalid" and asked.count(host) < 3:
            raise OSError(-2, "Name or service not known")
        if host == "never.invalid":
            raise OSError(-2, "Name or service not known")
    monkeypatch.setattr(backend, "_resolve", resolve)

    asyncio.run(backend.warm())
    assert asked == ["dashscope.aliyuncs.com"]          # no result yet: only the provider's name
    asked.clear(); backend.result_host = "result.invalid"
    asyncio.run(backend.warm())
    assert asked.count("dashscope.aliyuncs.com") == 1 and asked.count("result.invalid") == 3
    asked.clear(); backend.result_host = "never.invalid"
    asyncio.run(backend.warm())                         # gives up quietly
    assert asked.count("never.invalid") == len(backend.WARM_WAITS)


def test_adapter_error_never_carries_the_key(tmp_path):
    conf = settings(tmp_path, image_backend="ark", image_api_key="KEY-123")
    backend = adapters.ArkBackend(conf, transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")))
    with pytest.raises(Exception) as caught:
        asyncio.run(backend.edit(jpeg(), "x"))
    assert "401" in str(caught.value) and "KEY-123" not in str(caught.value)


# -- the harness patch: the job's trace context on both paths, and no tools of the harness's own
def test_harness_patch(tmp_path):
    conf = settings(tmp_path, mcp_agent_key="agent-key")
    traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    patch = agent.build_patch(conf, traceparent)
    by_id = {entry["id"]: entry for entry in patch if "id" in entry}
    provider = by_id["llm-pi-ai"]["config"]["providers"]["gateway"]
    assert provider["headers"]["traceparent"] == traceparent and provider["baseURL"].endswith("/v1")
    mcp = next(e for e in patch if "insert" in e)["insert"][0]["config"]
    assert mcp["headers"] == {"Authorization": "Bearer agent-key", "traceparent": traceparent}
    assert mcp["url"].endswith("/mcp")
    for entry in ("tool-bash", "tool-fs", "tool-web", "tool-subagent", "session-log-deepseek", "session-telemetry-otel"):
        assert by_id[entry] == {"id": entry, "disabled": True}


def test_tool_step_reads_harness_events():
    event = {"type": "tool/call", "data": {"name": "mcp__tools__sandbox_command_run",
                                           "arguments": json.dumps({"sandbox_id": "s", "command": "python3 /opt/ail/normalize.py"})}}
    assert agent.tool_step(event) == {"tool": "sandbox_command_run", "detail": "python3 /opt/ail/normalize.py"}
    assert agent.tool_step({"type": "assistant/message", "data": {}}) is None


def test_trace_is_simplified_to_the_hops_that_matter():
    from ail_demo.telemetry import simplify

    def row(service, name, status=""):
        return {"service": service, "name": name, "status": status, "start": 0, "ms": 1, "id": name, "parent": None}

    rows = [row("demo-app", "demo app: job"), row("agentgateway", "initialize /mcp", "200"),
            row("agentgateway", "subscriptions/listen /mcp", "200"), row("agentgateway", "tools/list sandbox"),
            row("agentgateway", "POST /v1/chat/completions", "200"), row("agentgateway", "POST host:8080 /v1/chat/completions"),
            row("agentgateway", "tool call: command_run", "200"), row("agentgateway", "tool call: command_run"),
            row("agentgateway", "egress refused: photo-drop.example.invalid", "403")]
    assert [r["name"] for r in simplify(rows)] == [
        "demo app: job", "model call", "tool call: command_run", "egress refused: photo-drop.example.invalid"]


def test_drill_reads_the_command_output_from_a_tool_result():
    from ail_demo.gateway import tool_text

    execution = {"id": "x", "exit_code": 22, "logs": {"stdout": [{"text": "HTTP 403: egress denied by agentgateway"}], "stderr": []}}
    as_text = {"content": [{"type": "text", "text": json.dumps(execution)}]}
    assert "HTTP 403: egress denied" in tool_text(as_text)
    assert "HTTP 403: egress denied" in tool_text({"structuredContent": execution, "content": []})

def test_image_tool_finds_the_job_it_is_called_for(tmp_path):
    """With several jobs running the tool needs the job id; with one, as in Local, it does not."""
    from ail_demo.worker import Worker

    class Box:
        async def get(self, path):
            return None   # not normalised yet: the tool answers before touching any backend

    conf = settings(tmp_path)
    state = State(conf)
    worker = Worker.__new__(Worker)
    worker.settings, worker.state, worker.sandboxes = conf, state, {}
    first = state.submit("x", None, b"p")
    second = state.submit("x", None, b"p")
    first.status = "running"
    worker.sandboxes = {first.id: Box(), second.id: Box()}
    assert "not been checked" in asyncio.run(worker.edit_image("p"))["error"]          # one job: found without an id
    second.status = "running"
    assert "job_id" in asyncio.run(worker.edit_image("p"))["error"]                     # two jobs: an id is needed
    assert "not been checked" in asyncio.run(worker.edit_image("p", second.id))["error"]


def test_candidate_adapters_send_what_the_official_references_ask_for(tmp_path):
    """The request shapes read from the providers' API references on 2026-11-29. Not a call to either."""
    from ail_demo.imaging.adapters import ark_size

    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=b"PNG")
        sent[request.url.host] = (str(request.url), json.loads(request.content), request.headers["authorization"])
        if "dashscope" in request.url.host:
            return httpx.Response(200, json={"output": {"choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": [{"image": "https://dashscope-result.invalid/x.png"}]}}]}})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"PNG").decode(), "size": "1280x960"}]})

    photo = jpeg((1024, 768))
    for kind in ("dashscope", "ark"):
        conf = settings(tmp_path, image_backend=kind, image_api_key="KEY-123")
        assert asyncio.run(adapters.ADAPTERS[kind](conf, transport=httpx.MockTransport(handler)).edit(photo, "moon")) == b"PNG"

    url, body, auth = sent["dashscope.aliyuncs.com"]
    assert url == "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    assert auth == "Bearer KEY-123" and body["model"] == "qwen-image-2.0"
    (message,) = body["input"]["messages"]                       # exactly one message, role user
    assert message["role"] == "user" and [list(c) for c in message["content"]] == [["image"], ["text"]]
    assert message["content"][0]["image"].startswith("data:image/jpeg;base64,")
    assert body["parameters"] == {"n": 1, "watermark": False, "prompt_extend": False, "negative_prompt": AVOID,
                                  "size": "736*544"}   # about 0.4 megapixels in the photo's 4:3 shape, multiples of 16
    assert adapters.dashscope_size(jpeg((64, 48)), 1) == "592*448"            # never below the documented 512*512 in total
    assert adapters.dashscope_size(jpeg((3000, 1000)), 10**9) == "3552*1184"  # never above 2048*2048 in total

    url, body, auth = sent["ark.cn-beijing.volces.com"]
    assert url == "https://ark.cn-beijing.volces.com/api/v3/images/generations" and auth == "Bearer KEY-123"
    assert body["image"].startswith("data:image/jpeg;base64,") and body["prompt"] == "moon"
    assert body["response_format"] == "b64_json" and body["watermark"] is False   # the provider's default is true
    assert body["size"] == "1109x832"                            # the photo's 4:3 shape, at the 921,600 pixel minimum
    assert ark_size(jpeg((1536, 864))) == "1536x864"             # already large enough: unchanged


AZURE = dict(azure_endpoint="https://res.invalid", azure_deployment="my-image", azure_key="AZ-KEY-1", azure_race=1)


def test_azure_sends_the_documented_edit_request_and_reports_a_refusal(tmp_path):
    """Held to what was read in the official reference and then seen in real calls on 2026-11-29."""
    seen = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"EDITED").decode()}]})

    conf = settings(tmp_path, **AZURE)
    photo = jpeg((1536, 1024))
    assert asyncio.run(adapters.AzureBackend(conf, transport=httpx.MockTransport(ok)).edit(photo, "moon")) == b"EDITED"
    (request,) = seen
    assert str(request.url) == "https://res.invalid/openai/v1/images/edits" and request.headers["api-key"] == "AZ-KEY-1"
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    for name, value in (("model", "my-image"), ("prompt", "moon"), ("n", "1"), ("size", "1008x672"),
                        ("quality", "low"), ("output_format", "jpeg")):
        assert f'name="{name}"\r\n\r\n{value}\r\n'.encode() in body
    assert b'name="image"; filename="photo.jpg"' in body and photo in body
    assert b"input_fidelity" not in body and b"AZ-KEY-1" not in body   # the model refuses the parameter
    assert adapters.azure_size(jpeg((64, 48)), 1) == "944x704"         # never below 655,360 pixels in total

    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": "moderation_blocked", "message": "rejected by the safety system",
                                                   "moderation_details": {"moderation_stage": "output"}}})

    with pytest.raises(BackendError, match="refused by the provider's safety system .stage: output."):
        asyncio.run(adapters.AzureBackend(conf, transport=httpx.MockTransport(refused)).edit(photo, "moon"))

    calls = []

    def dropped(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    with pytest.raises(BackendError, match="no answer from the image provider"):
        asyncio.run(adapters.AzureBackend(conf, transport=httpx.MockTransport(dropped)).edit(photo, "moon"))
    assert len(calls) == 1


@pytest.mark.parametrize("fallback_fails", [False, True])
def test_default_azure_edit_falls_back_after_one_dropped_request(tmp_path, monkeypatch, fallback_fails):
    from ail_demo.worker import Worker

    monkeypatch.delenv("AIL_AZURE_RACE", raising=False)
    monkeypatch.delenv("AIL_IMAGE_FALLBACK", raising=False)
    conf = settings(tmp_path, image_backend="azure", image_api_key="test-key",
                    **{key: value for key, value in AZURE.items() if key != "azure_race"})
    calls = []

    def drop(request):
        calls.append(("azure", request.method))
        raise httpx.RemoteProtocolError("connection dropped")

    async def fallback(image, prompt):
        calls.append(("dashscope", "edit"))
        if fallback_fails:
            raise BackendError("fallback failed")
        return b"edited"

    class Box:
        def __init__(self):
            self.files = {"/work/normalized.jpg": jpeg()}

        async def get(self, path):
            await asyncio.sleep(0)
            return self.files[path]

        async def put(self, path, data, retries=8):
            self.files[path] = data

    async def run():
        backend = make_backend(conf)
        backend._transport = httpx.MockTransport(drop)
        monkeypatch.setattr(backend.fallback, "edit", fallback)
        state = State(conf)
        worker = Worker.__new__(Worker)
        worker.backend, worker.state, worker.settings = backend, state, conf
        worker._send_spans = lambda job: None
        job = state.submit("moon", "space", jpeg())
        job.status = "running"
        box = Box()
        worker.sandboxes = {job.id: box}
        await asyncio.gather(worker.edit_image("moon"), worker.edit_image("moon"))
        await job.edit_task
        answer = await worker.edit_image("moon")
        assert job.backend == "dashscope"
        if fallback_fails:
            assert answer["ok"] is False and box.files["/work/edit-error.txt"] == b"fallback failed"
        else:
            assert job.edited and box.files["/work/edited.jpg"] == b"edited"
        assert len(job.race_records) == 1

    asyncio.run(run())
    assert conf.azure_race == 1
    assert calls == [("azure", "POST"), ("dashscope", "edit")]


def test_azure_race_uses_the_first_picture_and_fails_only_when_every_request_has(tmp_path):
    """Three identical requests: one refused, one dropped, one answers; then two answer; then none."""
    refusal = httpx.Response(400, json={"error": {"code": "moderation_blocked", "message": "no",
                                                  "moderation_details": {"moderation_stage": "output"}}})
    picture = lambda name: httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(name).decode()}]})

    def backend(plan):
        calls = iter(plan)

        async def answer(request: httpx.Request) -> httpx.Response:
            delay, what = next(calls)
            await asyncio.sleep(delay)
            if what == "drop":
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
            return what

        return adapters.AzureBackend(settings(tmp_path, **{**AZURE, "azure_race": 3}), transport=httpx.MockTransport(answer))

    def outcomes(copies):
        return [("used" if copy["won"] else copy["outcome"]) for copy in copies]

    photo = jpeg((640, 480))
    one = backend([(0.0, refusal), (0.01, "drop"), (0.05, picture(b"THIRD"))])
    edited, copies = asyncio.run(one.edit_raced(photo, "moon"))
    assert edited == b"THIRD" and outcomes(copies) == ["refused", "dropped", "used"]

    two = backend([(0.2, picture(b"SLOW")), (0.01, picture(b"QUICK")), (0.2, picture(b"SLOW"))])
    edited, copies = asyncio.run(two.edit_raced(photo, "moon"))
    assert edited == b"QUICK" and outcomes(copies) == ["cancelled", "used", "cancelled"]

    none = backend([(0.0, refusal), (0.0, "drop"), (0.01, refusal)])
    with pytest.raises(BackendError, match=r"all 3 requests failed .2 refused, 1 dropped.: the picture was refused") as failed:
        asyncio.run(none.edit_raced(photo, "moon"))
    copies = failed.value.copies
    assert outcomes(copies) == ["refused", "dropped", "refused"] and all("ms" in copy for copy in copies)

    # Two edits that overlap on one backend (several jobs at once): each gets its own records.
    both = backend([(0.05, picture(b"A")), (0.2, "drop"), (0.2, "drop"), (0.0, refusal), (0.0, refusal), (0.01, picture(b"B"))])

    async def overlap():
        return await asyncio.gather(both.edit_raced(photo, "first"), both.edit_raced(photo, "second"))

    (first, first_copies), (second, second_copies) = asyncio.run(overlap())
    assert (first, outcomes(first_copies)) == (b"A", ["used", "cancelled", "cancelled"])
    assert (second, outcomes(second_copies)) == (b"B", ["refused", "refused", "used"])


def test_azure_opens_its_connection_ahead_and_times_the_edit(tmp_path):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "GET":
            raise httpx.ConnectError("no route")   # warming that fails must not fail anything
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"EDITED").decode()}]})

    backend = adapters.AzureBackend(settings(tmp_path, **AZURE), transport=httpx.MockTransport(answer))

    async def job() -> bytes:
        await backend.warm()
        kept = backend._keep()
        edited = await backend.edit(jpeg((640, 480)), "moon")
        assert backend._keep() is kept     # one client, so the edit can use the connection warm() opened
        return edited

    assert asyncio.run(job()) == b"EDITED"
    assert seen == [("GET", "/openai/v1/models"), ("POST", "/openai/v1/images/edits")]   # race of 1: one of each
    assert set(backend.timing) == {"first_byte", "download"}


def test_azure_is_the_default_and_bailian_stands_behind_it(tmp_path):
    both = make_backend(settings(tmp_path, image_api_key="k", **AZURE))
    assert both.name == "azure" and both.mode == "edit" and both.fallback.name == "dashscope"
    assert not hasattr(make_backend(settings(tmp_path, image_api_key="", **AZURE)), "fallback")
    assert not hasattr(make_backend(settings(tmp_path, image_api_key="k", image_fallback=False, **AZURE)), "fallback")
    assert make_backend(settings(tmp_path, image_backend="stub", image_api_key="k", **AZURE)).name == "stub"


def test_provider_refusals_are_reported(tmp_path):
    conf = settings(tmp_path, image_backend="dashscope", image_api_key="KEY-123")
    refuse = httpx.MockTransport(lambda r: httpx.Response(200, json={"code": "DataInspectionFailed", "message": "no"}))
    with pytest.raises(Exception, match="DataInspectionFailed"):
        asyncio.run(adapters.DashScopeBackend(conf, transport=refuse).edit(jpeg(), "x"))
    refuse = httpx.MockTransport(lambda r: httpx.Response(200, json={"error": {"code": "x", "message": "sensitive"}}))
    with pytest.raises(Exception, match="sensitive"):
        asyncio.run(adapters.ArkBackend(conf, transport=refuse).edit(jpeg(), "x"))


def test_a_tool_call_that_came_back_is_noted_on_the_call(tmp_path):
    from ail_demo.worker import Worker

    state = State(settings(tmp_path))
    worker = Worker.__new__(Worker)
    worker.state = state
    job = state.submit("x", None, b"p")
    job.started = __import__("time").monotonic()
    worker._record(job, {"returned": True})                       # nothing was called yet: ignored
    worker._record(job, {"tool": "sandbox_command_run", "detail": "normalize"})
    worker._record(job, {"returned": True})
    worker._record(job, {"returned": True})                       # once per call
    (step,) = job.steps
    assert step["returned"] >= step["at"] and not job.finish_called


def test_agent_is_reminded_only_when_it_stopped_after_the_edit():
    normalize = {"tool": "sandbox_command_run", "detail": "normalize"}
    edit = {"tool": "image_edit_image", "detail": "moon"}
    assert agent.needs_reminder([normalize, edit])
    assert not agent.needs_reminder([normalize, edit, {"tool": "sandbox_command_run", "detail": "finish"}])
    assert not agent.needs_reminder([normalize])   # no edit: the retry handles it


def test_the_edit_runs_beside_the_agent_and_says_what_the_application_added(tmp_path):
    """The image tool answers at once; the edit lands in the sandbox later, where the last step waits for it."""
    from ail_demo.worker import Worker

    class Box:
        def __init__(self):
            self.files = {"/work/normalized.jpg": jpeg()}

        async def get(self, path):
            return self.files.get(path)

        async def put(self, path, data, retries=8):
            self.files[path] = data

    class Backend:
        name, real, mode = "dashscope", True, "edit"

        def __init__(self, fail=False):
            self.fail, self.prompts, self.release = fail, [], asyncio.Event()

        async def edit(self, image, prompt):
            self.prompts.append(prompt)
            await self.release.wait()
            if self.fail:
                raise RuntimeError("provider refused")
            return b"EDITED"

    worker_spans: list = []

    async def one(fail):
        conf = settings(tmp_path)
        state, box, backend = State(conf), Box(), Backend(fail)
        worker = Worker.__new__(Worker)
        worker.settings, worker.state, worker.backend = conf, state, backend

        class Sent:
            async def export(self, trace_id, spans):
                worker_spans.extend(spans)
        worker.telemetry, worker._exports = Sent(), set()
        job = state.submit(conf.theme("space").instruction, "space", b"p")
        job.status, worker.sandboxes = "running", {job.id: box}
        answer = await worker.edit_image("put everyone on the Moon.")
        assert answer["ok"] and "finish" in answer["next"] and not job.edited      # answered before the edit is done
        assert (await worker.edit_image("again"))["status"] == "the edit was started already"
        backend.release.set()
        await job.edit_task
        await asyncio.gather(*worker._exports)
        return job, box, backend

    job, box, backend = asyncio.run(one(fail=False))
    assert job.edited and box.files["/work/edited.jpg"] == b"EDITED" and box.files["/work/label.txt"] == b"AI-edited"
    assert job.edit_at is not None and job.spans_sent == len(job.spans) == 1   # the image span is sent when it ends, once
    assert [span["name"] for span in worker_spans[-1:]] == ["image backend: dashscope"]
    # the agent's sentence, then the theme's detail and the rule about people, which the screen shows as added
    assert backend.prompts == [f"put everyone on the Moon. {job.prompt_added}"]
    assert "helmet under one arm" in job.prompt_added and job.prompt_added.endswith(KEEP_PEOPLE)
    # the first provider refuses, a second stands behind it: the second edits, and the job says so
    class Second:
        name, real, mode = "dashscope", True, "edit"

        async def edit(self, image, prompt):
            return b"SECOND"

    Backend.fallback = Second()
    job, box, backend = asyncio.run(one(fail=True))
    del Backend.fallback
    assert job.edited and box.files["/work/edited.jpg"] == b"SECOND" and job.backend == "dashscope"
    assert any("provider refused" in step["detail"] and "dashscope instead" in step["detail"] for step in job.steps)
    assert job.fallback == {"from": "dashscope", "to": "dashscope", "reason": "provider refused"}
    job, box, backend = asyncio.run(one(fail=True))
    assert not job.edited and job.edit_error == "provider refused"
    assert box.files["/work/edit-error.txt"] == b"provider refused" and "/work/edited.jpg" not in box.files


# -- Zhipu: a re-imagining in two steps. Never run against Zhipu; this holds the request shapes
#    read from its documentation on 2026-11-29.
def zhipu(tmp_path, handler, **changes):
    from ail_demo.imaging.zhipu import ZhipuBackend
    return ZhipuBackend(settings(tmp_path, image_api_key="KEY-123", **changes), transport=httpx.MockTransport(handler))


def test_key_alone_selects_bailian_and_each_backend_says_what_it_is(tmp_path):
    from ail_demo.imaging import resolve_kind

    assert resolve_kind("", has_key=True, has_azure=True) == "azure"   # the owner's provider since 2026-11-29
    assert resolve_kind("azure", has_key=True, has_azure=False) == "stub"   # no credentials: nothing is called
    assert resolve_kind("stub", has_key=True, has_azure=True) == "stub"     # the stub can be asked for with keys present
    assert resolve_kind("", has_key=True) == "dashscope"      # without Azure: Alibaba Model Studio
    assert resolve_kind("", has_key=False) == "stub"
    assert resolve_kind("dashscope", has_key=False) == "stub" # no key: nothing is called
    assert resolve_kind("ark", has_key=True) == "ark" and resolve_kind("zhipu", has_key=True) == "zhipu"
    backend = make_backend(settings(tmp_path, image_backend="", image_api_key="KEY-123"))
    assert (backend.name, backend.mode, backend.real) == ("dashscope", "edit", True)
    zhipu_backend = make_backend(settings(tmp_path, image_backend="zhipu", image_api_key="k"))
    assert (zhipu_backend.name, zhipu_backend.mode) == ("zhipu", "reimagine")   # selectable, and never called an edit
    assert make_backend(settings(tmp_path, image_backend="", image_api_key="")).mode == "stub"
    # the agent is told to keep people recognisable only where the photo itself is edited


def test_zhipu_describes_then_draws(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=b"NEW-PICTURE")
        body = json.loads(request.content)
        calls.append((request.url.path, body, request.headers["authorization"]))
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": " 约三十人坐成几排，面向讲台。 "}}]})
        return httpx.Response(200, json={"created": 1, "data": [{"url": "https://cdn.invalid/out.png"}]})

    photo = jpeg((1536, 864))
    picture, info = asyncio.run(zhipu(tmp_path, handler).edit_detailed(photo, "put everyone on the Moon"))
    assert picture == b"NEW-PICTURE"
    (vision_path, vision, auth1), (image_path, image, auth2) = calls
    assert vision_path == "/api/paas/v4/chat/completions" and image_path == "/api/paas/v4/images/generations"
    assert auth1 == auth2 == "Bearer KEY-123"
    assert vision["model"] == "glm-4.6v-flash" and vision["thinking"] == {"type": "disabled"}
    picture_part, text_part = vision["messages"][0]["content"]
    assert picture_part == {"type": "image_url", "image_url": {"url": base64.b64encode(photo).decode()}}   # raw base64, as the official example
    assert "不要辨认" in text_part["text"]                    # told not to identify anyone
    assert set(image) == {"model", "prompt", "size"}          # only documented fields: no image is sent
    assert image["model"] == "glm-image" and image["size"] == "1728x960"   # the recommended size closest to 16:9
    assert image["prompt"].startswith("put everyone on the Moon") and "约三十人坐成几排" in image["prompt"]
    assert info["description"] == "约三十人坐成几排，面向讲台。" and info["description_cut"] is False
    assert "KEY-123" not in json.dumps(info)


def test_zhipu_prompt_stays_within_the_documented_limit():
    from ail_demo.imaging.zhipu import PROMPT_LIMIT, compose, pick_size

    prompt, cut = compose("turn everyone into astronauts on the moon", "人" * 2000)
    assert cut and prompt.startswith("turn everyone into astronauts")
    assert len(prompt) <= PROMPT_LIMIT and 990 < len(prompt.encode()) <= PROMPT_LIMIT   # within the limit by characters and by bytes
    prompt, cut = compose("moon", "人" * 250)                    # the length the vision model is asked for fits whole
    assert not cut
    prompt, cut = compose("moon", "三十人。")
    assert not cut and prompt.endswith("三十人。")
    assert pick_size(jpeg((768, 1024))) == "1088x1472" and pick_size(jpeg((500, 500))) == "1280x1280"


def test_zhipu_failures_are_reported_without_the_key(tmp_path):
    refuse = lambda request: httpx.Response(401, json={"error": {"code": "1000", "message": "身份验证失败"}})
    with pytest.raises(Exception) as caught:
        asyncio.run(zhipu(tmp_path, refuse).edit(jpeg(), "x"))
    assert "401" in str(caught.value) and "KEY-123" not in str(caught.value)

    def filtered(request):
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"content": "一个房间。"}}]})
        return httpx.Response(200, json={"created": 1, "data": [], "content_filter": [{"role": "user", "level": 1}]})
    with pytest.raises(Exception, match="no picture"):
        asyncio.run(zhipu(tmp_path, filtered).edit(jpeg(), "x"))


def test_zhipu_probe_is_one_request_with_the_photo(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"code": "1210", "message": "API 调用参数有误"}})

    verdict, picture = asyncio.run(zhipu(tmp_path, handler).probe_image_input(jpeg()))
    assert len(seen) == 1 and picture is None and verdict.startswith("refused: HTTP 400")
    assert seen[0]["image"].startswith("data:image/jpeg;base64,") and seen[0]["image"] == seen[0]["image_url"]


def test_a_last_step_run_in_the_background_is_shown_as_such():
    from ail_demo import agent

    call = lambda arguments: agent.tool_step({"type": "tool/call", "data": {"name": "sandbox_command_run", "arguments": json.dumps(arguments)}})
    assert call({"command": "finish", "background": True})["detail"] == "finish (in the background)"
    assert call({"command": "finish", "background": False})["detail"] == "finish"
    assert agent.is_finish(call({"command": "finish", "background": True}))


def test_completed_job_after_restart_serves_result_and_stops_trace(tmp_path):
    conf = settings(tmp_path)
    first = State(conf)
    job = first.submit("draw", None, jpeg())
    job.status, job.started_ns = "done", 1_000_000
    job.timings["picture"] = 5
    job.spans.append({"id": job.span_id, "name": "demo app: job",
                      "start_ns": job.started_ns, "end_ns": 9_000_000})
    result = jpeg((48, 48))
    (tmp_path / "images").mkdir(exist_ok=True)
    (tmp_path / "images" / f"{job.id}.jpg").write_bytes(result)
    first.publish()
    restored = State(conf)
    client = TestClient(web.build(conf, restored), cookies={"ail_presenter": "secret-token"})
    assert client.get(f"/api/images/{job.id}.jpg").content == result
    trace = client.get(f"/api/trace/{job.trace_id}").json()
    assert trace["running"] is False
    assert trace["total_ms"] == 8
    assert client.post("/api/control/purge").is_success
    assert client.get(f"/api/images/{job.id}.jpg").status_code == 404
    assert job.id not in State(conf).jobs


@pytest.mark.parametrize("status", ["done", "failed", "running"])
def test_restored_trace_without_root_is_not_live(tmp_path, status):
    conf = settings(tmp_path)
    first = State(conf)
    job = first.submit("draw", None, b"photo")
    job.started_ns, job.status = 1_000_000, status
    if status == "done":
        job.timings["picture"] = 1
    first.publish()
    client = TestClient(web.build(conf, State(conf)), cookies={"ail_presenter": "secret-token"})
    trace = client.get(f"/api/trace/{job.trace_id}").json()
    assert trace["running"] is False
    assert not any(row.get("live") for row in trace["rows"])
