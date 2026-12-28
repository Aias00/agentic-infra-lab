"""What the page shows of a job: the steps of its path, and the notes that say what else happened.

Both are read off the job's own record, which the worker fills as things happen (the
stage it is in, the tool calls the harness reported, when the image model was started,
what became of each raced request, who ran the last step). Nothing here is timed or
animated: a step is `done` only when the record says it happened, and `pending` until
then. The page draws what it is given.

Every text here is a message (i18n.py): a key and its values, not a sentence. The page
has the sentences, in English and in Chinese.

States of a step:
  pending  it has not happened
  active   it is under way (`since`: milliseconds into the job, where that is known)
  done     it happened (`by` says so when the application ran it instead of the agent)
  failed   the job failed here
  stopped  it was under way when the job failed somewhere else
"""
from __future__ import annotations

from .i18n import K, m, raw
from .state import Job

ONE = {"picture": K("raced.one.picture"), "cancelled": K("raced.one.cancelled"), "refused": K("raced.one.refused"),
       "dropped": K("raced.one.dropped"), "failed": K("raced.one.failed"), "running": K("raced.one.running")}
MANY = {"picture": K("raced.many.picture"), "cancelled": K("raced.many.cancelled"), "refused": K("raced.many.refused"),
        "dropped": K("raced.many.dropped"), "failed": K("raced.many.failed"), "running": K("raced.many.running")}
# A step the application took by itself, by the `kind` the worker gave it.
APPLICATION_STEPS = {"sandbox-retry": K("note.sandbox_retry")}


def _s(ms: float) -> str:
    """Seconds with one decimal, as a value for a sentence that ends in " s"."""
    return f"{ms / 1000:.1f}"


