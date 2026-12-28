"""Persistent job state, the counters of Act 3, and the WebSocket hub.

Job metadata is stored in SQLite under the data directory. Uploaded photos and
results remain files beside the database, so a Pod restart preserves completed jobs.
Queued and running jobs are marked interrupted when a new process loads the state.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .config import TAP_LIMIT, Settings

STAGES = ("sandbox", "agent", "collect")


@dataclass
class Job:
    id: str
    instruction: str
    theme: str | None
    photo: bytes = field(repr=False)
    status: str = "queued"            # queued, running, done, failed
    stage: str | None = None
    error: str | None = None
    created: float = field(default_factory=time.time)
    timings: dict[str, int] = field(default_factory=dict)   # stage -> milliseconds
    steps: list[dict] = field(default_factory=list)          # what the agent did, in order
    model_usage: list[dict] = field(default_factory=list)
    started_ns: int = 0
    ended_ns: int = 0               # wall-clock end; the picture can arrive before the job ends
    spans: list[dict] = field(default_factory=list, repr=False)   # the application's own spans of this job
    trace_id: str = field(default_factory=lambda: secrets.token_hex(16))
    span_id: str = field(default_factory=lambda: secrets.token_hex(8))
    sandbox_id: str | None = None
    sandbox_waiting_for_quota: bool = False
    normalized: bool = False
    edited: bool = False
    finished_by: str | None = None    # "agent", or "application" when the agent skipped the last step
    prompt: str | None = None         # the editing prompt the agent wrote
    backend: str | None = None
    backend_real: bool = False
    mode: str = "stub"                # edit, reimagine or stub: what the result is (imaging/__init__.py)
    description: str | None = None    # reimagine only: what the vision model said about the photo
    image_prompt: str | None = None   # reimagine only: the prompt the image model got
    description_cut: bool = False     # reimagine only: the description did not fit the prompt limit
    has_source: bool = False          # the normalised photo was kept, to show beside the result
    attempts: int = 0
    started: float = 0.0              # monotonic clock, when the job began to run
    prepared: dict | None = None      # what was started ahead of the job, and how long that took
    prompt_added: str | None = None   # what the application added to the agent's prompt
    edit_task: asyncio.Task[None] | None = field(default=None, repr=False)   # the edit, running beside the agent
    edit_error: str | None = None
    finish_called: bool = False       # the last sandbox step was started
    edit_at: int | None = None        # ms into the job at which the image model was started
    raced: int = 1                    # identical requests sent to the image provider at once
    race: list | None = None          # what became of each of them, once known
    race_records: list = field(default_factory=list, repr=False)   # the same, with the times the trace needs
    edit_started_ns: int = 0
    spans_sent: int = 0               # how many of `spans` have been sent to the trace store
    open_spans: dict = field(default_factory=dict, repr=False)   # spans that have begun and not ended, by id
    origin: str = "control"           # "page": uploaded with the job by the console; "control": a presenter control set it
    upload_bytes: int = 0
    upload_ms: int | None = None      # how long the application took to read the upload, when it came with the job
    fallback: dict | None = None      # the first provider gave no picture and the second edited: from, to, reason

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-01"

    def public(self) -> dict:
        from . import pipeline
        return {"pipeline": pipeline.steps(self), "notes": pipeline.notes(self), "id": self.id, "status": self.status, "stage": self.stage, "error": self.error,
                "instruction": self.instruction, "theme": self.theme, "timings": self.timings,
                "steps": self.steps, "model_usage": self.model_usage, "prompt": self.prompt, "backend": self.backend,
                "origin": self.origin, "sandbox_id": self.sandbox_id,
                "backend_real": self.backend_real, "finished_by": self.finished_by, "attempts": self.attempts,
                "mode": self.mode, "description": self.description, "image_prompt": self.image_prompt,
                "description_cut": self.description_cut, "prepared": self.prepared,
                "prompt_added": self.prompt_added, "edit_at": self.edit_at, "raced": self.raced, "race": self.race,
                "fallback": self.fallback,
                # How long the job has run, so that a page opened in the middle shows the right clock.
                "running_ms": int((time.monotonic() - self.started) * 1000) if self.status == "running" and self.started else None,
                "source": f"/api/images/{self.id}-source.jpg" if self.has_source else None,
                "trace_id": self.trace_id, "image": f"/api/images/{self.id}.jpg" if self.status == "done" else None}

    def persisted(self) -> dict:
        """Return durable fields while excluding photo bytes and live asyncio tasks."""
        return {
            "id": self.id, "instruction": self.instruction, "theme": self.theme,
            "status": self.status, "stage": self.stage, "error": self.error,
            "created": self.created, "timings": self.timings, "steps": self.steps,
            "model_usage": self.model_usage, "started_ns": self.started_ns,
            "ended_ns": self.ended_ns, "spans": self.spans,
            "trace_id": self.trace_id, "span_id": self.span_id,
            "sandbox_id": self.sandbox_id,
            "sandbox_waiting_for_quota": self.sandbox_waiting_for_quota,
            "normalized": self.normalized, "edited": self.edited,
            "finished_by": self.finished_by, "prompt": self.prompt,
            "backend": self.backend, "backend_real": self.backend_real,
            "mode": self.mode, "description": self.description,
            "image_prompt": self.image_prompt, "description_cut": self.description_cut,
            "has_source": self.has_source, "attempts": self.attempts,
            "prepared": self.prepared, "prompt_added": self.prompt_added,
            "edit_error": self.edit_error, "finish_called": self.finish_called,
            "edit_at": self.edit_at, "raced": self.raced, "race": self.race,
            "race_records": self.race_records, "edit_started_ns": self.edit_started_ns,
            "origin": self.origin, "upload_bytes": self.upload_bytes,
            "upload_ms": self.upload_ms, "fallback": self.fallback,
        }


class QueueFull(Exception):
    pass


class State:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self._database = sqlite3.connect(settings.data_dir / "jobs.sqlite3", check_same_thread=False)
        self._database.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
        )
        self._database.commit()
        self.jobs: dict[str, Job] = {}
        self._saved_payloads: dict[str, str] = {}
        self._pending_jobs: dict[str, Job] = {}
        self.queue: asyncio.Queue[Job] = asyncio.Queue()
        self.clients: set[asyncio.Queue[str]] = set()
        self.stage_photo: bytes | None = None
        self.taps = 0                                    # requests that reached /api/tap
        self.drop_hits = 0                               # requests that reached the drill's receiving end
        self.drill: dict | None = None
        self.backend_name, self.backend_real, self.backend_mode = "stub", False, "stub"
        self.prepared = False   # a sandbox and a runtime stand ready for the next job
        self.simulation: dict | None = None   # set by simulate.py only: nothing real runs, and the page says so
        self._load_jobs()

    def _input_path(self, job_id: str) -> Path:
        return self.settings.data_dir / "jobs" / job_id / "input.jpg"

    def _save_input(self, job: Job) -> None:
        path = self._input_path(job.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".part")
        temporary.write_bytes(job.photo)
        temporary.replace(path)

    def input_photo(self, job_id: str) -> bytes:
        """Read an input on demand without retaining historical photos in memory."""
        job = self.jobs[job_id]
        if job.photo:
            return job.photo
        return self._input_path(job_id).read_bytes()

    @staticmethod
    def _payload(job: Job) -> str:
        return json.dumps(job.persisted(), ensure_ascii=False, separators=(",", ":"))

    def _save_jobs(self, jobs: Iterable[Job]) -> None:
        changed = []
        finished = []
        for job in jobs:
            # Completion of the root span follows sandbox cleanup, after the picture is shown.
            ended = next((span.get("end_ns", 0) for span in job.spans
                          if span.get("id") == job.span_id), 0)
            if ended:
                job.ended_ns = ended
            payload = self._payload(job)
            if self._saved_payloads.get(job.id) != payload:
                changed.append((job.id, payload))
            if job.status in {"done", "failed"} and job.ended_ns:
                finished.append(job.id)
        if not changed:
            return
        with self._database:
            self._database.executemany(
                "INSERT INTO jobs(id, payload) VALUES(?, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                changed,
            )
        # Update the comparison cache only after the whole transaction commits.
        self._saved_payloads.update(changed)
        # A root span ends after cleanup. Terminal jobs then remain immutable history.
        for job_id in finished:
            self._saved_payloads.pop(job_id, None)
            self._pending_jobs.pop(job_id, None)

    def _load_jobs(self) -> None:
        rows = self._database.execute("SELECT payload FROM jobs ORDER BY rowid").fetchall()
        interrupted: list[Job] = []
        for (raw,) in rows:
            data = json.loads(raw)
            job = Job(data["id"], data["instruction"], data.get("theme"), b"")
            for key, value in data.items():
                if key not in {"id", "instruction", "theme"} and hasattr(job, key):
                    setattr(job, key, value)
            job.spans_sent = len(job.spans)
            if job.status in {"queued", "running"}:
                job.status = "failed"
                job.error = "application restarted before the job completed"
                job.ended_ns = time.time_ns()
                interrupted.append(job)
                self._pending_jobs[job.id] = job
            self.jobs[job.id] = job
        self._save_jobs(interrupted)

    def clear_jobs(self, statuses: set[str] | None = None) -> None:
        selected = [job for job in self.jobs.values()
                    if statuses is None or job.status in statuses]
        if not selected:
            return
        # Commit the metadata deletion before touching memory or files. A failed SQL
        # transaction leaves everything available for an operator to retry.
        with self._database:
            self._database.executemany("DELETE FROM jobs WHERE id = ?",
                                       [(job.id,) for job in selected])
        for job in selected:
            self.jobs.pop(job.id, None)
            self._pending_jobs.pop(job.id, None)
            self._saved_payloads.pop(job.id, None)
            for filename in (f"{job.id}.jpg", f"{job.id}-source.jpg"):
                (self.settings.data_dir / "images" / filename).unlink(missing_ok=True)
            path = self._input_path(job.id)
            path.unlink(missing_ok=True)
            path.with_suffix(".part").unlink(missing_ok=True)
            if path.parent.is_dir() and not any(path.parent.iterdir()):
                path.parent.rmdir()

    # -- jobs ----------------------------------------------------------------------------
    def submit(self, instruction: str, theme: str | None, photo: bytes, origin: str = "control") -> Job:
        if len(self.waiting()) >= self.settings.max_queue_length:
            raise QueueFull("the queue is full")
        job = Job(id=secrets.token_urlsafe(8), instruction=instruction, theme=theme, photo=photo,
                  origin=origin, upload_bytes=len(photo))
        self._save_input(job)
        self.jobs[job.id] = job
        self._pending_jobs[job.id] = job
        self._save_jobs([job])
        self.queue.put_nowait(job)
        return job

    def running(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.status == "running"]

    def waiting(self) -> list[Job]:
        """Jobs that are queued or running."""
        return [j for j in self.jobs.values() if j.status in ("queued", "running")]

    # -- the hub -------------------------------------------------------------------------
    def snapshot(self) -> dict:
        from . import pipeline
        latest = max(self.jobs.values(), key=lambda j: j.created, default=None)
        return {"harness": self.settings.harness, "sandbox_backend": self.settings.sandbox_backend, "model_gateway": self.settings.model_gateway,
                "has_stage_photo": self.stage_photo is not None, "taps": self.taps, "drop_hits": self.drop_hits,
                "drill": self.drill, "tap_limit": self.settings.tap_limit,
                "tap_limit_default": self.settings.tap_limit == TAP_LIMIT,
                "themes": [{"id": t.id, "label": t.label, "instruction": t.instruction} for t in self.settings.themes],
                "job": latest.public() if latest else None, "pipeline": pipeline.steps(None),
                "busy": bool(self.waiting()), "queued": sum(1 for j in self.jobs.values() if j.status == "queued"),
                "max_concurrent_jobs": self.settings.max_concurrent_jobs, "prepared": self.prepared,
                "warm": self.settings.warm, "tracing": bool(self.settings.jaeger_url),
                "max_upload_bytes": self.settings.max_upload_bytes,
                "backend": {"name": self.backend_name, "real": self.backend_real, "mode": self.backend_mode,
                            "race": self.settings.azure_race if self.backend_name == "azure" else 1},
                "simulation": self.simulation}

    def publish(self) -> None:
        self._save_jobs(self._pending_jobs.values())
        message = json.dumps(self.snapshot())
        for client in list(self.clients):
            if client.full():      # a slow page skips states; the next one it reads is current
                client.get_nowait()
            client.put_nowait(message)
