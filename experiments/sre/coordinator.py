"""Three parallel A2A investigations, then a second turn for the Kubernetes agent."""
import asyncio
import json
import os
import secrets
import time
import uuid

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

ROLES = ("kubernetes", "metrics", "logs")
BASE = "http://kagent-controller.kagent.svc.cluster.local:8083/agents/kagent/sre-"


def elapsed(start):
    return round((time.monotonic() - start) * 1000)


def validate_evidence(reports, conclusion):
    """Check this particular exercise against raw observations, not agent votes."""
    k, m, logs = [reports[role]["evidence"] for role in ROLES]
    deployments = {row["name"]: row for row in k["deployments"]}
    inv = deployments["inventory"]
    orders = deployments["orders"]
    svc = k["inventory_service"]
    status = m["requests_by_status"]
    errors = [row for row in logs["entries"] if row["status"] == 503]
    return (inv["ready"] == 0 < inv["desired"] and orders["ready"] == orders["desired"] > 0
            and inv["probe_port"] != inv["container_port"] and svc["ready_endpoints"] == 0
            and status.get("200", 0) > 0 and status.get("503", 0) > 0 and 0 < m["error_ratio"] < 1
            and bool(errors) and all(row["dependency"] == "inventory" and
                                     row["error"] == "inventory_unavailable" for row in errors)
            and any(row["status"] == 200 and row["dependency"] == "none" for row in logs["entries"])
            and all(word in conclusion.lower() for word in (
                "inventory", "503", str(inv["probe_port"]), str(inv["container_port"]))))


async def invoke(role, prompt, context=None):
    """The reports travel as data on the review turn, even if Pi starts fresh."""
    mid = str(uuid.uuid4())
    message = {"role": "ROLE_USER", "messageId": mid, "parts": [{"text": json.dumps(prompt, ensure_ascii=False)}]}
    if context:
        message["contextId"] = context
    async with httpx.AsyncClient(timeout=115, trust_env=False) as client:
        response = await client.post(BASE + role, headers={"A2A-Version": "1.0", "X-User-Id": "ail-sre"},
                                     json={"jsonrpc": "2.0", "method": "SendMessage", "id": mid,
                                           "params": {"message": message}})
        task = response.raise_for_status().json()["result"]["task"]
    print(prompt["run_id"], role, prompt["phase"], task["status"]["state"], flush=True)
    if (task["status"]["state"] != "TASK_STATE_COMPLETED" or not task.get("contextId")
            or context and task["contextId"] != context):
        raise ValueError("A2A task failed or switched context")
    report = json.loads(task["status"]["message"]["parts"][0]["text"])
    if (report["role"] != role or not isinstance(report["summary"], str)
            or not 0 < len(report["summary"].strip()) <= 6000
            or type(report["model_calls"]) is not int or not 1 <= report["model_calls"] <= 4
            or report["tool_calls"] != (0 if context else 1)):
        raise ValueError("Unexpected agent report")
    if not context:
        evidence = report["evidence"]
        if evidence["role"] != role or evidence["namespace"] != "ail-sre":
            raise ValueError("Mismatched data source")
    return report, task["contextId"]


class Run:
    def __init__(self, language="zh"):
        self.started = None
        self.phase = "idle"
        self.language = language
        self.run_id = ""
        self.agents = {r: dict(role=r, state="idle", elapsed_ms=0, summary="", model_calls=0,
                               tool_calls=0, evidence=None, error_code=None) for r in ROLES}
        self.review = dict(state="idle", elapsed_ms=0, summary="", model_calls=0)
        self.verified = False
        self.elapsed_ms = 0
        self.review_started = None

    def snapshot(self):
        duration = elapsed(self.started) if self.phase in ("running", "reviewing") else self.elapsed_ms
        agents = [dict(a, elapsed_ms=duration) if a["state"] == "running" else a for a in self.agents.values()]
        review = self.review
        if self.phase == "reviewing":
            review = dict(review, elapsed_ms=elapsed(self.review_started))
        return dict(run_id=self.run_id, language=self.language, state=self.phase, agents=agents,
                    elapsed_ms=duration, verified=self.verified, review=review,
                    error_code="failed" if self.phase == "failed" else None)

    async def inspect(self, role):
        row = self.agents[role]
        start = time.monotonic()
        try:
            report, context = await invoke(role, dict(phase="inspect", run_id=self.run_id, language=self.language))
            row.update(state="done", summary=report["summary"], evidence=report["evidence"],
                       model_calls=report["model_calls"], tool_calls=report["tool_calls"])
            return context
        except Exception as exc:
            print(self.run_id, role, type(exc).__name__, flush=True)
            row.update(state="failed", error_code="inspect")
        finally:
            row["elapsed_ms"] = elapsed(start)

    def start(self):
        self.run_id = secrets.token_hex(16)
        self.started = time.monotonic()
        self.phase = "running"
        for a in self.agents.values():
            a["state"] = "running"
        return asyncio.create_task(self.execute())

    async def execute(self):
        try:
            contexts = await asyncio.gather(*(self.inspect(role) for role in ROLES))
            if not all(contexts) or len(set(contexts)) != 3:
                self.phase = "failed"
                return
            reports = [{k: r[k] for k in ("role", "summary", "evidence")} for r in self.agents.values()]
            self.phase = "reviewing"
            self.review_started = time.monotonic()
            self.review["state"] = "running"
            packet = dict(phase="review", language=self.language, run_id=self.run_id, reports=reports)
            result, _ = await invoke("kubernetes", packet, contexts[0])
            self.verified = validate_evidence(self.agents, result["summary"])
            self.review.update(state="done", summary=result["summary"], model_calls=result["model_calls"])
            self.phase = "done"
        except Exception as exc:
            print(self.run_id, "review", type(exc).__name__, flush=True)
            self.review["state"] = self.phase = "failed"
        finally:
            if self.review_started:
                self.review["elapsed_ms"] = elapsed(self.review_started)
            self.elapsed_ms = elapsed(self.started)


def create_app(key):
    if len(key) < 32:
        raise ValueError("Missing coordinator credential")
    current, task = Run(), None

    async def handle(request):
        nonlocal current, task
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), ("Bearer " + key).encode()):
            return JSONResponse({}, 401)
        if request.method == "GET":
            return JSONResponse(current.snapshot())
        if task and not task.done():
            return JSONResponse(current.snapshot(), 409)
        try:
            payload = await request.json()
            if payload not in ({"language": "zh"}, {"language": "en"}):
                raise ValueError()
        except ValueError:
            return JSONResponse({}, 400)
        # No await between the final check and task assignment.
        if task and not task.done():
            return JSONResponse(current.snapshot(), 409)
        current = Run(payload["language"])
        task = current.start()
        return JSONResponse(current.snapshot(), 202)

    return Starlette(routes=[Route("/state", handle), Route("/diagnose", handle, methods=["POST"])])


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_app(os.environ["SRE_KEY"]), host="0.0.0.0", port=8181, access_log=False, proxy_headers=False)
