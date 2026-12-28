"""The Kubernetes adapter uses only owned Claims and sandboxd Pod addresses."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from ail_demo import k8s_sandbox as k8s

PHOTO = "ail-photo-" + "a" * 24
RELEASE = "ail-release-" + "b" * 24


def claim(name=PHOTO, *, owner="demo-app", ip="10.244.3.15", ready=True):
    return {"metadata": {"name": name, "uid": "claim-uid", "labels": {
        "ail.owner": owner, "app.kubernetes.io/managed-by": "ail-demo"}},
        "status": {"conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                   "sandbox": {"podIPs": [ip]}}}


def test_create_uses_limited_lifecycle_and_deletes_its_uid(monkeypatch):
    calls = []
    active = None

    async def api(method, path, body=None, **kwargs):
        nonlocal active
        calls.append((method, path, body))
        if method == "POST":
            active = claim(body["metadata"]["name"], owner=body["metadata"]["labels"]["ail.owner"])
            return active
        if method == "DELETE":
            assert body == {"preconditions": {"uid": "claim-uid"}}
            active = None
        return active

    monkeypatch.setattr(k8s, "_api", api)
    monkeypatch.setattr(k8s, "_client", AsyncMock)

    async def run():
        box = k8s.K8sSandbox(SimpleNamespace(agent_timeout_seconds=900))
        identifier = await box.create(owner="release-console")
        assert identifier.startswith("ail-release-")
        post = calls[0][2]
        assert post["spec"]["warmPoolRef"] == {"name": "ail"}
        assert post["spec"]["lifecycle"]["shutdownPolicy"] == "Delete"
        assert set(post["metadata"]["labels"]) == {"ail.owner", "app.kubernetes.io/managed-by"}
        with pytest.raises(RuntimeError, match="already"):
            await box.create()
        execute = AsyncMock(return_value=(0, "done"))
        monkeypatch.setattr(k8s, "_execute", execute)
        assert await box.run("normalize") == (0, "done")
        execute.assert_awaited_once_with("10.244.3.15", "normalize", 180)
        await box.destroy()
        await box.destroy()
        with pytest.raises(RuntimeError, match="not been created"):
            _ = box.id

    asyncio.run(run())
    assert [c[0] for c in calls].count("DELETE") == 1


def test_create_failure_cleans_known_claim(monkeypatch):
    calls = []

    async def api(method, path, body=None, **kwargs):
        calls.append((method, path, body))
        if method == "POST":
            raise httpx.ReadTimeout("request timed out after reaching server")
        if method == "GET":
            return claim(path.rsplit("/", 1)[-1])

    monkeypatch.setattr(k8s, "_api", api)
    monkeypatch.setattr(k8s, "_client", AsyncMock)

    async def run():
        box = k8s.K8sSandbox(None)
        with pytest.raises(httpx.ReadTimeout):
            await box.create()
        assert box._id is None

    asyncio.run(run())
    assert [c[0] for c in calls] == ["POST", "GET", "DELETE"]


def test_mcp_resolves_each_photo_call_and_rejects_foreign_claims(monkeypatch):
    api = AsyncMock(side_effect=[claim(ip="10.244.0.10"), claim(ip="10.244.0.11")])
    execute = AsyncMock(return_value=(17, "failed"))
    monkeypatch.setattr(k8s, "_api", api)
    monkeypatch.setattr(k8s, "_execute", execute)

    async def run():
        assert await k8s.run_mcp(PHOTO, "normalize") == (17, "failed")
        assert await k8s.run_mcp(PHOTO, "finish") == (17, "failed")
        assert [c.args[0] for c in execute.await_args_list] == ["10.244.0.10", "10.244.0.11"]
        for name in [RELEASE, "../../demo", "http://localhost", PHOTO + "/other"]:
            with pytest.raises(ValueError):
                await k8s.run_mcp(name, "true")
        assert api.await_count == 2
        api.side_effect = None
        api.return_value = claim(owner="other-app")
        with pytest.raises(RuntimeError, match="not owned"):
            await k8s.run_mcp(PHOTO, "true")
        api.return_value = claim(ready=False)
        with pytest.raises(RuntimeError, match="not ready"):
            await k8s.run_mcp(PHOTO, "true")

    asyncio.run(run())


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.1.2", "0.0.0.0", "8.8.8.8", "::1", "10.0.0.1:8080"])
def test_rejects_unsafe_pod_address(monkeypatch, ip):
    monkeypatch.setattr(k8s, "_api", AsyncMock(return_value=claim(ip=ip)))
    with pytest.raises(RuntimeError, match="address"):
        asyncio.run(k8s._resolve(PHOTO))


def test_sweep_only_removes_our_photo_claims(monkeypatch):
    items = [claim(), claim(RELEASE, owner="release-console"), claim("other"), claim(PHOTO, owner="foreign")]
    calls = []

    async def api(method, path, body=None, **kwargs):
        calls.append((method, path, body, kwargs))
        return {"items": items} if path == k8s.CLAIMS else claim()

    monkeypatch.setattr(k8s, "_api", api)
    assert asyncio.run(k8s.sweep(None)) == 1
    assert calls[0][3]["params"]["labelSelector"] == "ail.owner=demo-app,app.kubernetes.io/managed-by=ail-demo"
    assert [(c[0], c[1]) for c in calls[1:]] == [("GET", k8s.CLAIMS + "/" + PHOTO),
                                                              ("DELETE", k8s.CLAIMS + "/" + PHOTO)]


def test_file_access_is_confined_and_missing_file_returns_none(monkeypatch):
    requests = []
    data = b"file bytes"

    def upstream(request):
        requests.append(request)
        assert request.url.host == "10.244.3.15"
        if request.method == "PUT":
            assert request.content == data
            return httpx.Response(200)
        return httpx.Response(404 if request.url.path.endswith("missing") else 200, content=data)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(upstream)))
    monkeypatch.setattr(k8s, "_api", AsyncMock(return_value=claim()))

    async def run():
        box = k8s.K8sSandbox(None)
        box._id = PHOTO
        await box.put("/work/a file", data)
        assert await box.get("/work/a file") == data
        assert await box.get("/work/missing") is None
        for path in ["/etc/passwd", "/work/../token", "/work/", "/work/a//b", "/work/./token"]:
            with pytest.raises(ValueError):
                await box.get(path)
        assert len(requests) == 3

    asyncio.run(run())


def test_delete_keeps_identifier_when_api_fails(monkeypatch):
    async def api(method, *args, **kwargs):
        if method == "DELETE":
            raise RuntimeError("API unavailable")
        return claim()

    monkeypatch.setattr(k8s, "_api", api)

    async def run():
        box = k8s.K8sSandbox(None)
        box._id = PHOTO
        with pytest.raises(RuntimeError, match="unavailable"):
            await box.destroy()
        assert box.id == PHOTO

    asyncio.run(run())


def pending(version="10"):
    obj = claim(ready=False)
    obj["metadata"]["resourceVersion"] = version
    return obj


@pytest.fixture
def api_server(monkeypatch, tmp_path):
    """Exercise real HTTPX stream parsing against scripted Kubernetes responses."""
    calls, replies, clients = [], [], []
    token = tmp_path / "token"
    token.write_text("first")
    monkeypatch.setattr(k8s, "SERVICE_ACCOUNT", tmp_path)
    monkeypatch.setattr(k8s.secrets, "token_hex", lambda _: "a" * 24)

    def respond(request):
        calls.append(request)
        token.write_text("rotated")
        result = replies.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def new_client():
        client = httpx.AsyncClient(base_url="https://kubernetes.default.svc", transport=httpx.MockTransport(respond))
        clients.append(client)
        return client

    monkeypatch.setattr(k8s, "_client", new_client)
    return calls, replies, clients


def event(obj, kind="MODIFIED"):
    return httpx.Response(200, json={"type": kind, "object": obj})


def kueue_pod():
    return {"metadata": {"uid": "pod-uid", "labels": {"kueue.x-k8s.io/queue-name": "ail"}}}


def kueue_workload(*, admitted=False, pod_uid="pod-uid"):
    return {"metadata": {"ownerReferences": [{"kind": "Pod", "uid": pod_uid}]},
            "status": {"conditions": [{"type": "QuotaReserved", "status": "True"},
                                      {"type": "Admitted", "status": "True" if admitted else "False"}]}}


def resources(*items):
    return httpx.Response(200, json={"items": items})


def test_kueue_waits_for_its_pod_before_starting_ready_timeout(api_server, monkeypatch):
    monkeypatch.setattr(k8s.asyncio, "sleep", AsyncMock())
    calls, replies, _ = api_server
    replies.extend([httpx.Response(201, json=pending()),
                    httpx.Response(200, json=pending("11")), resources(),
                    httpx.Response(200, json=pending("12")), resources(kueue_pod()),
                    resources(kueue_workload(admitted=True, pod_uid="another-pod"), kueue_workload()),
                    httpx.Response(503), httpx.ConnectError("transient read failure"),
                    httpx.Response(200, json=pending("13")), resources(kueue_pod()),
                    resources(kueue_workload(admitted=True)), event(claim())])
    budgets, queue_updates = [], []
    timeout = asyncio.timeout

    def observe_timeout(seconds):
        budgets.append((seconds, len(calls)))
        return timeout(seconds)

    monkeypatch.setattr(k8s.asyncio, "timeout", observe_timeout)
    box = k8s.K8sSandbox(SimpleNamespace(kueue_queue="ail", kueue_wait_seconds=600))
    assert asyncio.run(box.create(on_queue=queue_updates.append)) == PHOTO
    assert json.loads(calls[0].content)["spec"]["warmPoolRef"] == {"name": "ail-kueue"}
    assert [request.method for request in calls].count("POST") == 1
    assert [request.method for request in calls].count("DELETE") == 0
    assert queue_updates == [True, False]
    assert budgets == [(600, 1), (k8s.READY_SECONDS, 11)]
    assert calls[5].url.params["labelSelector"] == "kueue.x-k8s.io/job-uid=pod-uid"
    assert calls[4].url.params["labelSelector"] == "agents.x-k8s.io/claim-uid=claim-uid"
    assert calls[-1].url.params["resourceVersion"] == "13"


def test_kueue_queue_expiry_cleans_only_the_existing_claim(api_server, monkeypatch):
    calls, replies, _ = api_server
    replies.extend([httpx.Response(201, json=pending()),
                    httpx.Response(200, json=pending()), resources(kueue_pod()),
                    resources(kueue_workload()), httpx.Response(200, json=pending()),
                    httpx.Response(200, json={})])
    monkeypatch.setattr(k8s.asyncio, "sleep", AsyncMock(side_effect=TimeoutError))
    box = k8s.K8sSandbox(SimpleNamespace(kueue_queue="ail", kueue_wait_seconds=600))
    with pytest.raises(TimeoutError, match="Kueue did not admit"):
        asyncio.run(box.create())
    assert [request.method for request in calls] == ["POST", "GET", "GET", "GET", "GET", "DELETE"]
    assert calls[-1].url.path == k8s.CLAIMS + "/" + PHOTO
    assert json.loads(calls[-1].content) == {"preconditions": {"uid": "claim-uid"}}


def test_watch_reuses_client_resumes_and_rotates_token(api_server, monkeypatch):
    monkeypatch.setattr(k8s.asyncio, "sleep", AsyncMock())
    calls, replies, clients = api_server
    replies.extend([httpx.Response(201, json=pending()), event(pending("11")),
                    httpx.ReadError("stream closed"), event(claim())])
    box = k8s.K8sSandbox(None)
    assert asyncio.run(box.create()) == PHOTO
    assert len(clients) == 1 and clients[0].is_closed
    assert [r.method for r in calls] == ["POST", "GET", "GET", "GET"]
    assert calls[0].headers["Authorization"] == "Bearer first"
    for req, rv in zip(calls[1:], ["10", "11", "11"]):
        assert req.headers["Authorization"] == "Bearer rotated"
        assert req.url.path == k8s.CLAIMS
        assert req.url.params["watch"] == "true"
        assert req.url.params["resourceVersion"] == rv
        assert req.url.params["fieldSelector"] == "metadata.name=" + PHOTO


@pytest.mark.parametrize("expired", [httpx.Response(410), event({"code": 410}, "ERROR")])
def test_expired_watch_refreshes_snapshot(api_server, expired):
    calls, replies, _ = api_server
    replies.extend([httpx.Response(201, json=pending()), expired,
                    httpx.Response(200, json=pending("20")), event(claim())])
    assert asyncio.run(k8s.K8sSandbox(None).create()) == PHOTO
    assert len(calls) == 4
    assert calls[2].url.path == k8s.CLAIMS + "/" + PHOTO
    assert calls[3].url.params["resourceVersion"] == "20"


def test_no_watch_permission_uses_bounded_backoff(api_server, monkeypatch):
    calls, replies, clients = api_server
    sleep = AsyncMock()
    monkeypatch.setattr(k8s.asyncio, "sleep", sleep)
    replies.extend([httpx.Response(201, json=pending()), httpx.Response(403)])
    replies.extend(httpx.Response(200, json=pending()) for _ in range(6))
    replies.append(httpx.Response(200, json=claim()))
    assert asyncio.run(k8s.K8sSandbox(None).create()) == PHOTO
    assert [c.args[0] for c in sleep.await_args_list] == [.2, .4, .8, 1.6, 2, 2]
    assert len(calls) == 9 and all(r.url.path.endswith(PHOTO) for r in calls[2:])
    assert len(clients) == 1 and clients[0].is_closed


def test_replaced_claim_is_never_used_or_deleted(api_server):
    calls, replies, _ = api_server
    other = claim()
    other["metadata"]["uid"] = "different"
    replies.extend([httpx.Response(201, json=pending()), event(other), httpx.Response(200, json=other)])
    with pytest.raises(RuntimeError, match="replaced"):
        asyncio.run(k8s.K8sSandbox(None).create())
    assert all(r.method != "DELETE" for r in calls)


def test_post_conflict_does_not_delete_existing_claim(api_server):
    calls, replies, _ = api_server
    replies.extend([httpx.Response(409), httpx.Response(200, json=claim())])
    with pytest.raises(RuntimeError, match="409"):
        asyncio.run(k8s.K8sSandbox(None).create())
    assert [r.method for r in calls] == ["POST"]


def test_watch_waits_for_ip_and_handles_multiple_events(api_server):
    calls, replies, clients = api_server
    no_ip = claim()
    no_ip["status"]["sandbox"]["podIPs"] = []
    no_ip["metadata"]["resourceVersion"] = "12"
    events = [{"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": "11"}}},
              {"type": "MODIFIED", "object": no_ip}, {"type": "MODIFIED", "object": claim()}]
    replies.extend([httpx.Response(201, json=pending()),
                    httpx.Response(200, text="\n".join(map(json.dumps, events)) + "\n")])
    assert asyncio.run(k8s.K8sSandbox(None).create()) == PHOTO
    assert len(calls) == 2 and clients[0].is_closed


def test_watch_timeout_closes_stream_and_cleans_only_original_uid(api_server, monkeypatch):
    calls, replies, clients = api_server
    monkeypatch.setattr(k8s, "READY_SECONDS", .05)
    replies.extend([httpx.Response(201, json=pending()), event(pending("11")),
                    httpx.Response(200, json=pending()), httpx.Response(200, json={})])
    box = k8s.K8sSandbox(None)
    with pytest.raises(TimeoutError):
        asyncio.run(box.create())
    assert box._id is None
    assert [r.method for r in calls] == ["POST", "GET", "GET", "DELETE"]
    assert json.loads(calls[-1].content) == {"preconditions": {"uid": "claim-uid"}}
    assert all(c.is_closed for c in clients)


def test_watch_delete_aborts_without_recreating(api_server):
    calls, replies, _ = api_server
    replies.extend([httpx.Response(201, json=pending()), event(claim(), "DELETED"), httpx.Response(404)])
    with pytest.raises(RuntimeError, match="deleted"):
        asyncio.run(k8s.K8sSandbox(None).create())
    assert [r.method for r in calls] == ["POST", "GET", "GET"]


def test_ready_claim_replaced_before_execution_is_rejected(api_server, monkeypatch):
    calls, replies, _ = api_server
    other = claim()
    other["metadata"]["uid"] = "replacement"
    replies.extend([httpx.Response(201, json=claim()), httpx.Response(200, json=other),
                    httpx.Response(200, json=other)])
    execute = AsyncMock()
    monkeypatch.setattr(k8s, "_execute", execute)

    async def run():
        box = k8s.K8sSandbox(None)
        await box.create()
        with pytest.raises(RuntimeError, match="replaced"):
            await box.run("normalize")
        await box.destroy()

    asyncio.run(run())
    execute.assert_not_awaited()
    assert [r.method for r in calls] == ["POST", "GET", "GET"]
