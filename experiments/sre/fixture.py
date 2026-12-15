"""Bounded synthetic order traffic against a deliberately unready inventory."""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
import time

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

INVENTORY = "http://inventory.ail-sre.svc.cluster.local:8080/item"
LOKI = "http://loki.ail-sre.svc.cluster.local:3100/loki/api/v1/push"
LOG = logging.getLogger("sre-fixture")


class Orders:
    def __init__(self):
        self.counts = {200: 0, 503: 0}
        self.client = None

    async def order(self, request: Request):
        dependency = "inventory" if request.query_params.get("inventory") == "1" else "none"
        status = 200
        if dependency == "inventory":
            try:
                response = await self.client.get(INVENTORY, timeout=0.4)
                response.raise_for_status()
            except httpx.HTTPError:
                status = 503
        self.counts[status] += 1
        return JSONResponse({"status": status, "dependency": dependency,
                             "error": "inventory_unavailable" if status == 503 else None}, status_code=status)

    async def traffic(self):
        # A single request at a time, at most two requests per second.
        number = 0
        while True:
            await asyncio.sleep(0.65)
            number += 1
            try:
                response = await self.client.get("http://127.0.0.1:8080/order",
                                                 params={"inventory": "1" if number % 3 else "0"}, timeout=1)
                event = response.json()
                timestamp = str(time.time_ns())
                line = json.dumps(event, separators=(",", ":"))
                print(line, flush=True)
                # Log transport failure does not alter the order result or grow a queue.
                try:
                    await self.client.post(LOKI, json={"streams": [{"stream": {
                        "app": "sre-orders", "namespace": "ail-sre"}, "values": [[timestamp, line]]}]}, timeout=0.7)
                except httpx.HTTPError:
                    pass
            except (httpx.HTTPError, ValueError):
                LOG.warning("synthetic request did not complete")

    async def metrics(self, _request):
        lines = ["# HELP sre_order_requests_total Synthetic HTTP responses from the orders fixture.",
                 "# TYPE sre_order_requests_total counter"]
        lines.extend(f'sre_order_requests_total{{status="{status}"}} {count}'
                     for status, count in self.counts.items())
        return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


async def healthy(_request):
    return JSONResponse({"ok": True})


def create_app(role):
    if role not in ("inventory", "orders"):
        raise ValueError("unknown fixture role")
    orders = Orders()

    @asynccontextmanager
    async def lifespan(_app):
        if role == "inventory":
            yield
            return
        async with httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_connections=4)) as client:
            orders.client = client
            task = asyncio.create_task(orders.traffic())
            try:
                yield
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    return Starlette(routes=[Route("/ready", healthy), Route("/item", healthy)] if role == "inventory" else [
        Route("/ready", healthy), Route("/order", orders.order), Route("/metrics", orders.metrics)], lifespan=lifespan)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(os.environ["FIXTURE_ROLE"]), host="0.0.0.0", port=8080,
                proxy_headers=False, access_log=False)
