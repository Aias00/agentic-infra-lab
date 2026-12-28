"""Settings, all from the environment. Keys are read here and never logged."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def _key(name: str) -> str:
    """An MCP key: the gateway's Secret holds JSON objects {"key": ..., "metadata": ...}."""
    raw = os.environ.get(name, "")
    try:
        return json.loads(raw)["key"]
    except (ValueError, KeyError, TypeError):
        return raw


@dataclass(frozen=True)
class Theme:
    id: str
    label: str
    instruction: str
    detail: str = ""


# One rule for every theme: the people stay themselves, the world around them changes.
# `instruction` is what the agent is given and writes its prompt from: short, because
# every word it writes takes time on stage. `detail` is what the application adds to the
# agent's prompt for this theme, and imaging.KEEP_PEOPLE is added to every prompt: what
# must not change does not depend on the small model's wording. The page shows both parts.
# The first theme is the one the page starts with (owner, 2026-12-01: the Moon, then wool
# felt, warm because the talk is in winter, and a cartoon).
THEMES = (
    # In their own clothes, a helmet under the arm: asking for spacesuits made the image
    # model redraw the people, and fewer of them came out as themselves (apps/demo/README.md).
    Theme("space", "On the Moon", "put everyone on the Moon, helmets off",
          "Leave every person exactly where they stand and change only what is around them: the floor becomes grey "
          "lunar ground and the walls become black sky with the Earth above the horizon. Every single person, in every "
          "row, holds a white space helmet under one arm; every head is bare."),
    # The two style themes redraw everybody, which is where a large group lost people in the
    # back rows: so each says one figure for each person, same place and order, row by row,
    # and what tells one person from the next (clothing colours, hair, glasses).
    Theme("felt", "Wool felt", "remake the photo as a cute needle-felted wool scene, warm and cosy",
          "Every person in the photo becomes one small needle-felted wool figure in the same place and the same "
          "order, row by row, the back rows and the edges included, in the same pose: the same clothing colours, the "
          "same hair colour and hairstyle, glasses and beards kept, so that each one can be told apart. The room "
          "becomes soft felt and knitted wool in warm winter light, cosy, like a handmade stop-motion set."),
    Theme("cartoon", "Cartoon", "redraw the photo as a cheerful cartoon",
          "Every person in the photo becomes one cartoon character in the same place and the same order, row by "
          "row, the back rows and the edges included, in the same pose: the same clothing colours, the same hair "
          "colour and hairstyle, glasses and beards kept, so that each one can be told apart. Clean outlines and "
          "flat bright colours; the same room behind them, drawn the same way."),
)


# What the page says the limit on the burst's route is. The page has this sentence in both
# languages; another value (AIL_TAP_LIMIT) is shown as it was set.
TAP_LIMIT = "20 requests a second, burst 20"


