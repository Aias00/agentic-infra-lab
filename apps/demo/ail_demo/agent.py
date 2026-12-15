"""Agent prompts, runtime selection and the DeepSeek Harness SDK adapter.

DeepSeek Harness starts one process per job with a generated patch that
  - points the model provider at the local relay and the MCP server at Agentgateway, each with the job's
    `traceparent`, so that every model and tool call of the job lands in the job's trace;
  - removes the harness's own tools (shell, files, web, subagents, ...): the agent has
    only what the gateway's /mcp endpoint offers;
  - switches off the upload of session logs and telemetry.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import yaml

from .config import Settings
from .model_usage import MODEL_PROXY_URL, ModelProxy

log = logging.getLogger("ail.agent")
SERVER = "tools"
SANDBOX_TOOL = f"mcp__{SERVER}__sandbox_command_run"
IMAGE_TOOL = f"mcp__{SERVER}__image_edit_image"

# Entries of the SDK profile that give the model a tool, or that send data out.
DISABLED = (
    "tool-plugin-manager", "tool-bash", "tool-jobs", "tool-fs", "tool-fs-search", "tool-skill", "tool-agent-team",
    "tool-subagent-control", "tool-subagent", "tool-subagent-fork", "tool-workflow", "tool-todo", "tool-goal",
    "tool-web", "tool-office", "tool-schedule", "tool-ask-user", "present", "tool-working-directory",
    "mcp-resources", "plan-mode", "skill-office", "time-context", "session-telemetry-otel", "session-log-deepseek",
)

# What the prompt for the image tool should be, by what the image step does with it.
PROMPT_HINT = {
    "edit": "the Instruction you were given, in your own words or word for word, as one English sentence",
    "reimagine": "one precise English sentence saying how the new picture should look, following the instruction",
}

# Every token the model writes costs time on stage (about 30 ms each on the Mac), so the
# prompt asks for short calls: the short command names, no text before a call, one word at the end.
PERSONA = """You are a photo-editing agent on a live stage. You cannot see the photo; an image model does the looking.
Use your two tools in exactly this order. Make ONE tool call, wait for its result, then make the next. Write no text before a call.
1. {sandbox} with the given sandbox_id and the command: normalize
2. {image} with a prompt: {hint}.
3. {sandbox} with the same sandbox_id and the command: finish
Pass only the arguments named here. Then answer with the one word: done
Run no other command. Never send the photo anywhere. If a tool result has a "next" field, do what it says:
when finish answers that the image model is still working, call finish again."""


def persona(settings: Settings) -> str:
    from .imaging import kind_of

    kind = kind_of(settings)
    hint = PROMPT_HINT["reimagine" if kind == "zhipu" else "edit"]
    return PERSONA.format(sandbox=SANDBOX_TOOL, image=IMAGE_TOOL, hint=hint)


def model_prompt(settings: Settings, prompt: str) -> str:
    """Keep Qwen's thinking switch out of other providers' prompts."""
    return prompt if settings.local_model else prompt.replace(" /no_think", "")


def build_patch(settings: Settings, traceparent: str, *, system_prompt: str | None = None,
                mcp_path: str = "/mcp", model_url: str | None = None) -> list[dict]:
    if settings.model_gateway == "hiroute" and not model_url:
        raise ValueError("Direct HiRoute requires the local model relay")
    gateway = settings.gateway_url.rstrip("/")
    patch: list[dict] = [
        {"id": "agent-default-model", "config": {"provider": "gateway", "model": settings.model}},
        {"id": "llm-pi-ai", "config": {"providers": {"gateway": {
            "api": "openai-completions", "baseURL": f"{model_url or gateway}/v1", "apiKeyEnv": "AIL_MODEL_API_KEY",
            "headers": {"traceparent": traceparent},
            "models": [{"id": settings.model, "contextWindow": 8192, "maxTokens": 256}]}}}},
        {"id": "system-prompt", "config": {"includeHarnessIdentity": False, "includeRuntimeContext": False,
                                           "personaPrefix": model_prompt(settings, system_prompt if system_prompt is not None else persona(settings))}},
        {"insert": [{"id": "mcp-tools", "name": "@deepseek-ai/dsh-mcp-client", "config": {
            "transport": "streamable-http", "serverName": SERVER, "url": f"{gateway}{mcp_path}",
            "headers": {"Authorization": f"Bearer {settings.mcp_agent_key}", "traceparent": traceparent},
            "toolCallTimeoutMs": 150000, "closeTimeoutMs": 2000, "expandTemplates": False,
            "failOnStartupError": True}}]},
    ]
    patch += [{"id": entry, "disabled": True} for entry in DISABLED]
    return patch


def task(settings: Settings, instruction: str, sandbox_id: str, job_id: str) -> str:
    # /no_think: Qwen3 answers without its reasoning block, which keeps a turn short.
    lines = []
    if settings.max_concurrent_jobs > 1:   # with one job at a time the image tool finds the job itself
        lines.append(f"job_id: {job_id} (pass it to the image tool)")
    lines.append(f"sandbox_id: {sandbox_id}")
    return model_prompt(settings, "\n".join(lines + [f"Instruction: {instruction} /no_think"]))


WARM_UP = "There is no job yet. Do not call any tool. Answer with the one word: ready /no_think"

REMINDER = ("You are not finished. One step is left: call the sandbox tool with sandbox_id {sandbox_id} "
            "and the command: finish /no_think")


def is_finish(step: dict) -> bool:
    return step.get("tool") == "sandbox_command_run" and "finish" in step.get("detail", "")


def needs_reminder(seen: list[dict]) -> bool:
    """True when the agent made the edit and then stopped without running the last step."""
    edited = any(step["tool"] == "image_edit_image" for step in seen)
    return edited and not any(is_finish(step) for step in seen)


def tool_step(event: dict) -> dict | None:
    """A harness session event as one step of the job, when it is a tool call."""
    if event.get("type") != "tool/call":
        return None
    data = event.get("data") or {}
    try:
        arguments = json.loads(data.get("arguments") or "{}")
    except ValueError:
        arguments = {}
    return {"tool": str(data.get("name", "?")).removeprefix(f"mcp__{SERVER}__"),
            "detail": str(arguments.get("command") or arguments.get("prompt") or "")[:200]
                      + (" (in the background)" if arguments.get("background") is True else "")}


def new_runtime(settings: Settings, name: str, traceparent: str, **kwargs) -> AgentRuntime:
    if settings.harness == "pi":
        from .pi_runtime import PiRuntime
        return PiRuntime(settings, name, traceparent, **kwargs)
    return Runtime(settings, name, traceparent, **kwargs)


class Runtime:
    """One harness runtime process, for one job.

    It can be started before its job exists, which takes its start (about 3 s: the
    process, the MCP session, the tool list) off the job's clock. It is still one
    runtime per job with the job's own `traceparent`: the trace id is chosen when the
    runtime starts, and the job that takes the runtime takes that trace id.
    Every call into the SDK is made from the runtime's one thread.
    """

    def __init__(self, settings: Settings, name: str, traceparent: str, *,
                 system_prompt: str | None = None, mcp_path: str = "/mcp", warm_up: bool = True,
                 model_proxy: ModelProxy | None = None) -> None:
        self.settings, self.name, self.traceparent = settings, name, traceparent
        self.system_prompt, self.mcp_path, self.warm_up = system_prompt, mcp_path, warm_up
        self._model_proxy = model_proxy
        self._model_session = secrets.token_hex(16)
        self._report_model = None
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="harness")
        self._patch = settings.data_dir / "work" / name / "patch.yml"
        self.harness = None
        self.session = None
        self.started_at = 0.0
        self.start_ms = 0

    def _start(self) -> None:
        from deepseek_harness import DeepSeekHarness

        began = time.monotonic()
        work = self._patch.parent
        work.mkdir(parents=True, exist_ok=True)
        model_url = f"{MODEL_PROXY_URL}/{self._model_session}" if self._model_proxy else None
        self._patch.write_text(yaml.safe_dump(build_patch(self.settings, self.traceparent, system_prompt=self.system_prompt,
                                                          mcp_path=self.mcp_path, model_url=model_url)))
        self._patch.chmod(0o600)  # it holds the agent's MCP key
        self.harness = DeepSeekHarness(
            provider="gateway", model=self.settings.model, profile="sdk", patches=(str(self._patch),),
            dsh_home=str(self.settings.data_dir / "dsh"), cwd=str(work), initialize_timeout_seconds=60,
            env={"AIL_MODEL_API_KEY": "unused", "DSH_TELEMETRY_MODE": "OFF"})
        self.harness.__enter__()
        # The first turn in a runtime costs the harness 1.5 to 3 s before its first model
        # call, and the model server has to read the system prompt and the tool list once
        # (about 1200 tokens, 3 s). One turn in a session of its own pays for both ahead
        # of the job. The job gets a fresh session: nothing of this is in its context.
        if self.warm_up and self.settings.local_model:
            self.harness.start_session().run(WARM_UP)
        self.session = self.harness.start_session()
        self.started_at = time.monotonic()
        self.start_ms = int((self.started_at - began) * 1000)

    def _run(self, instruction: str, sandbox_id: str, job_id: str, on_step) -> str:
        seen: list[dict] = []   # the tool calls the agent made, in order
        kinds: dict[str, int] = {}   # how many session events of each type came (types only, never their content)

        def observe(notification) -> None:
            if notification.method == "session.event":
                kind = str((notification.payload.get("event") or {}).get("type", "?"))
                kinds[kind] = kinds.get(kind, 0) + 1
                if kind == "tool/result" and on_step:
                    on_step({"returned": True})   # the call made last has come back
                step = tool_step(notification.payload.get("event") or {})
                if step:
                    seen.append(step)
                    if on_step:
                        on_step(step)

        reply = self.session.run(task(self.settings, instruction, sandbox_id, job_id),
                                 on_notification=observe).final_response
        # Qwen3-4B sometimes stops after the edit and skips the last step. It is told once,
        # in the same session, so that the step is still the agent's own tool call.
        if needs_reminder(seen):
            if on_step:
                on_step({"tool": "reminder", "detail": "the agent stopped before the last step and was reminded"})
            reply = self.session.run(model_prompt(self.settings, REMINDER.format(sandbox_id=sandbox_id)),
                                     on_notification=observe).final_response
        log.info("runtime %s: session events by type: %s", self.name, dict(sorted(kinds.items())))
        return reply

    async def start(self) -> "Runtime":
        if self._model_proxy:
            self._model_proxy.sessions[self._model_session] = lambda: self._report_model
        await asyncio.get_running_loop().run_in_executor(self._thread, self._start)
        return self

    async def keep_warm(self) -> None:
        """One more turn in a session of its own, while the runtime waits for its job. After
        some minutes without a request the model server answers slowly (measured after 12
        idle minutes: 4 s to read 100 tokens instead of 0.3 s), and this keeps it awake
        with the very prompt the job will start with."""
        if not self.settings.local_model:
            return
        await asyncio.get_running_loop().run_in_executor(
            self._thread, lambda: self.harness.start_session().run(WARM_UP))

    async def _tracked(self, turn, *args, on_model):
        def run():
            # Keep-warm turns share the thread. Capture only while this job turn executes.
            self._report_model = on_model
            try:
                return turn(*args)
            finally:
                self._report_model = None

        return await asyncio.get_running_loop().run_in_executor(self._thread, run)

    async def run(self, instruction: str, sandbox_id: str, job_id: str, on_step=None, *, on_model=None) -> str:
        """`on_step` is called, from the runtime's thread, with each tool call as it happens."""
        return await self._tracked(self._run, instruction, sandbox_id, job_id, on_step, on_model=on_model)

    async def run_prompt(self, prompt: str, on_step, *, on_model=None) -> str:
        """Run a task with its own prompt and no photo-specific reminder."""
        def observe(notification) -> None:
            if notification.method == "session.event":
                event = notification.payload.get("event") or {}
                if event.get("type") in ("tool/call", "tool/result"):
                    on_step(event)

        def run() -> str:
            return self.session.run(model_prompt(self.settings, prompt), on_notification=observe).final_response

        return await self._tracked(run, on_model=on_model)

    async def close(self) -> None:
        """Ends the runtime process. Safe while a run is under way: that run then raises."""
        harness, self.harness = self.harness, None
        if harness is not None:
            try:
                await asyncio.to_thread(harness.close)
            except Exception:
                pass
        if self._model_proxy:
            self._model_proxy.sessions.pop(self._model_session, None)
        self._thread.shutdown(wait=False)
        self._patch.unlink(missing_ok=True)


if TYPE_CHECKING:
    from .pi_runtime import PiRuntime
    AgentRuntime = Runtime | PiRuntime
