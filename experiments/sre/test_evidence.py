"""Offline checks for the scoped SRE evidence and synthetic requests."""
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock

import httpx
from starlette.requests import Request
import yaml

from experiments.sre import evidence, fixture


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_role_is_rejected(self):
        with self.assertRaises(ValueError):
            await evidence.collect("secrets")

    def test_metrics_are_observations_and_absence_is_pending(self):
        def vector(status, value):
            return {"metric": {"status": status}, "value": [1, value]}
        data = {"status": "success", "data": {"resultType": "vector", "result": [
            vector("200", "10"), vector("503", "20")]}}
        result = evidence.metrics(data)
        self.assertEqual(result["requests_by_status"], {"200": 10, "503": 20})
        self.assertEqual(result["total_requests"], 30)
        self.assertAlmostEqual(result["error_ratio"], 0.6667)
        data["data"]["result"] = []
        self.assertIsNone(evidence.metrics(data)["error_ratio"])
        for status, value in [("private", "10"), ("503", "NaN"), ("503", "-3")]:
            data["data"]["result"] = [vector(status, value)]
            with self.assertRaises(ValueError):
                evidence.metrics(data)
        data["data"]["result"] = [vector("200", "1"), vector("200", "2")]
        with self.assertRaises(ValueError):
            evidence.metrics(data)

    def test_logs_drop_extraneous_content_and_bound_results(self):
        streams = [{"stream": {"app": "sre-orders", "namespace": "ail-sre"}, "values": [
            [str(n), json.dumps({"status": 503, "dependency": "inventory", "error": "inventory_unavailable",
                                 "unrelated": "must not be returned"})] for n in range(20)]}]
        data = {"status": "success", "data": {"resultType": "streams", "result": streams}}
        parsed = evidence.logs(data)
        self.assertEqual(parsed["count"], 12)
        self.assertEqual(parsed["entries"][0]["timestamp_ns"], "19")
        self.assertNotIn("unrelated", parsed["entries"][0])
        streams[0]["stream"]["namespace"] = "other"
        with self.assertRaises(ValueError):
            evidence.logs(data)

    async def test_orders_counts_real_dependency_failure_and_success(self):
        orders = fixture.Orders()
        orders.client = AsyncMock()
        request = Request({"type": "http", "query_string": b"inventory=1"})
        orders.client.get.side_effect = httpx.ConnectError("no endpoints")
        failed = await orders.order(request)
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(json.loads(failed.body), {"status": 503, "dependency": "inventory",
                                                  "error": "inventory_unavailable"})
        plain = await orders.order(Request({"type": "http", "query_string": b""}))
        self.assertEqual(plain.status_code, 200)
        self.assertEqual(orders.counts, {200: 1, 503: 1})
        orders.client.get.assert_awaited_once_with(fixture.INVENTORY, timeout=0.4)
        exported = await orders.metrics(request)
        self.assertIn('status="503"} 1', exported.body.decode())
        self.assertIn('status="200"} 1', exported.body.decode())

    def test_deployment_only_exposes_selected_fields(self):
        item = {"metadata": {"name": "inventory", "private": "hidden"}, "spec": {"replicas": 1,
                "template": {"spec": {"containers": [{"ports": [{"containerPort": 8080}],
                "readinessProbe": {"httpGet": {"port": 8081}}, "env": [{"name": "KEY", "value": "hidden"}]}]}}},
                "status": {}}
        self.assertEqual(evidence.deployment(item), {"name": "inventory", "desired": 1, "ready": 0,
                         "available": 0, "container_port": 8080, "probe_port": 8081})

    def test_fixture_rbac_and_probe_scope(self):
        objects = list(yaml.safe_load_all(Path(__file__).with_name("fixture.yaml").read_text()))
        role = next(o for o in objects if o["kind"] == "Role")
        self.assertTrue(all(r["verbs"] == ["get"] and r["resourceNames"] for r in role["rules"]))
        self.assertFalse(any("secrets" in r["resources"] or "pods/log" in r["resources"] for r in role["rules"]))
        deployments = {o["metadata"]["name"]: o for o in objects if o["kind"] == "Deployment"}
        for name in ("orders", "inventory"):
            spec = deployments[name]["spec"]["template"]["spec"]
            self.assertFalse(spec["automountServiceAccountToken"])
            self.assertEqual(spec["containers"][0]["ports"][0]["containerPort"], 8080)
        self.assertEqual(deployments["inventory"]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]["port"], 8081)


if __name__ == "__main__":
    unittest.main()
