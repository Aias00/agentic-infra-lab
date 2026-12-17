"""Run these offline. The live SDK dependencies are optional for the lab suite."""
import asyncio
from importlib.util import find_spec
import unittest
from unittest.mock import AsyncMock, patch

from experiments.agent_sandbox.summarize_sdk import batches

SDK = find_spec("kubernetes_asyncio") and find_spec("k8s_agent_sandbox")


class SummaryTests(unittest.TestCase):
    def test_count_reconnects_and_initial_list_separately(self):
        row = {"mode": "normal", "n": 2, "paired_ms": [[3, 7], [6, 2]],
               "sdk": dict(peak=2, watches=3, cuts=1, lists=0, open_after_wait=0),
               "shared": dict(peak=1, watches=2, cuts=1, lists=1, open_after_wait=0)}
        summary = batches([row, row])
        self.assertEqual(summary["sdk"]["peak"], 2)
        self.assertEqual(summary["shared"]["watches"], 4)
        self.assertEqual(summary["shared"]["lists"], 2)
        self.assertEqual(summary["median_shared_minus_sdk_ms"], 0)

    def test_missing_waiter_is_not_a_success(self):
        with self.assertRaises(ValueError):
            batches([{"n": 2, "paired_ms": [[3, 4]]}])


@unittest.skipUnless(SDK, "requires the optional async Agent Sandbox SDK")
class DispatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from experiments.agent_sandbox import sdk_watch
        self.sdk = sdk_watch
        self.dest = {n: asyncio.get_running_loop().create_future() for n in ("a", "b")}
        self.ids = {"a": "a", "b": "b"}

    def obj(self, name, identity=None):
        return {"metadata": {"name": name, "uid": identity or name, "resourceVersion": "2"},
                "status": {"sandbox": {"name": name}, "conditions": [{"type": "Ready", "status": "True"}]}}

    async def dispatch(self, snapshots, streams):
        api = AsyncMock()
        api.list_namespaced_custom_object.side_effect = [
            {"metadata": {"resourceVersion": "1"}, "items": items} for items in snapshots]
        versions = []
        replies = iter(streams)

        async def stream(*args, **kwargs):
            versions.append(kwargs["resource_version"])
            for reply in next(replies):
                if isinstance(reply, Exception):
                    raise reply
                yield {"type": "MODIFIED", "object": reply}

        with patch.object(self.sdk.client, "CustomObjectsApi", return_value=api), \
                patch.object(self.sdk.watch.Watch, "stream", stream):
            await self.sdk.shared(None, "run=test", set(self.ids), self.ids, self.dest)
        return versions

    async def test_snapshot_and_watch_dispatch_only_expected_names(self):
        await self.dispatch([[self.obj("other"), self.obj("b")]], [[self.obj("a")]])
        self.assertEqual([f.result()[0] for f in self.dest.values()], ["a", "b"])

    async def test_stale_version_relists_without_resolving_twice(self):
        versions = await self.dispatch([[], [self.obj("a"), self.obj("b")]],
                                       [[self.obj("b"), self.sdk.client.ApiException(status=410)]])
        self.assertEqual(versions, ["1"])
        self.assertTrue(all(f.done() for f in self.dest.values()))

    async def test_end_of_stream_resumes_from_last_event(self):
        versions = await self.dispatch([[]], [[self.obj("b")], [self.obj("a")]])
        self.assertEqual(versions, ["1", "2"])

    async def test_replacement_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "replaced"):
            await self.dispatch([[self.obj("a", "other")]], [])
