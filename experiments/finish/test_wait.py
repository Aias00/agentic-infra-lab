"""No cluster or model needed. Run with PYTHONPATH=apps/demo from the repository root."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from ail_demo import gateway
from ail_demo.config import Settings
from ail_demo.state import Job
from experiments.finish.client import WaitingPi, wait_for_tools
from experiments.finish.run import fixtures


class WaitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = Job("job", "edit", "space", b"", sandbox_id="box")
        self.pi = WaitingPi(Settings(harness="pi"), "pi", "trace", job=self.job,
                            model_proxy=SimpleNamespace(sessions={}))
        self.pi.job_id, self.pi.sandbox_id = self.job.id, self.job.sandbox_id
        self.pi._send = AsyncMock()
        self.steps = Mock()
        rpc = patch.object(gateway, "call_tool", new_callable=AsyncMock, return_value={"content": []})
        self.call = rpc.start()
        self.addCleanup(rpc.stop)

    def command(self, name="finish", sandbox="box"):
        return self.pi._call({"id": "1", "name": "sandbox_command_run",
                              "args": {"command": name, "sandbox_id": sandbox}}, self.steps)

    async def test_no_rpc_or_watcher_until_edited_file_is_ready(self):
        release = asyncio.Event()

        async def write():
            await release.wait()
            self.job.edited = True

        self.job.edit_task = asyncio.create_task(write())
        pending = asyncio.create_task(self.command())
        await asyncio.sleep(0)
        self.call.assert_not_called()
        self.steps.assert_not_called()
        release.set()
        await pending
        self.call.assert_awaited_once()
        self.assertEqual(self.call.await_args.args[3]["command"], "finish")
        self.pi._send.assert_awaited_once()

    async def test_failure_does_not_dispatch_finish(self):
        self.job.edit_task = asyncio.create_task(asyncio.sleep(0))
        with self.assertRaisesRegex(RuntimeError, "Image edit failed"):
            await self.command()
        self.call.assert_not_called()

    async def test_cancelling_the_wait_leaves_cleanup_to_the_worker(self):
        self.job.edit_task = asyncio.create_task(asyncio.Event().wait())
        waiting = asyncio.create_task(self.command())
        await asyncio.sleep(0)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        self.assertFalse(self.job.edit_task.done())
        self.call.assert_not_called()
        self.job.edit_task.cancel()
        await asyncio.gather(self.job.edit_task, return_exceptions=True)

    async def test_scope_checked_before_wait(self):
        self.job.edit_task = asyncio.create_task(asyncio.sleep(0))
        with self.assertRaisesRegex(RuntimeError, "outside the job scope"):
            await self.command(sandbox="other")
        self.pi.job_id = "other"
        with self.assertRaisesRegex(RuntimeError, "another job"):
            await self.command()
        self.call.assert_not_called()

    async def test_normalize_and_early_finish_keep_original_behavior(self):
        await self.command("normalize")
        await self.command()
        self.assertEqual(self.call.await_count, 2)
        self.assertNotIn("wait", self.job.timings)

    async def test_retry_discovery_without_submitting_a_job(self):
        tools = [{"name": "sandbox_command_run"}, {"name": "image_edit_image"}]
        with patch.object(gateway, "list_tools", side_effect=[RuntimeError("not ready"), tools]), \
                patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await wait_for_tools(self.pi.settings)
        sleep.assert_awaited_once()
        self.call.assert_not_called()

    async def test_discovery_rejects_extra_tools(self):
        with patch.object(gateway, "list_tools", return_value=[{"name": "repair"}]):
            with self.assertRaisesRegex(RuntimeError, "Unexpected MCP tools"):
                await wait_for_tools(self.pi.settings)


class FixtureTests(unittest.TestCase):
    def test_private_photo_only_fixture(self):
        resources = list(fixtures(2, 38000, {"containers": [{"image": "demo:pi"}], "volumes": []}))
        routes = [o for o in resources if o["kind"] == "HTTPRoute"]
        self.assertEqual(len(routes), 1)
        self.assertTrue(routes[0]["metadata"]["name"].endswith("-photo"))
        pod = next(o["spec"] for o in resources if o["kind"] == "Pod")
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertNotIn("nodeSelector", pod)
        c = pod["containers"][0]
        env = {v["name"]: v.get("value") for v in c["env"]}
        self.assertEqual((env["AIL_IMAGE_BACKEND"], env["AIL_HARNESS"]), ("stub", "pi"))
        self.assertEqual(env["AIL_SANDBOX_IMAGE"], c["image"])


class PollingControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_poll_control_bypasses_only_the_local_wait(self):
        from experiments.finish.client import PollingWorker, Worker

        job = Job("job", "edit", "space", b"", sandbox_id="box")
        job.edit_task = asyncio.create_task(asyncio.sleep(0))
        state = SimpleNamespace(jobs={job.id: job})
        baseline = PollingWorker(Settings(harness="pi"), state, None, None)
        candidate = Worker(baseline.settings, state, None, None)
        await baseline._wait_for_edit(job.id, job.sandbox_id)
        self.assertNotIn("wait", job.timings)
        with self.assertRaisesRegex(RuntimeError, "image step failed"):
            await candidate._wait_for_edit(job.id, job.sandbox_id)