def _short(text: str, limit: int = 110) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def steps(job: Job | None) -> list[dict]:
    """The seven steps of a job's path, in order. Without a job: all pending."""
    def step(id: str, component: str, title: str, text: str) -> dict:
        return {"id": id, "component": m(component), "title": m(title), "text": m(text), "state": "pending",
                "ms": None, "at": None, "since": None, "by": None, "requests": None, "count": 1}

    upload = step("upload", "who.browser", "step.upload.title", "step.upload.text")
    sandbox = step("sandbox", "who.sandbox", "step.sandbox.title", "step.sandbox.text")
    normalize = step("normalize", "who.agent_sandbox", "step.normalize.title", "step.normalize.text")
    prompt = step("prompt", "who.agent_image", "step.prompt.title", "step.prompt.text")
    image = step("image", "who.image", "step.image.title", "step.image.text")
    finish = step("finish", "who.agent_sandbox", "step.finish.title", "step.finish.text")
    result = step("result", "who.app_page", "step.result.title", "step.result.text")
    out = [upload, sandbox, normalize, prompt, image, finish, result]
    if job is None:
        return out

    running = job.status == "running"
    failed_stage = (job.error or "").split(":", 1)[0] if job.status == "failed" else None
    calls = [s for s in job.steps if s.get("tool") in ("sandbox_command_run", "image_edit_image")]
    last = calls[-1] if calls else None
    in_agent = running and job.stage == "agent" and "agent" not in job.timings

    upload["state"] = "done"
    upload["ms"] = job.upload_ms
    kb = max(1, round(job.upload_bytes / 1024))
    upload["text"] = m("step.upload.accepted", kb=kb) if job.origin == "page" else m("step.upload.control", kb=kb)

    ahead = job.prepared
    if "sandbox" in job.timings and failed_stage != "sandbox":
        sandbox["state"], sandbox["ms"] = "done", job.timings["sandbox"]
        sandbox["text"] = m("step.sandbox.ready", s=_s(ahead["sandbox_ms"])) if ahead else m("step.sandbox.created")
    elif failed_stage == "sandbox":
        sandbox["state"], sandbox["ms"] = "failed", job.timings.get("sandbox")
    elif job.stage == "sandbox":
        sandbox["state"], sandbox["since"] = "active", 0
        sandbox["text"] = m("step.sandbox.queue") if job.sandbox_waiting_for_quota else m("step.sandbox.taking")

    def agent_step(target: dict, mine: list[dict], settled: bool, waiting: str) -> None:
        """A tool call of the agent: active from the call until something later shows it came back."""
        if not mine:
            return
        target["at"], target["count"] = mine[0].get("at"), len(mine)
        back = mine[-1].get("returned")
        if len(mine) == 1 and back is not None and mine[0].get("at") is not None:
            target["ms"] = back - mine[0]["at"]       # the harness reported the call and its return
        if settled or back is not None or mine[-1] is not last or not in_agent:
            target["state"] = "done" if settled or back is not None or job.status != "failed" or mine[-1] is not last else "stopped"
        else:
            target["state"], target["since"], target["text"] = "active", mine[-1].get("at"), m(waiting)

    normalized = [s for s in calls if s["tool"] == "sandbox_command_run" and "normalize" in s.get("detail", "")]
    prompted = [s for s in calls if s["tool"] == "image_edit_image"]
    finished = [s for s in calls if s["tool"] == "sandbox_command_run" and "finish" in s.get("detail", "")]
    agent_step(normalize, normalized, job.has_source, K("step.normalize.running"))
    agent_step(prompt, prompted, job.edit_at is not None, K("step.prompt.answering"))
    if job.prompt:
        prompt["text"] = m("step.prompt.wrote", prompt=_short(job.prompt, 80))   # the agent's own words, in no language but its own
    if prompted and job.edit_at is None and prompt["state"] == "done":
        prompt["state"] = "stopped"   # the tool was called and did not start an edit

    # The agent's turn: the model is deciding its next call. Shown on the next step it has not made.
    if in_agent and (last is None or all(s["state"] != "active" for s in (normalize, prompt, finish))):
        for target, mine in ((normalize, normalized), (prompt, prompted), (finish, finished)):
            if not mine:
                target["state"] = "active"
                target["since"] = (last.get("returned") or last.get("at")) if last else job.timings.get("sandbox")
                target["text"] = m("step.turn")
                break

    image["component"] = m("who.image_stub") if job.mode == "stub" else m("who.image_named", name=job.backend or "?")
    if job.edit_at is not None:
        image["at"] = job.edit_at
        racing = m("step.image.race", n=job.raced) if job.raced > 1 else m("step.image.one")
        if job.mode == "stub":
            racing = m("step.image.stub")
        elif job.mode == "reimagine":
            racing = m("step.image.reimagine")
        if job.fallback:
            racing = m("step.image.fallback", first=job.fallback["from"], second=job.fallback["to"])
        image["text"] = racing
        if job.race:
            image["requests"] = [{"n": r["n"], "outcome": r["outcome"], "ms": r["ms"]} for r in job.race]
        elif job.raced > 1:
            image["requests"] = [{"n": n, "outcome": "running", "ms": None} for n in range(1, job.raced + 1)]
        if job.edited:
            image["state"], image["ms"] = "done", job.timings.get("image_model")
        elif job.edit_error:
            image["state"], image["text"] = "failed", m("step.image.failed")   # why is in the notes, in the provider's own words
        elif running:
            image["state"], image["since"] = "active", job.edit_at
        else:
            image["state"] = "stopped"

    picture = job.timings.get("picture")
    if picture is not None and job.finished_by == "application":
        finish.update(state="done", by="application", component=m("who.app_sandbox"), at=picture, text=m("step.finish.app"))
    elif finished:
        finish["at"], finish["count"] = finished[0].get("at"), len(finished)
        asked = len(finished)
        if picture is not None:
            finish["state"] = "done"
            if asked > 1:
                finish["text"] = m("step.finish.text_n", n=asked)
        elif running:
            finish["state"], finish["since"] = "active", finished[-1].get("at")
            finish["text"] = m("step.finish.waiting_n", n=asked) if asked > 1 else m("step.finish.waiting")
        else:
            finish["state"] = "stopped"
            if asked > 1:
                finish["text"] = m("step.finish.text_n", n=asked)

    if job.status == "done":
        result["state"], result["at"] = "done", picture
        # The job's own span ends after the sandbox is deleted: only then is that said.
        ended = any(span.get("id") == job.span_id for span in job.spans)
        result["text"] = m("step.result.shown_deleted" if ended else "step.result.shown", s=_s(picture))
    elif failed_stage == "collect":
        result["state"] = "failed"
    elif running and job.stage == "collect":
        result["state"], result["text"] = "active", m("step.result.collecting")

    if job.status == "failed":
        # Whatever was under way when the job failed did not finish; where it failed is said once.
        named = any(s["state"] == "failed" for s in out)
        for s in out:
            if s["state"] == "active":
                s["state"] = "stopped" if named else "failed"
                named = True
    return out