@dataclass(frozen=True)
class Settings:
    gateway_url: str = os.environ.get("AIL_GATEWAY_URL", "http://inference-gateway.inference.svc.cluster.local")
    model: str = os.environ.get("AIL_MODEL", "qwen3-4b")
    harness: str = field(default_factory=lambda: os.environ.get("AIL_HARNESS", "deepseek"))
    model_gateway: str = field(default_factory=lambda: os.environ.get("AIL_MODEL_GATEWAY", "agentgateway"))
    mcp_agent_key: str = field(default_factory=lambda: _key("AIL_MCP_KEY_AGENT"), repr=False)
    mcp_operator_key: str = field(default_factory=lambda: _key("AIL_MCP_KEY_OPERATOR"), repr=False)
    sandbox_backend: str = field(default_factory=lambda: os.environ.get("AIL_SANDBOX_BACKEND", "opensandbox"))
    kueue_queue: str = field(default_factory=lambda: os.environ.get("AIL_KUEUE_QUEUE", ""))
    kueue_wait_seconds: int = field(default_factory=lambda: int(os.environ.get("AIL_KUEUE_WAIT_SECONDS") or 600))
    sandbox_domain: str = os.environ.get("AIL_OPENSANDBOX_DOMAIN", "opensandbox-server.opensandbox-system.svc.cluster.local")
    sandbox_api_key: str = field(default_factory=lambda: os.environ.get("AIL_OPENSANDBOX_API_KEY", ""), repr=False)
    sandbox_image: str = os.environ.get("AIL_SANDBOX_IMAGE", "docker.io/library/ail-demo:dev")
    # Host of the gateway's egress listener; resolved to an address, because sandboxes have no DNS.
    egress_host: str = os.environ.get("AIL_EGRESS_HOST", "inference-gateway.inference.svc.cluster.local")
    # Empty: Azure when its three settings are present, else Alibaba Model Studio when its
    # key is, else the stub (imaging.resolve_kind).
    image_backend: str = os.environ.get("AIL_IMAGE_BACKEND", "")
    # Azure (the provider since 2026-11-29): the resource's endpoint, the name of the image
    # deployment on it, and the resource's key.
    azure_endpoint: str = os.environ.get("AZURE_IMAGE_ENDPOINT", "").rstrip("/")
    azure_deployment: str = os.environ.get("AZURE_IMAGE_DEPLOYMENT", "")
    azure_key: str = field(default_factory=lambda: os.environ.get("AZURE_IMAGE_KEY", ""), repr=False)
    azure_quality: str = os.environ.get("AIL_AZURE_IMAGE_QUALITY") or "low"
    # How many identical requests one edit sends to Azure at once; the first that comes back
    # as a picture is used and the others are dropped. Each one is billed. 1: no race.
    azure_race: int = field(default_factory=lambda: max(1, min(int(os.environ.get("AIL_AZURE_RACE") or 1), 6)))
    # on: when Azure refuses a picture or fails and a Model Studio key is present, Model
    # Studio edits it instead (billed to that key), and the screen says so.
    image_fallback: bool = (os.environ.get("AIL_IMAGE_FALLBACK") or "on") == "on"
    zhipu_vision_model: str = os.environ.get("AIL_ZHIPU_VISION_MODEL") or "glm-4.6v-flash"
    image_api_key: str = field(default_factory=lambda: os.environ.get("IMAGE_API_KEY", ""), repr=False)
    image_model: str = os.environ.get("AIL_IMAGE_MODEL", "")
    image_base_url: str = os.environ.get("AIL_IMAGE_BASE_URL", "")
    # Local uses the private network entry. An explicitly configured token enables the optional presenter gate.
    presenter_token: str = field(default_factory=lambda: os.environ.get("AIL_PRESENTER_TOKEN", ""),
                                 repr=False)
    prometheus_url: str = os.environ.get(
        "AIL_PROMETHEUS_URL", "http://monitoring-kube-prometheus-prometheus.monitoring.svc.cluster.local:9090").rstrip("/")
    # Set only when tracing is on (the optional ConfigMap `tracing-env`): where to read traces and send spans.
    jaeger_url: str = os.environ.get("AIL_JAEGER_URL", "").rstrip("/")
    otlp_url: str = os.environ.get("AIL_OTLP_URL", "").rstrip("/")
    tap_limit: str = os.environ.get("AIL_TAP_LIMIT", TAP_LIMIT)
    drill_target: str = os.environ.get("AIL_DRILL_TARGET", "http://photo-drop.example.invalid/upload")
    data_dir: Path = Path(os.environ.get("AIL_DATA_DIR", "/data"))
    max_concurrent_jobs: int = int(os.environ.get("AIL_MAX_CONCURRENT_JOBS", "1"))
    max_queue_length: int = int(os.environ.get("AIL_MAX_QUEUE_LENGTH", "30"))
    max_upload_bytes: int = int(os.environ.get("AIL_MAX_UPLOAD_BYTES", str(8 * 1024 * 1024)))
    # on: the next job's sandbox and harness runtime are started ahead, one of each per job slot.
    warm: bool = (os.environ.get("AIL_WARM") or "on") == "on"
    # Output size asked of the image provider, in pixels in total (the photo's shape is kept).
    image_pixels: int = int(os.environ.get("AIL_IMAGE_PIXELS") or 400_000)
    agent_timeout_seconds: float = float(os.environ.get("AIL_AGENT_TIMEOUT_SECONDS", "180"))
    themes: tuple[Theme, ...] = THEMES

    def __post_init__(self) -> None:
        if self.harness not in ("deepseek", "pi"):
            raise ValueError("AIL_HARNESS must be deepseek or pi")
        if self.model_gateway not in ("agentgateway", "hiroute"):
            raise ValueError("AIL_MODEL_GATEWAY must be agentgateway or hiroute")
        if self.sandbox_backend not in ("opensandbox", "agent-sandbox"):
            raise ValueError("AIL_SANDBOX_BACKEND must be opensandbox or agent-sandbox")
        if self.kueue_queue:
            if self.sandbox_backend != "agent-sandbox":
                raise ValueError("AIL_KUEUE_QUEUE requires the agent-sandbox backend")
            if not 1 <= self.kueue_wait_seconds <= 3600:
                raise ValueError("AIL_KUEUE_WAIT_SECONDS must be between 1 and 3600")
            # A sandbox allocated ahead of a job would reserve quota while idle.
            object.__setattr__(self, "warm", False)

    @property
    def local_model(self) -> bool:
        return self.model_gateway == "agentgateway" and self.model == "qwen3-4b"

    @property
    def has_azure(self) -> bool:
        return bool(self.azure_endpoint and self.azure_deployment and self.azure_key)

    def theme(self, theme_id: str) -> Theme | None:
        return next((t for t in self.themes if t.id == theme_id), None)
