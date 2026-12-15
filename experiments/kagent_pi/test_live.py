"""Local checks of the cross-cluster boundaries and the saved comparison."""
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from experiments.kagent_pi import relay, render, summary


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_relays_require_key_and_only_publish_their_own_routes(self):
        for role, route, other in (("tools", "/list", "/invoke"), ("invoke", "/invoke", "/call")):
            transport = httpx.ASGITransport(app=relay.create_app(role, "a" * 40))
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
                self.assertEqual((await c.post(route, json={})).status_code, 401)
                c.headers["Authorization"] = "Bearer " + "a" * 40
                self.assertEqual((await c.post(other, json={})).status_code, 404)
                self.assertEqual((await c.post(route, json={})).status_code, 400)
                self.assertEqual((await c.post(route, content=b"x" * 32769)).status_code, 413)

    async def test_read_only_scope(self):
        from ail_demo import gateway
        trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        body = {"traceparent": trace, "name": "pods", "arguments": {}}
        with patch.object(gateway, "call_tool", new_callable=AsyncMock) as call:
            call.return_value = {"content": []}
            for change in ({"name": "repair"}, {"name": "reset"}, {"arguments": {"namespace": "other"}}):
                with self.assertRaises(ValueError):
                    await relay.read("/call", {**body, **change})
            call.assert_not_called()
            await relay.read("/call", body)
            self.assertEqual(call.await_args.args[2:], ("pods", {}))
            self.assertEqual(call.await_args.kwargs["mcp_path"], "/release/mcp")

    def test_egress_is_bound_to_the_tool_origin(self):
        policy, harness, template, agent = render.managed("sha256:" + "f" * 64)
        self.assertEqual(agent["spec"]["harnessRef"]["name"], harness["metadata"]["name"])
        self.assertEqual(template["metadata"]["name"], agent["spec"]["template"]["ref"]["name"])
        self.assertEqual(agent["spec"]["egressPolicyRefs"], [{"name": policy["metadata"]["name"]}])
        grant, = policy["spec"]["destinations"]
        self.assertEqual(grant["origin"], render.TOOLS_ORIGIN)
        self.assertEqual(grant["authentication"]["secretKeyRef"]["name"], "pi-tools")
        with self.assertRaises(ValueError):
            list(render.managed("latest"))

    def test_evidence(self):
        rows = [json.loads(s) for s in Path(__file__).with_name("records").joinpath("diagnosis.jsonl").read_text().splitlines()]
        result = summary.summarize(rows)
        self.assertEqual(result["pairs"], 6)
        self.assertEqual(result["both_verified"], 6)
        for row in rows:
            self.assertEqual(row["proposal"], [8081, 8080])
            self.assertEqual(row["state"], "awaiting_confirmation")
            self.assertEqual(row["tools"], ["deployment", "pods", "events"])
            self.assertEqual((row["calls"], row["successful_calls"]), (3, 3))
            self.assertTrue(all(ms > 0 for ms in row["tool_ms"]))
        with self.assertRaises(ValueError):
            summary.summarize(rows[:-1])
        self.assertEqual(summary.summarize([{**rows[0], "verified": False}, *rows[1:]])["both_verified"], 5)
