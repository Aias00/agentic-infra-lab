"""Offline collaboration, source binding, gateway and fixture checks."""
import asyncio
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from experiments.sre import coordinator, reader, render, web

ROOT = Path(__file__).parent
SAVED = json.loads((ROOT / 'records/zh-run.json').read_text())
ROLES = coordinator.ROLES


class CollaborationTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_roles_review_in_original_context(self):
        barrier = asyncio.Event()
        started = set()
        captured = []

        async def task(role, prompt, context=None):
            if prompt["phase"] == "inspect":
                self.assertIsNone(context)
                started.add(role)
                if len(started) == 3:
                    barrier.set()
                await asyncio.wait_for(barrier.wait(), 1)
                return next(a for a in SAVED["agents"] if a["role"] == role), role + "-session"
            captured.append((role, context, prompt))
            return SAVED["review"], context

        run = coordinator.Run("zh")
        with patch.object(coordinator, "invoke", task):
            await run.start()
        self.assertTrue(run.verified)
        self.assertEqual(run.phase, "done")
        self.assertEqual(len(captured), 1)
        role, ctx, prompt = captured[0]
        self.assertEqual((role, ctx), ("kubernetes", "kubernetes-session"))
        self.assertEqual([r["role"] for r in prompt["reports"]], list(ROLES))
        self.assertEqual(prompt["run_id"], run.run_id)

    async def test_failure_keeps_other_reports_and_skips_review(self):
        async def task(role, prompt):
            if role == "metrics":
                raise RuntimeError("sensitive error")
            return next(a for a in SAVED["agents"] if a["role"] == role), role

        run = coordinator.Run()
        with patch.object(coordinator, "invoke", task):
            await run.start()
        self.assertEqual(run.phase, "failed")
        self.assertEqual(run.review["state"], "idle")
        self.assertFalse(run.verified)
        self.assertEqual(run.agents["logs"]["state"], "done")
        self.assertNotIn("sensitive", json.dumps(run.snapshot()))

    def test_verification_uses_raw_sources(self):
        reports = {r["role"]: copy.deepcopy(r) for r in SAVED["agents"]}
        text = SAVED["review"]["summary"]
        self.assertTrue(coordinator.validate_evidence(reports, text))
        self.assertFalse(coordinator.validate_evidence(reports, "guess"))
        reports["kubernetes"]["evidence"]["inventory_service"]["ready_endpoints"] = 1
        self.assertFalse(coordinator.validate_evidence(reports, text))

    async def test_credentials_cannot_switch_sources(self):
        keys = {role: role * 12 for role in ROLES}
        transport = httpx.ASGITransport(app=reader.app_for(keys))
        payload = {"role": "logs", "run_id": "a" * 32}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            with patch.object(reader, "collect", AsyncMock(return_value={"source": "Loki"})) as collect:
                self.assertEqual((await c.post("/observe", json=payload)).status_code, 401)
                c.headers["Authorization"] = "Bearer " + keys["metrics"]
                self.assertEqual((await c.post("/observe", json=payload)).status_code, 403)
                c.headers["Authorization"] = "Bearer " + keys["logs"]
                self.assertEqual((await c.post("/observe", json={**payload, "query": "other"})).status_code, 403)
                collect.assert_not_called()
                self.assertEqual((await c.post("/observe", json=payload)).status_code, 200)
                collect.assert_awaited_once_with("logs")

    async def test_web_guard_and_fixed_assets(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://test") as c:
            self.assertEqual((await c.post("/demos/sre/diagnose", json={"language": "zh"})).status_code, 403)
            self.assertEqual((await c.post("/demos/sre/diagnose", headers={
                "X-SRE-Console": "1", "Origin": "http://other"}, json={"language": "en"})).status_code, 403)
            self.assertEqual((await c.get("/demos/sre/web.py")).status_code, 404)

    def test_rendered_agents(self):
        items = list(render.agents("sha256:" + "a" * 64))
        for kind in ("Agent", "AgentTemplate", "Harness", "EgressPolicy"):
            self.assertEqual([o["metadata"]["name"] for o in items if o["kind"] == kind],
                             ["sre-" + r for r in ROLES])
        for o in items:
            if o["kind"] == "Agent":
                self.assertEqual(o["spec"]["egressPolicyRefs"], [{"name": o["metadata"]["name"]}])
            if o["kind"] == "EgressPolicy":
                grant, = o["spec"]["destinations"]
                self.assertEqual(grant["authentication"]["secretKeyRef"]["name"], o["metadata"]["name"])
        self.assertEqual(json.loads((ROOT / "strings.zh.json").read_text()).keys(),
                         json.loads((ROOT / "strings.en.json").read_text()).keys())
