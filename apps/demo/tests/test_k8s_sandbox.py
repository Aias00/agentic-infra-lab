"""The Kubernetes adapter uses only owned Claims and sandboxd Pod addresses."""
import asyncio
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
