"""Offline tests for wait accounting and Watch recovery."""
import json
import time
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from experiments.agent_sandbox.claim_wait import observe, usable
from experiments.agent_sandbox.summarize_wait import summarize


def claim(rv, ready=False):
    return {"metadata": {"uid": "one", "name": "trial", "resourceVersion": rv},
            "status": {"conditions": [{"type": "Ready", "status": str(ready)}],
                       "sandbox": {"podIPs": ["example"] if ready else []}}}


def event(rv, ready):
    return httpx.Response(200, json={"type": "MODIFIED", "object": claim(rv, ready)})


class WaitTests(IsolatedAsyncioTestCase):
    async def run_observer(self, method, responses):
        seen = []
        def answer(req):
            seen.append(req.url.params)
            return next(responses)
        async with httpx.AsyncClient(base_url="https://stub", transport=httpx.MockTransport(answer)) as c:
            with patch("asyncio.sleep") as sleep:
                result = await observe(c, claim("1"), method, time.monotonic())
        return result, seen, [c.args[0] for c in sleep.await_args_list]

    def test_claim_identity_and_address(self):
        obj = claim("2", True)
        self.assertTrue(usable(obj, "one"))
        obj["status"]["sandbox"]["podIPs"] = []
        self.assertFalse(usable(obj, "one"))
        with self.assertRaises(RuntimeError):
            usable(obj, "other")

    async def test_watch_resumes_from_last_event(self):
        row, requests, _ = await self.run_observer("watch", iter([event("2", False), event("3", True)]))
        self.assertEqual([q["resourceVersion"] for q in requests], ["1", "2"])
        self.assertTrue(all(q["fieldSelector"] == "metadata.name=trial" for q in requests))
        self.assertEqual((row["gets"], row["watches"], row["events"]), (0, 2, 2))

    async def test_compaction_refreshes_from_get(self):
        for expired in (httpx.Response(410), httpx.Response(200, json={"type": "ERROR", "object": {"code": 410}})):
            responses = iter([expired, httpx.Response(200, json=claim("5")), event("6", True)])
            row, seen, _ = await self.run_observer("watch", responses)
            self.assertEqual((row["gets"], row["watches"]), (1, 2))
            self.assertEqual(seen[-1]["resourceVersion"], "5")

    async def test_deleted_is_not_ready(self):
        reply = httpx.Response(200, json={"type": "DELETED", "object": claim("3", True)})
        with self.assertRaisesRegex(RuntimeError, "deleted"):
            await self.run_observer("watch", iter([reply]))

    async def test_polling_schedules(self):
        for method, schedule in [("fixed", [0.2] * 6), ("backoff", [0.2, 0.4, 0.8, 1.6, 2, 2])]:
            replies = (httpx.Response(200, json=claim(str(i), i == 8)) for i in range(2, 9))
            row, _, delays = await self.run_observer(method, replies)
            self.assertEqual(delays, schedule)
            self.assertEqual(row["gets"], 7)

    def test_summary_rejects_unpaired_results(self):
        with self.assertRaises(ValueError):
            summarize([{"waits": [{"method": "watch"}]}])