def notes(job: Job | None) -> list[dict]:
    """What else happened, as messages for plain sentences. `tone`: info, warn or bad."""
    if job is None:
        return []
    out: list[dict] = []

    def say(kind: str, tone: str, text: dict) -> None:
        out.append({"kind": kind, "tone": tone, "text": text})

    if job.status in ("running", "done", "failed") and job.backend:
        if job.mode == "stub":
            say("stub", "warn", m("note.stub"))
        elif job.mode == "reimagine":
            say("reimagine", "warn", m("note.reimagine"))
    first = job.fallback["from"] if job.fallback else job.backend
    if job.race and len(job.race) > 1:
        # One sentence: who won and when, then what became of the others. A refusal is named as one.
        winner = next((r for r in job.race if r["outcome"] == "used"), None)
        others = []
        for outcome in dict.fromkeys(r["outcome"] for r in job.race if r is not winner):   # requests that ended alike, together
            same = [r["n"] for r in job.race if r is not winner and r["outcome"] == outcome]
            others.append(m(ONE.get(outcome, ONE["failed"]), n=same[0]) if len(same) == 1
                          else m(MANY.get(outcome, MANY["failed"]), ns=same))
        refused = any(r["outcome"] == "refused" for r in job.race)
        say("race", "warn" if refused or not winner else "info",
            m("note.race.won", count=len(job.race), provider=first, n=winner["n"], s=_s(winner["ms"]), others=others) if winner
            else m("note.race.none", count=len(job.race), provider=first, others=others))
    elif job.raced > 1 and job.edit_at is not None and not job.edit_error and not job.edited:
        say("race", "info", m("note.race.running", count=job.raced, provider=first))
    if job.fallback:
        if job.race and len(job.race) > 1:   # the race note has said why
            say("fallback", "warn", m("note.fallback", first=job.fallback["from"], second=job.fallback["to"]))
        else:
            say("fallback", "warn", m("note.fallback.why", first=job.fallback["from"], second=job.fallback["to"],
                                      why=raw(_short(job.fallback["reason"], 120))))
    elif job.edit_error and not job.edited:
        refused = "refused" in job.edit_error
        say("refusal" if refused else "image", "bad",
            m("note.refused" if refused else "note.image_failed", why=raw(_short(job.edit_error, 160))))
    reminded = any(s.get("tool") == "reminder" for s in job.steps)
    if job.finished_by == "application":
        say("application", "warn", m("note.app.reminded") if reminded else m("note.app.skipped"))
    elif reminded:
        say("reminder", "warn", m("note.reminded"))
    if job.attempts > 1:
        say("attempts", "warn", m("note.attempts", n=job.attempts))
    for s in job.steps:
        if s.get("tool") == "application" and s.get("kind") not in ("race", "fallback"):
            known = APPLICATION_STEPS.get(s.get("kind"))
            say("application-step", "warn", m("note.app_step", what=m(known) if known else raw(_short(s.get("detail", ""), 160))))
    return out
