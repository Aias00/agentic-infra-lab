"""Explicit live comparison. Sends a synthetic job and lab fixture evidence to the selected model."""
import argparse
import io
import json
import time

import httpx
from PIL import Image

RELEASE = "/demos/release/"


def read(client, path):
    return client.get(path).raise_for_status().json()


def wait_for(client, path, ready, timeout=240):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = read(client, path)
        if ready(state):
            return state
        time.sleep(.3)
    raise TimeoutError(path)


def usage(calls):
    return {"model": sorted({c["model"] for c in calls}), "calls": len(calls),
            "successful_calls": sum(c["ok"] for c in calls),
            "tokens": sum(c["total_tokens"] for c in calls) if all("total_tokens" in c for c in calls) else None}


def measure(client, backend, repeat=False):
    state = read(client, "/api/state")
    release = read(client, RELEASE + "state")
    if (state.get("sandbox_backend") != backend or release.get("sandbox_backend") != backend
            or state.get("simulation") is not None or state["backend"]["name"] != "stub"
            or state["backend"]["real"] or state["busy"] or (state["has_stage_photo"] and not repeat)
            or (state.get("drill") or {}).get("status") == "running" or release.get("busy")
            or release["state"] not in (("idle", "awaiting_confirmation") if repeat else ("idle",))):
        raise RuntimeError("Use a freshly switched idle lab with a stub image backend and the requested manager.")
    wait_for(client, "/api/state", lambda s: s["prepared"] or not s["warm"], timeout=150)
    client.post("/api/control/testcard").raise_for_status()
    start = time.monotonic()
    client.post("/api/control/start", json={"theme": "space"}).raise_for_status()
    job = wait_for(client, "/api/state", lambda s: (s["job"] or {}).get("status") in ("done", "failed"))["job"]
    elapsed = round((time.monotonic() - start) * 1000)
    # The final agent turn may finish after the labelled picture appears.
    if job["status"] == "done":
        job = wait_for(client, "/api/state", lambda s: "agent" in s["job"]["timings"])["job"]
    photo = {"backend": backend, "task": "photo", "status": job["status"], "prepared": job["prepared"],
             "elapsed_ms": elapsed, "finished_by": job["finished_by"], "attempts": job["attempts"],
             "tools": [step["tool"] for step in job["steps"]], **usage(job["model_usage"])}
    if job["status"] == "done":
        image = Image.open(io.BytesIO(client.get(job["image"]).raise_for_status().content))
        image.verify()
        photo["dimensions"] = image.size
    print(json.dumps(photo), flush=True)
    start = time.monotonic()
    client.post(RELEASE + "actions/diagnose", json={"language": "zh"},
                headers={"X-Release-Console": "1"}).raise_for_status()
    result = wait_for(client, RELEASE + "state", lambda s: not s.get("busy"))
    elapsed = round((time.monotonic() - start) * 1000)
    proposal = result.get("proposal") or {}
    diagnosis = {"backend": result["sandbox_backend"], "task": "diagnose", "status": result["state"],
                 "elapsed_ms": elapsed, "tools": result["steps"], "port": [proposal.get("before"), proposal.get("after")],
                 "sandbox_ms": next((s["ms"] for s in result["timeline"] if s["kind"] == "sandbox"), None),
                 **usage(result["model_usage"])}
    print(json.dumps(diagnosis), flush=True)
    if (job["status"] != "done" or job["finished_by"] != "agent" or not photo["successful_calls"]
            or result["state"] != "awaiting_confirmation" or diagnosis["port"] != [8081, 8080]
            or not diagnosis["successful_calls"] or not result["report"]["probe_mismatch"]):
        raise RuntimeError("One or more checks failed. Inspect the lab timeline.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", choices=("opensandbox", "agent-sandbox"))
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--repeat", action="store_true", help="Replace the previous test card and pending test diagnosis")
    args = parser.parse_args()
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=40) as client:
        measure(client, args.backend, args.repeat)
