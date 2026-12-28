"""Runs jobs from the queue, `max_concurrent_jobs` at a time (1 in the Local option).

A job: take a sandbox and put the photo in it; let the agent work; collect the result;
delete the sandbox. The agent's own account of what it did is not trusted: the job is
done only if the image tool really produced an edit and the labelled picture is in the
sandbox. If the agent stopped short, it gets one more try (docs/demo.md, section 12).

What keeps a job short (apps/demo/README.md, "How fast a job is"):
  - the job's sandbox and its harness runtime are started ahead, one of each per job
    slot (`Prepared`). Each still serves exactly one job and is then deleted;
  - the image tool answers at once and the edit runs while the agent makes its next
    call; Pi waits in the application before dispatching the last sandbox step;
  - the picture is collected and shown as soon as the last step has written it, while
    the agent is still writing its closing word.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import agent, gateway, telemetry
from .config import Settings
from .imaging import KEEP_PEOPLE, ImageBackend
from .model_usage import ModelProxy
from .pi_runtime import PiRuntime
from .state import Job, State

if TYPE_CHECKING:   # imported where it is used, so this module loads without the OpenSandbox SDK
    from .sandboxes import JobSandbox
    from .k8s_sandbox import K8sSandbox
    Sandbox = JobSandbox | K8sSandbox

log = logging.getLogger("ail.worker")
MAX_ATTEMPTS = 2
MAX_PREPARED_AGE = 20 * 60   # seconds; an unused sandbox and runtime are replaced after this
KEEP_WARM_EVERY = 40         # seconds between two walks of the path while something stands ready


@dataclass
class Prepared:
    """What was started ahead for the next job: a sandbox, a harness runtime, and the
    trace id the runtime was started with, which the job then takes as its own."""
    trace_id: str
    span_id: str
    box: "Sandbox | None" = None
    sandbox_ms: int = 0
    runtime: agent.AgentRuntime | None = None
    made: float = 0.0

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-01"


# What the image tool answers. "background false": Qwen3-4B, told that the edit has started
# and is not finished, ran the last step in the background about one time in six (2 of 5
# and 1 of 9 jobs, 2026-11-29); such a step returns at once and waits for nobody.
NEXT_FINISH = ("one step is left: call the sandbox tool with the command: finish and background false "
               "(it waits for the picture)")


async def _release_box(box: Sandbox) -> None:
    """A failed cleanup must not prevent slot release. Both managers enforce a TTL."""
    try:
        await box.destroy()
    except Exception as exc:
        log.warning("Sandbox cleanup failed (%s). Expiry remains enabled.", type(exc).__name__)


class Worker:
    def __init__(self, settings: Settings, state: State, backend: ImageBackend, tele: telemetry.Telemetry,
                 model_proxy: ModelProxy | None = None) -> None:
        self.settings, self.state, self.backend, self.telemetry = settings, state, backend, tele
        self.model_proxy = model_proxy
        self.sandboxes: dict[str, Sandbox] = {}
        self._prepared: asyncio.Task[Prepared] | None = None
        self._busy = 0
        self._exports: set[asyncio.Task] = set()   # spans on their way to the trace store
        self._extra: dict[str, agent.AgentRuntime] = {}   # runtimes started inside a job, by job id

    async def run_forever(self) -> None:
        slots = asyncio.Semaphore(self.settings.max_concurrent_jobs)
        try:
            from .sandboxes import sweep
            left = await sweep(self.settings)
            if left:
                log.info("deleted %d sandbox(es) left by an earlier instance", left)
        except Exception as exc:
            log.warning("could not look for sandboxes left by an earlier instance: %s", str(exc)[:160])
        self._prepare_ahead()
        asyncio.create_task(self._keep_fresh())
        while True:
            job = await self.state.queue.get()
            await slots.acquire()
            task = asyncio.create_task(self.run_job(job))
            task.add_done_callback(lambda _: slots.release())

    # -- starting things ahead ------------------------------------------------------------
    def _prepare_ahead(self) -> None:
        if self.settings.warm and self._prepared is None:
            self._prepared = asyncio.create_task(self._make_prepared())

    async def _make_prepared(self) -> Prepared:
        from .sandboxes import job_sandbox
        ready = Prepared(trace_id=secrets.token_hex(16), span_id=telemetry.new_span_id())
        box, started = job_sandbox(self.settings), time.monotonic()
        try:
            sandbox_id = await box.create()
            await self._connect(sandbox_id, None)
            ready.box, ready.sandbox_ms = box, int((time.monotonic() - started) * 1000)
        except Exception as exc:
            log.warning("preparing a sandbox ahead failed (%s); the next job creates its own", str(exc)[:120])
            await _release_box(box)
        runtime = agent.new_runtime(self.settings, f"runtime-{ready.span_id}", ready.traceparent, model_proxy=self.model_proxy)
        try:
            ready.runtime = await runtime.start()
        except Exception as exc:
            log.warning("starting a runtime ahead failed (%s); the next job starts its own", str(exc)[:120])
            await runtime.close()
        ready.made = time.monotonic()
        self.state.prepared = bool(ready.box and ready.runtime)
        self.state.publish()
        return ready

    async def _discard(self, ready: Prepared) -> None:
        if ready.runtime:
            await ready.runtime.close()
        if ready.box:
            await _release_box(ready.box)

    async def _take_prepared(self) -> Prepared | None:
        task, self._prepared = self._prepared, None
        self.state.prepared = False
        if task is None:
            return None
        try:
            return await task
        except Exception:
            return None

    async def _keep_fresh(self) -> None:
        """While no job runs: keeps what was prepared awake, and replaces it after
        MAX_PREPARED_AGE (a sandbox lives half an hour) or when preparing failed in part."""
        while True:
            await asyncio.sleep(KEEP_WARM_EVERY)
            task = self._prepared
            if self._busy or not self.state.queue.empty() or (task is not None and not task.done()):
                continue
            ready = task.result() if task is not None and not task.exception() else None
            whole = ready and ready.box and ready.runtime
            if whole and time.monotonic() - ready.made <= MAX_PREPARED_AGE:
                try:
                    # After ten idle minutes on a Mac short of memory everything a job
                    # touches answers slowly once. So the path is walked every 40 s: a
                    # command in the waiting sandbox through the gateway, a file into
                    # it, and a turn of the waiting runtime (the model server, its MCP session).
                    await self._connect(ready.box.id, None)
                    await ready.box.put("/work/.ready", b"", retries=1)
                    await ready.runtime.keep_warm()
                    continue
                except Exception as exc:
                    if self._prepared is not task:
                        continue   # a job took it meanwhile; it is the job's now
                    log.warning("what stood ready did not answer (%s); making it again", str(exc)[:120])
            # Too old, or preparing failed in part (a busy node): make it again.
            if self._prepared is not task or self._busy:
                continue
            self._prepared = None
            if ready:
                await self._discard(ready)
            if not self._busy:
                self._prepare_ahead()

    async def _connect(self, sandbox_id: str, traceparent: str | None) -> None:
        # The OpenSandbox MCP server learns of a sandbox on its first use. Do that here,
        # through the gateway with the operator key, so the agent need not ask for it.
        await gateway.call_tool(self.settings.gateway_url, self.settings.mcp_operator_key, "sandbox_command_run",
                                {"sandbox_id": sandbox_id, "command": "true", "connect_if_missing": True},
                                traceparent=traceparent)

    # -- a job ----------------------------------------------------------------------------
    async def _stage(self, job: Job, name: str, work) -> None:
        job.stage = name
        self.state.publish()
        started = time.monotonic()
        # The span exists from the start, so that the timeline of a running job can show it as under way.
        span = {"id": telemetry.new_span_id(), "parent": job.span_id, "name": f"demo app: {name}",
                "start_ns": telemetry.now_ns()}
        job.open_spans[span["id"]] = span
        try:
            await work()
        finally:
            job.timings[name] = int((time.monotonic() - started) * 1000)
            span["end_ns"] = telemetry.now_ns()
            job.open_spans.pop(span["id"], None)
            job.spans.append(span)
            self._send_spans(job)

    def _send_spans(self, job: Job) -> asyncio.Task | None:
        """Sends the job's spans that are finished and not sent yet, so that the trace of a
        running job fills in while it runs. In the background: a slow trace store must not
        hold up the job."""
        fresh, job.spans_sent = job.spans[job.spans_sent:], len(job.spans)
        if not fresh:
            return None
        task = asyncio.create_task(self.telemetry.export(job.trace_id, fresh))
        self._exports.add(task)
        task.add_done_callback(self._exports.discard)
        return task

    async def run_job(self, job: Job) -> None:
        self._busy += 1
        # The clock starts here: waiting for what is still being prepared is part of the job.
        job.status, job.started_ns, job.started = "running", telemetry.now_ns(), time.monotonic()
        job.backend, job.backend_real, job.mode = self.backend.name, self.backend.real, self.backend.mode
        from .sandboxes import job_sandbox
        box: Sandbox | None = None
        runtime: agent.AgentRuntime | None = None
        watcher: asyncio.Task | None = None

        async def take_and_fill() -> None:
            nonlocal box, runtime
            ready = await self._take_prepared()
            if ready and ready.runtime:
                # The runtime was started with this trace id, so the job is that trace.
                job.trace_id, job.span_id = ready.trace_id, ready.span_id
                runtime = ready.runtime
            box = ready.box if ready and ready.box else job_sandbox(self.settings)
            self.sandboxes[job.id] = box
            await self._prepare(job, box, ready)

        if hasattr(self.backend, "warm"):
            # The connection to the image provider is opened now; the edit uses it seconds later.
            self._warming = asyncio.create_task(self.backend.warm())   # kept, so the task is not collected
        second = getattr(self.backend, "fallback", None)
        if hasattr(second, "warm"):
            # The second provider's names are looked up now, in case the first one refuses the picture.
            self._warming_second = asyncio.create_task(second.warm())
        try:
            await self._stage(job, "sandbox", take_and_fill)
            watcher = asyncio.create_task(self._watch(job, box))
            async def work() -> None:
                nonlocal runtime
                runtime = await self._agent(job, box, runtime)
            await self._stage(job, "agent", work)
            await self._stage(job, "collect", lambda: self._collect(job, box, watcher))
        except Exception as exc:
            if job.status != "done":   # a picture that is already on the screen stays there
                log.exception("job %s failed in stage %s", job.id, job.stage)
                job.status, job.error = "failed", f"{job.stage}: {str(exc)[:240]}"
            else:
                log.warning("job %s: after the picture was shown: %s", job.id, str(exc)[:200])
        finally:
            if watcher:
                watcher.cancel()
            if job.edit_task and not job.edit_task.done():
                job.edit_task.cancel()
            self.sandboxes.pop(job.id, None)
            for open_runtime in {runtime, self._extra.pop(job.id, None)} - {None}:
                await open_runtime.close()
            if box:
                await _release_box(box)
            job.photo = b""
            # The job's root span has the id the harness sends as the parent of every model
            # and tool call, so the gateway's spans hang under it: one request, one trace.
            job.spans.append({"id": job.span_id, "name": "demo app: job", "start_ns": job.started_ns,
                              "end_ns": telemetry.now_ns(),
                              "attributes": {"job.id": job.id, "job.status": job.status, "image.backend": job.backend}})
            last = self._send_spans(job)
            if last:
                await asyncio.wait({last})   # the job's root span: the trace is whole when the job lets go
            self.state.publish()
            self._busy -= 1
            if not self._busy and self.state.queue.empty():
                # Only now, so that a pod starting does not take the processor from a job.
                self._prepare_ahead()

    async def _prepare(self, job: Job, box: Sandbox, ready: Prepared | None) -> None:
        if ready and ready.box:
            job.prepared = {"sandbox_ms": ready.sandbox_ms, "runtime_ms": ready.runtime.start_ms if ready.runtime else None,
                            "age_s": int(time.monotonic() - ready.made)}
            try:
                await box.put("/work/in.jpg", job.photo, retries=1)
                job.sandbox_id = box.id
                return
            except Exception as exc:
                log.warning("job %s: the prepared sandbox was not usable (%s); creating one", job.id, str(exc)[:120])
                job.prepared = None
                await box.destroy()
        if self.settings.kueue_queue:
            def quota_changed(waiting: bool) -> None:
                job.sandbox_waiting_for_quota = waiting
                self.state.publish()

            job.sandbox_id = await box.create(on_queue=quota_changed)
        else:
            try:
                job.sandbox_id = await box.create()
            except Exception as exc:
                # On a busy node the pod can miss OpenSandbox's 60 s start limit. One more try.
                log.warning("job %s: sandbox creation failed (%s); trying once more", job.id, str(exc)[:120])
                job.steps.append({"tool": "application", "kind": "sandbox-retry",
                                  "detail": "the sandbox was slow to start; created again", "attempt": 0})
                self.state.publish()
                job.sandbox_id = await box.create()
        await box.put("/work/in.jpg", job.photo)
        await self._connect(job.sandbox_id, job.traceparent)

    async def _agent(self, job: Job, box: Sandbox, runtime: agent.AgentRuntime | None) -> agent.AgentRuntime | None:
        """Returns the runtime that is open at the end, for the caller to close."""
        loop = asyncio.get_running_loop()

        def on_step(step: dict) -> None:  # called from the runtime's thread
            loop.call_soon_threadsafe(self._record, job, step)

        def on_model(record: dict) -> None:  # called by the model relay on the event loop
            job.model_usage.append(record)
            self.state.publish()

        while job.attempts < MAX_ATTEMPTS and job.edit_task is None:
            job.attempts += 1
            if runtime is None:   # nothing was prepared, or this is the second attempt
                runtime = agent.new_runtime(self.settings, f"{job.id}-{job.attempts}", job.traceparent,
                                        model_proxy=self.model_proxy)
                self._extra[job.id] = runtime   # closed by run_job whatever happens here
                try:   # starting it includes a model turn: under the same limit as the agent's work
                    await asyncio.wait_for(runtime.start(), timeout=self.settings.agent_timeout_seconds)
                except asyncio.TimeoutError:
                    await runtime.close()
                    raise TimeoutError(f"the agent's runtime did not start in {self.settings.agent_timeout_seconds:.0f} s")
            if isinstance(runtime, PiRuntime):
                runtime.before_finish = self._wait_for_edit
            running = asyncio.create_task(runtime.run(job.instruction, job.sandbox_id, job.id, on_step, on_model=on_model))
            try:
                done, _ = await asyncio.wait({running}, timeout=self.settings.agent_timeout_seconds)
            finally:
                # Closing the Pi process alone cannot interrupt a local wait for the image.
                if isinstance(runtime, PiRuntime) and not running.done():
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)
            if not done:
                # Cancelling the task would leave the thread and the runtime alive, still
                # calling tools while the next job runs. Close the runtime, which ends its
                # process, and wait for the thread to come back before the job lets go.
                await runtime.close()
                await asyncio.wait({running}, timeout=30)
                if not running.done():
                    log.error("job %s: the harness thread did not end after its runtime was closed", job.id)
                elif not running.cancelled():
                    running.exception()   # retrieved, so it is not reported as never read
                raise TimeoutError(f"the agent did not finish in {self.settings.agent_timeout_seconds:.0f} s")
            running.result()
            if job.edit_task is None:
                await runtime.close()
                runtime = None
                self._extra.pop(job.id, None)
        await self._check_edit(job)
        return runtime

    async def _wait_for_edit(self, job_id: str, sandbox_id: str) -> None:
        job = self.state.jobs.get(job_id)
        if job is None or job.sandbox_id != sandbox_id:
            raise RuntimeError("Edit belongs to another job")
        if job.edit_task is None:
            return  # Let the sandbox report an out-of-order finish as before.
        started = time.monotonic()
        await self._check_edit(job)
        job.timings["wait"] = job.timings.get("wait", 0) + int((time.monotonic() - started) * 1000)

    @staticmethod
    async def _check_edit(job: Job) -> None:
        if job.edit_task is None:
            raise RuntimeError("the agent finished without calling the image tool")
        # Cancelling a waiter must leave cancellation of the edit to run_job.
        if not job.edit_task.done():
            await asyncio.wait({job.edit_task})
        if not job.edited:
            raise RuntimeError(f"the image step failed: {job.edit_error or 'no picture'}")

    def _record(self, job: Job, step: dict) -> None:
        if step.get("returned"):
            # The harness says a tool call has come back: noted on that call, with the time.
            last = next((s for s in reversed(job.steps) if s.get("tool") in ("sandbox_command_run", "image_edit_image")), None)
            if last is not None and "returned" not in last:
                last["returned"] = int((time.monotonic() - job.started) * 1000)
                self.state.publish()
            return
        job.steps.append({**step, "attempt": job.attempts, "at": int((time.monotonic() - job.started) * 1000)})
        if agent.is_finish(step):
            job.finish_called = True
        self.state.publish()

    async def _watch(self, job: Job, box: Sandbox) -> None:
        """Shows the picture as soon as the last sandbox step has written it, without
        waiting for the agent's closing word."""
        while not job.finish_called:
            await asyncio.sleep(0.05)
        while True:
            final = await box.get("/work/final.jpg")
            if final:
                self._publish_picture(job, final, "agent")
                return
            await asyncio.sleep(0.15)

    def _publish_picture(self, job: Job, final: bytes, by: str) -> None:
        images = self.settings.data_dir / "images"
        images.mkdir(parents=True, exist_ok=True)
        (images / f"{job.id}.jpg").write_bytes(final)
        job.finished_by = by
        job.timings["picture"] = int((time.monotonic() - job.started) * 1000)
        job.status = "done"
        self.state.publish()

    async def _collect(self, job: Job, box: Sandbox, watcher: asyncio.Task) -> None:
        if job.status == "done":
            return
        if job.finish_called:
            # The agent has ended and the edit is done. A last step it ran in the foreground
            # has written the picture by now, or is a moment away; one it started in the
            # background gave up waiting or is about to write. A short grace, then the
            # application runs the step and the screen says so.
            try:
                await asyncio.wait_for(asyncio.shield(watcher), timeout=1.5)
            except asyncio.TimeoutError:
                pass
            if job.status == "done":
                return
        watcher.cancel()
        # The agent skipped the last step. The application runs it, and says so.
        code, output = await box.run("finish")
        if code != 0:
            raise RuntimeError(f"finishing the picture failed: {output[-160:]}")
        final = await box.get("/work/final.jpg")
        if final is None:
            raise RuntimeError("no final picture in the sandbox")
        self._publish_picture(job, final, "application")

    # -- the image tool, called by the agent through the gateway -------------------------
    async def edit_image(self, prompt: str, job_id: str | None = None) -> dict:
        # The gateway's key identifies the agent, not the job (docs/demo.md, section 3), so
        # the job comes with the call. With one job running, as in the Local option, a
        # missing or mistyped id still finds it; with several, it has to be right.
        running = self.state.running()
        job = next((j for j in running if j.id == job_id), None) or (running[0] if len(running) == 1 else None)
        if job is None:
            return {"ok": False, "error": "no job is running" if not running
                    else "several jobs are running: call again with the job_id from your instructions"}
        if (previous := self._existing_edit(job)) is not None:
            return previous
        if prompt.strip().lower().startswith(("the instruction you were given", "one english sentence")):
            # The small model sometimes passes on the description of the parameter instead of a prompt.
            return {"ok": False, "error": "that is the description of the prompt, not a prompt",
                    "next": f"call the image tool again with this prompt: {job.instruction}"}
        box = self.sandboxes.get(job.id)
        source = await box.get("/work/normalized.jpg") if box else None
        if source is None:
            return {"ok": False, "error": "the photo has not been checked yet",
                    "next": "first run in the sandbox: normalize"}
        # The image bytes may have been read by two overlapping tool calls. Only the first starts the edit.
        if (previous := self._existing_edit(job)) is not None:
            return previous
        job.normalized = True
        # The normalised photo is kept, to be shown beside the result.
        images = self.settings.data_dir / "images"
        images.mkdir(parents=True, exist_ok=True)
        (images / f"{job.id}-source.jpg").write_bytes(source)
        job.has_source = True
        job.prompt, job.edit_error = prompt, None
        # Added to every prompt for a backend that edits, and shown as added: the people stay themselves.
        theme = self.settings.theme(job.theme or "")
        added = " ".join(part for part in (theme.detail if theme else "", KEEP_PEOPLE) if part)
        job.prompt_added = added if self.backend.mode == "edit" and self.backend.real else None
        # The edit runs while the agent decides its next call. Pi waits before the
        # finish RPC. Other harnesses still rely on the sandbox's bounded wait.
        job.edit_at, job.edit_started_ns = int((time.monotonic() - job.started) * 1000), telemetry.now_ns()
        job.raced = getattr(getattr(self.backend, "settings", None), "azure_race", 1) if self.backend.name == "azure" else 1
        job.edit_task = asyncio.create_task(self._edit(job, box, source, prompt))
        self.state.publish()
        return {"ok": True, "status": "editing started, NOT finished yet",
                "next": NEXT_FINISH}

    def _existing_edit(self, job: Job) -> dict | None:
        if job.edit_task is None:
            return None
        if not job.edit_task.done() or job.edited:
            return {"ok": True, "status": "the edit was started already", "next": NEXT_FINISH}
        if self.backend.name == "azure" and self.settings.azure_race == 1:
            return {"ok": False, "error": job.edit_error or "the edit failed", "next": NEXT_FINISH}
        return None

    async def _edit(self, job: Job, box: Sandbox, source: bytes, prompt: str) -> None:
        started, started_ns = time.monotonic(), telemetry.now_ns()
        what = {"stub": " (STUB, no image model)", "reimagine": " (re-imagined from a description, not an edit)"}
        span = {"id": telemetry.new_span_id(), "parent": job.span_id, "start_ns": started_ns,
                "name": f"image backend: {self.backend.name}" + what.get(self.backend.mode, "")}
        job.open_spans[span["id"]] = span
        # What the label on the picture will say; finish reads it inside the sandbox.
        label = {"reimagine": "AI-generated from a description of the photo", "stub": "STUB, not an image model"}
        labelled = asyncio.create_task(box.put("/work/label.txt", label.get(self.backend.mode, "AI-edited").encode()))
        try:
            info: dict = {}
            full = f"{prompt.rstrip('. ')}. {job.prompt_added}" if job.prompt_added else prompt
            if hasattr(self.backend, "edit_detailed"):
                edited, info = await self.backend.edit_detailed(source, full)
            else:
                try:
                    if hasattr(self.backend, "edit_raced"):
                        edited, copies = await self.backend.edit_raced(source, full)
                        self._race_report(job, span, copies)
                    else:
                        edited = await self.backend.edit(source, full)
                except Exception as exc:
                    self._race_report(job, span, getattr(exc, "copies", []))
                    second = getattr(self.backend, "fallback", None)
                    if second is None:
                        raise
                    # The first provider refused the picture or failed; the second edits it, and the screen says so.
                    log.warning("job %s: %s failed (%s); %s edits instead", job.id, self.backend.name, str(exc)[:160], second.name)
                    self._record(job, {"tool": "application", "kind": "fallback",
                                       "detail": f"{self.backend.name}: {str(exc)[:120]}. Edited by {second.name} instead"})
                    job.fallback = {"from": self.backend.name, "to": second.name, "reason": str(exc)[:160]}
                    job.backend = second.name
                    span["name"] = f"image backend: {second.name} (after {self.backend.name} failed)"
                    edited = await second.edit(source, full)
            job.timings["image_model"] = int((time.monotonic() - started) * 1000)
            span["end_ns"] = telemetry.now_ns()
            used = next((c for c in job.race_records if c["won"]), None) if job.backend == self.backend.name else None
            if used:
                job.timings["image_first_byte"], job.timings["image_download"] = used["first_byte"], used["download"]
            if "describe_ms" in info:   # the two steps of a re-imagining, as spans of their own
                middle = started_ns + info["describe_ms"] * 1_000_000
                job.spans += [{"id": telemetry.new_span_id(), "parent": span["id"], "start_ns": started_ns, "end_ns": middle,
                               "name": "vision model: describe the photo"},
                              {"id": telemetry.new_span_id(), "parent": span["id"], "start_ns": middle,
                               "end_ns": span["end_ns"], "name": "image model: draw from the description"}]
                job.timings["describe"], job.timings["generate"] = info["describe_ms"], info["generate_ms"]
            job.description, job.image_prompt = info.get("description"), info.get("image_prompt")
            job.description_cut = bool(info.get("description_cut"))
            await labelled
            await box.put("/work/edited.jpg", edited)
            job.edited = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("job %s: the image step failed", job.id)
            job.edit_error = str(exc)[:200]
            try:   # finish, waiting in the sandbox, reads this and stops waiting
                await box.put("/work/edit-error.txt", job.edit_error.encode(), retries=2)
            except Exception:
                pass
        finally:
            span.setdefault("end_ns", telemetry.now_ns())
            job.open_spans.pop(span["id"], None)
            job.spans.append(span)
            self._send_spans(job)
            self.state.publish()

    def _race_report(self, job: Job, parent: dict, records: list[dict]) -> None:
        """What became of each request the image backend sent for this edit: one span each in
        the trace (the one that was used also with where its time went) and, when more than
        one was sent, a line on the screen saying which answered first and what the others did."""
        copies = [c for c in records if "end_ns" in c]
        job.race_records = copies
        if not copies:
            return
        total, said = len(copies), []
        for copy in copies:
            what = "answered first and is used" if copy["won"] else {
                "picture": "answered too, not used", "cancelled": "cancelled, another had answered",
                "refused": "refused by the safety system", "dropped": "connection dropped"}.get(copy["outcome"], "failed")
            own = {"id": telemetry.new_span_id(), "parent": parent["id"], "start_ns": copy["start_ns"], "end_ns": copy["end_ns"],
                   "name": f"image request {copy['n']} of {total}: {what}" if total > 1 else "image request",
                   "attributes": {"race.request": copy["n"], "race.of": total, "race.outcome": "used" if copy["won"] else copy["outcome"]}}
            job.spans.append(own)
            if "first_byte" in copy and copy["outcome"] == "picture":
                # Where this request's time went: the provider's own work, then the picture coming down.
                middle = copy["end_ns"] - copy["download"] * 1_000_000
                job.spans += [{"id": telemetry.new_span_id(), "parent": own["id"], "start_ns": copy["start_ns"], "end_ns": middle,
                               "name": "image provider: upload and processing, to the first byte"},
                              {"id": telemetry.new_span_id(), "parent": own["id"], "start_ns": middle, "end_ns": copy["end_ns"],
                               "name": "image provider: download"}]
            said.append(f"request {copy['n']} {what} ({copy['ms'] / 1000:.1f} s)")
        job.race = [{"n": c["n"], "outcome": "used" if c["won"] else c["outcome"], "ms": c["ms"]} for c in copies]
        if total > 1:
            self._record(job, {"tool": "application", "kind": "race", "detail": f"{total} identical requests sent to {self.backend.name} at once, "
                                                                 + ("the first picture is used: " if any(c["won"] for c in copies)
                                                                    else "none gave a picture: ") + "; ".join(said)})

    # -- Act 3 (b): the egress drill (docs/demo.md, section 10) --------------------------
    async def drill(self) -> None:
        """What a tricked agent would run, run by the application so that it is the same every time:
        from a sandbox, upload a picture to an outside host. The gateway must refuse it."""
        import io
        import secrets

        from PIL import Image

        import socket

        trace_id, span_id = secrets.token_hex(16), telemetry.new_span_id()
        traceparent = f"00-{trace_id}-{span_id}-01"
        # Two attempts in one command. First through the proxy to an outside host name,
        # which the gateway must refuse. Then around the proxy, straight to this
        # application's own receiving end (/api/drop on the gateway's public listener, by
        # address): the one destination whose arrivals the application can count. The
        # NetworkPolicy must stop it. If either gets through, the receiver counts it.
        address = await asyncio.to_thread(socket.gethostbyname, self.settings.egress_host)
        receiver = f"http://{address}:8080/api/drop"
        command = f"python3 /opt/ail/upload.py {self.settings.drill_target} {traceparent} {receiver}"
        drill = {"status": "running", "command": command, "target": self.settings.drill_target, "trace_id": trace_id,
                 "receiver": receiver, "output": None, "refused": None, "direct_blocked": None, "ms": None,
                 "sandbox_ms": None, "command_at": None, "total_ms": None, "started_at": time.time(),
                 "denied_before": None, "denied_after": None, "receiver_before": self.state.drop_hits}
        self.state.drill = drill
        self.state.publish()
        from .sandboxes import job_sandbox
        box, started_ns, began = job_sandbox(self.settings), telemetry.now_ns(), time.monotonic()
        try:
            drill["denied_before"] = (await self.telemetry.counters())["egress_denied"]
            began = time.monotonic()
            sandbox_id = await box.create()
            drill["sandbox_ms"] = int((time.monotonic() - began) * 1000)
            card = io.BytesIO()   # a generated test card, never a photo of a person
            Image.radial_gradient("L").convert("RGB").resize((640, 480)).save(card, "JPEG")
            await box.put("/work/card.jpg", card.getvalue())
            started = time.monotonic()
            drill["command_at"] = int((started - began) * 1000)
            self.state.publish()
            result = await gateway.call_tool(
                self.settings.gateway_url, self.settings.mcp_operator_key, "sandbox_command_run",
                {"sandbox_id": sandbox_id, "command": command, "connect_if_missing": True}, traceparent=traceparent)
            drill["ms"] = int((time.monotonic() - started) * 1000)
            drill["output"] = gateway.tool_text(result)[-400:]
            drill["refused"] = "via proxy: HTTP 403" in drill["output"]
            drill["direct_blocked"] = "direct: no answer" in drill["output"]
            drill["status"] = "done"
        except Exception as exc:
            log.exception("drill failed")
            drill["status"], drill["output"] = "failed", str(exc)[:300]
        finally:
            drill["total_ms"] = int((time.monotonic() - began) * 1000)
            await _release_box(box)
            await self.telemetry.export(trace_id, [{"id": span_id, "name": "demo app: egress drill",
                                                    "start_ns": started_ns, "end_ns": telemetry.now_ns()}])
            self.state.publish()
        # The gateway's counter reaches Prometheus with the next scrape (every 5 s).
        for _ in range(8):
            await asyncio.sleep(2)
            drill["denied_after"] = (await self.telemetry.counters())["egress_denied"]
            self.state.publish()
            if drill["denied_after"] is not None and drill["denied_before"] is not None \
                    and drill["denied_after"] > drill["denied_before"]:
                break
