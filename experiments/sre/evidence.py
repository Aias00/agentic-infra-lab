"""Fixed read-only observations for the three SRE Agent roles."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import ssl
import time

import httpx

NAMESPACE = "ail-sre"
API = "https://kubernetes.default.svc"
PROMETHEUS = "http://monitoring-kube-prometheus-prometheus.monitoring.svc.cluster.local:9090"
LOKI = "http://loki.ail-sre.svc.cluster.local:3100"
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
QUERY = 'sum by (status) (increase(sre_order_requests_total{namespace="ail-sre",service="orders"}[2m]))'
LOG_QUERY = '{app="sre-orders",namespace="ail-sre"}'


def deployment(item):
    spec, state = item["spec"], item.get("status", {})
    container = spec["template"]["spec"]["containers"][0]
    return {"name": item["metadata"]["name"], "desired": spec.get("replicas", 1),
            "ready": state.get("readyReplicas", 0), "available": state.get("availableReplicas", 0),
            "container_port": container["ports"][0]["containerPort"],
            "probe_port": container["readinessProbe"]["httpGet"]["port"]}


def metrics(payload):
    if payload.get("status") != "success" or payload.get("data", {}).get("resultType") != "vector":
        raise ValueError("metrics query failed")
    values = {}
    for row in payload["data"]["result"]:
        status = row["metric"].get("status")
        value = float(row["value"][1])
        if status not in ("200", "503") or not math.isfinite(value) or value < 0 or status in values:
            raise ValueError("unexpected metric sample")
        values[status] = round(value, 3)
    total = sum(values.values())
    return {"window_seconds": 120, "requests_by_status": values, "total_requests": round(total, 3),
            "error_ratio": round(values.get("503", 0) / total, 4) if total else None}


def logs(payload):
    if payload.get("status") != "success" or payload.get("data", {}).get("resultType") != "streams":
        raise ValueError("log query failed")
    entries = []
    for stream in payload["data"]["result"]:
        if stream["stream"].get("app") != "sre-orders" or stream["stream"].get("namespace") != NAMESPACE:
            raise ValueError("unexpected log stream")
        for timestamp, line in stream["values"]:
            row = json.loads(line)
            status = row.get("status")
            dependency = row.get("dependency")
            error = row.get("error")
            if not ((status, dependency, error) in ((200, "none", None), (200, "inventory", None),
                                                   (503, "inventory", "inventory_unavailable"))):
                raise ValueError("unexpected log event")
            if not str(timestamp).isdigit():
                raise ValueError("unexpected log timestamp")
            entries.append({"timestamp_ns": str(timestamp), "status": status,
                            "dependency": dependency, "error": error})
    entries.sort(key=lambda item: int(item["timestamp_ns"]), reverse=True)
    return {"entries": entries[:12], "count": min(len(entries), 12)}


async def collect(role):
    if role not in ("kubernetes", "metrics", "logs"):
        raise ValueError("unknown evidence role")
    common = {"role": role, "namespace": NAMESPACE,
              "collected_at": datetime.now(timezone.utc).isoformat()}
    if role == "kubernetes":
        headers = {"Authorization": "Bearer " + (SA / "token").read_text().strip()}
        tls = ssl.create_default_context(cafile=str(SA / "ca.crt"))
        async with httpx.AsyncClient(headers=headers, verify=tls, trust_env=False, timeout=5) as client:
            async def get(path):
                return (await client.get(API + path)).raise_for_status().json()
            deployments = [deployment(await get(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{name}"))
                           for name in ("orders", "inventory")]
            service = await get(f"/api/v1/namespaces/{NAMESPACE}/services/inventory")
            endpoints = await get(f"/api/v1/namespaces/{NAMESPACE}/endpoints/inventory")
        port = service["spec"]["ports"][0]
        return {**common, "source": "Kubernetes API", "deployments": deployments, "inventory_service": {
            "port": port["port"], "target_port": port["targetPort"],
            "ready_endpoints": sum(len(s.get("addresses", [])) for s in endpoints.get("subsets", []))}}
    async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
        if role == "metrics":
            response = await client.get(PROMETHEUS + "/api/v1/query", params={"query": QUERY})
            return {**common, "source": "Prometheus", **metrics(response.raise_for_status().json())}
        end = time.time_ns()
        response = await client.get(LOKI + "/loki/api/v1/query_range", params={
            "query": LOG_QUERY, "limit": 12, "direction": "backward", "start": end - 120_000_000_000, "end": end})
        return {**common, "source": "Loki", **logs(response.raise_for_status().json())}
