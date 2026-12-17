"""Provider presets, local vision guide, custom OpenAI-compatible registry,
connection/vision testing, and rate-limit fallback with user consent.

Inspired by FreeLLMAPI (curated zero-cost tiers with explicit limits and
fallback) and OpenCode (clean custom OpenAI-compatible provider definitions).
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image

from ..config import Config, check_base_url, split_spec
from .base import Frame, Message, ProviderError
from .openai_compatible import OpenAICompatibleProvider

FREE_PLAN_LABEL = "free plan, limits apply"
LOCAL_LABEL = "free, runs on your PC"
BYOK_LABEL = "bring your own key (paid)"


@dataclass(frozen=True)
class LocalVisionModel:
    """A local model that can read screenshots, with memory requirements."""

    model_id: str
    display_name: str
    runtime: str  # "ollama" | "lmstudio"
    ram_gb: int
    vram_gb: int
    notes: str


LOCAL_VISION_MODELS: tuple[LocalVisionModel, ...] = (
    LocalVisionModel(
        model_id="qwen2.5vl:3b",
        display_name="Qwen 2.5 VL 3B",
        runtime="ollama",
        ram_gb=4,
        vram_gb=3,
        notes="Lightweight; runs on most laptops with 8 GB system RAM.",
    ),
    LocalVisionModel(
        model_id="qwen2.5vl:7b",
        display_name="Qwen 2.5 VL 7B (Recommended)",
        runtime="ollama",
        ram_gb=8,
        vram_gb=6,
        notes="Good balance of screen reading accuracy and speed.",
    ),
    LocalVisionModel(
        model_id="gemma3:4b",
        display_name="Gemma 3 4B",
        runtime="ollama",
        ram_gb=5,
        vram_gb=4,
        notes="Fast multimodal model for quick screen tasks.",
    ),
    LocalVisionModel(
        model_id="minicpm-v:8b",
        display_name="MiniCPM-V 8B",
        runtime="ollama",
        ram_gb=8,
        vram_gb=6,
        notes="Strong at reading small UI text and labels.",
    ),
    LocalVisionModel(
        model_id="llama3.2-vision:11b",
        display_name="Llama 3.2 Vision 11B",
        runtime="ollama",
        ram_gb=12,
        vram_gb=8,
        notes="Higher accuracy; needs a 8 GB+ GPU or 16 GB RAM.",
    ),
    LocalVisionModel(
        model_id="gemma3:12b",
        display_name="Gemma 3 12B",
        runtime="ollama",
        ram_gb=12,
        vram_gb=9,
        notes="Strong reasoning and vision; needs a 10 GB+ GPU or 16 GB RAM.",
    ),
)


@dataclass(frozen=True)
class ProviderPreset:
    """Built-in provider preset shown in the Providers screen."""

    id: str
    name: str
    base_url: str
    default_model: str
    tier: str  # "local" | "free" | "paid"
    label: str
    requires_key: bool
    supports_images: bool
    notes: str
    vendor: str = "openai-compatible"


# Local defaults (always free, zero data leaves the PC).
LOCAL_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="ollama",
        name="Ollama (Local)",
        base_url="http://localhost:11434/v1",
        default_model="qwen2.5vl:7b",
        tier="local",
        label=LOCAL_LABEL,
        requires_key=False,
        supports_images=True,
        notes="Runs locally on your PC. Pull a vision model with: ollama pull qwen2.5vl:7b",
        vendor="ollama",
    ),
    ProviderPreset(
        id="lmstudio",
        name="LM Studio (Local)",
        base_url="http://localhost:1234/v1",
        default_model="qwen2.5-vl-7b-instruct",
        tier="local",
        label=LOCAL_LABEL,
        requires_key=False,
        supports_images=True,
        notes="Start the Local Server in LM Studio and load a vision-capable model.",
        vendor="lmstudio",
    ),
)

# Verified free-tier cloud presets (terms checked December 2026).
# Mistral is intentionally excluded because it removed ongoing free API access.
FREE_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="gemini-free",
        name="Google Gemini (AI Studio)",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        tier="free",
        label=FREE_PLAN_LABEL,
        requires_key=True,
        supports_images=True,
        notes="No credit card required. Google may use free-tier inputs to improve products.",
    ),
    ProviderPreset(
        id="openrouter-free",
        name="OpenRouter Free",
        base_url="https://openrouter.ai/api/v1",
        default_model="openrouter/free",
        tier="free",
        label=FREE_PLAN_LABEL,
        requires_key=True,
        supports_images=True,
        notes="Routes to available :free models (~20 req/min, ~50 req/day on free accounts).",
    ),
    ProviderPreset(
        id="groq-free",
        name="Groq",
        base_url="https://api.groq.com/openai/v1",
        default_model="meta-llama/llama-4-scout-17b-16e-instruct",
        tier="free",
        label=FREE_PLAN_LABEL,
        requires_key=True,
        supports_images=True,
        notes="Free tier with daily request/token caps; check Groq console for active vision models.",
    ),
)

# Optional paid / bring-your-own-key providers.
BYOK_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        tier="paid",
        label=BYOK_LABEL,
        requires_key=True,
        supports_images=True,
        notes="Optional paid API. Requires your own OpenAI API key.",
        vendor="openai",
    ),
    ProviderPreset(
        id="anthropic",
        name="Anthropic Claude",
        base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-4-5",
        tier="paid",
        label=BYOK_LABEL,
        requires_key=True,
        supports_images=True,
        notes="Optional paid API. Requires your own Anthropic API key.",
        vendor="anthropic",
    ),
    ProviderPreset(
        id="openrouter",
        name="OpenRouter (Paid Models)",
        base_url="https://openrouter.ai/api/v1",
        default_model="anthropic/claude-sonnet-4-5",
        tier="paid",
        label=BYOK_LABEL,
        requires_key=True,
        supports_images=True,
        notes="Optional paid API for accessing any model on OpenRouter.",
        vendor="openrouter",
    ),
    ProviderPreset(
        id="deepseek",
        name="DeepSeek",
        base_url="https://api.deepseek.com",
        default_model="deepseek-chat",
        tier="paid",
        label=BYOK_LABEL,
        requires_key=True,
        supports_images=False,
        notes="Optional paid API (check model vision support before using for screen tasks).",
        vendor="deepseek",
    ),
)

ALL_PRESETS: tuple[ProviderPreset, ...] = LOCAL_PRESETS + FREE_PRESETS + BYOK_PRESETS
PRESETS_BY_ID: dict[str, ProviderPreset] = {p.id: p for p in ALL_PRESETS}


@dataclass(frozen=True)
class CustomProviderEntry:
    """User-configured OpenAI-compatible provider (no raw API key stored here)."""

    name: str
    base_url: str
    model: str
    key_env: str = ""
    tier: str = "custom"  # "local" | "free" | "paid" | "custom"
    label: str = ""


def resolve_custom_provider(spec_rest: str, config: Config) -> OpenAICompatibleProvider:
    """Build an OpenAICompatibleProvider for `custom:<name>` or `custom:<name>:<model>`."""
    name, sep, model_override = spec_rest.partition(":")
    name = name.strip()
    if not name:
        raise ValueError("custom provider spec must be custom:<name> or custom:<name>:<model>")
    entry = config.custom_providers.get(name)
    if entry is None:
        preset = PRESETS_BY_ID.get(name)
        if preset is None:
            known = ", ".join(sorted(set(config.custom_providers) | set(PRESETS_BY_ID)))
            raise ValueError(f"unknown custom provider {name!r}; known: {known}")
        base_url = preset.base_url
        model = model_override.strip() or preset.default_model
        key_env = f"NOKTOWL_PROVIDER_{name.upper().replace('-', '_')}_API_KEY"
        cred_id = f"provider:{name}"
    else:
        base_url = str(entry.get("base_url") or "").strip().rstrip("/")
        model = model_override.strip() or str(entry.get("model") or "").strip()
        key_env = str(entry.get("key_env") or "").strip()
        cred_id = f"provider:{name}"

    if not base_url:
        raise ValueError(f"custom provider {name!r} has no base_url")
    if not model:
        raise ValueError(f"custom provider {name!r} has no model name")
    check_base_url(f"custom:{name}", base_url)

    api_key = _resolve_custom_key(cred_id, key_env, config)
    return OpenAICompatibleProvider(
        model=model,
        api_key=api_key,
        base_url=base_url,
        vendor=f"custom:{name}",
        reasoning_effort=config.reasoning_effort,
    )


def _resolve_custom_key(cred_id: str, key_env: str, config: Config) -> str | None:
    import os

    from .. import credentials

    if key_env:
        val = os.environ.get(key_env)
        if val:
            return val
    saved = credentials.get_secret(cred_id)
    if saved:
        return saved
    return config.api_key("openai-compatible")


def _synthetic_test_frame() -> Frame:
    """A tiny 16x16 synthetic JPEG image used only to test vision support.
    Never captures or sends the user's real screen."""
    img = Image.new("RGB", (16, 16), color=(30, 120, 220))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    return Frame(
        jpeg=buf.getvalue(),
        width=16,
        height=16,
        t=time.monotonic(),
    )


@dataclass
class ConnectionTestResult:
    ok: bool
    vision_ok: bool
    latency_ms: float
    message: str


async def probe_provider_connection(
    base_url: str,
    model: str,
    api_key: str | None = None,
    vendor: str = "openai-compatible",
) -> ConnectionTestResult:
    """Test connectivity and image/vision support using a tiny synthetic image."""
    clean_url = base_url.strip().rstrip("/")
    clean_model = model.strip()
    if not clean_url or not clean_model:
        return ConnectionTestResult(False, False, 0.0, "Base URL and model name are required.")
    try:
        check_base_url(vendor, clean_url)
    except ValueError as exc:
        return ConnectionTestResult(False, False, 0.0, str(exc))

    provider = OpenAICompatibleProvider(
        model=clean_model,
        api_key=api_key or None,
        base_url=clean_url,
        vendor=vendor,
    )
    frame = _synthetic_test_frame()
    t0 = time.perf_counter()
    chunks: list[str] = []
    try:
        async for tok in provider.stream(
            [Message("user", "Reply with OK and the dominant color of this test square.")],
            images=[frame],
            max_tokens=20,
        ):
            chunks.append(tok)
        elapsed = (time.perf_counter() - t0) * 1000
        reply = "".join(chunks).strip()
        if not reply:
            return ConnectionTestResult(
                ok=False,
                vision_ok=False,
                latency_ms=elapsed,
                message="Connected, but the model returned an empty reply.",
            )
        return ConnectionTestResult(
            ok=True,
            vision_ok=True,
            latency_ms=elapsed,
            message=f"Connected with vision support ({elapsed:.0f} ms): {reply[:80]}",
        )
    except ProviderError as exc:
        elapsed = (time.perf_counter() - t0) * 1000
        text = str(exc)
        low = text.lower()
        vision_rejected = any(
            hint in low
            for hint in ("image", "vision", "multimodal", "content type", "does not support", "unsupported")
        )
        if vision_rejected:
            return ConnectionTestResult(
                ok=True,
                vision_ok=False,
                latency_ms=elapsed,
                message=f"Server answered, but model '{clean_model}' does not support images: {text}",
            )
        return ConnectionTestResult(False, False, elapsed, f"Connection failed: {text}")
    except Exception as exc:
        elapsed = (time.perf_counter() - t0) * 1000
        return ConnectionTestResult(False, False, elapsed, f"Connection failed: {exc}")


def is_rate_limit_error(exc: BaseException) -> bool:
    """True when a provider error indicates a free-tier or API rate limit (HTTP 429 / quota)."""
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "http 429",
            "status 429",
            "rate limit",
            "rate_limit",
            "too many requests",
            "quota exceeded",
            "daily limit",
        )
    )


def is_paid_spec(spec: str, config: Config | None = None) -> bool:
    """True if `spec` points to a paid provider (so we never auto-switch to it)."""
    vendor, rest = split_spec(spec)
    if vendor in {"ollama", "lmstudio", "vllm", "fake"}:
        return False
    if vendor == "custom":
        name = rest.split(":", 1)[0].strip()
        if config and name in config.custom_providers:
            return str(config.custom_providers[name].get("tier", "")).lower() == "paid"
        preset = PRESETS_BY_ID.get(name)
        return preset.tier == "paid" if preset else False
    if vendor == "openrouter" and (rest == "openrouter/free" or rest.endswith(":free")):
        return False
    return vendor in {"openai", "anthropic", "openrouter", "deepseek", "vercel", "chatgpt", "codex"}


class FallbackConsentRequired(RuntimeError):
    """Raised when switching to a backup provider needs user consent first."""

    def __init__(self, primary: str, backup: str):
        self.primary = primary
        self.backup = backup
        super().__init__(
            f"Rate limit reached on {primary}. Ask the user before sending the screen to backup provider {backup}."
        )


def select_fallback(
    primary: str,
    exc: BaseException,
    config: Config,
    consented_providers: set[str] | None = None,
) -> str | None:
    """Return the backup provider spec if `exc` is a rate limit and fallback is configured.

    Never auto-switches to a paid service. Raises FallbackConsentRequired if the
    user has not yet consented to send their screen to the backup service.
    """
    backup = (config.fallback_provider or "").strip()
    if not backup or backup == primary or not is_rate_limit_error(exc):
        return None
    if is_paid_spec(backup, config):
        return None
    consented = consented_providers or set()
    if backup not in consented:
        raise FallbackConsentRequired(primary, backup)
    return backup


def catalog_summary() -> dict[str, Any]:
    """Serializable summary for UI screens (Settings / Providers / First-run)."""
    return {
        "local_vision_models": [
            {
                "model_id": m.model_id,
                "display_name": m.display_name,
                "runtime": m.runtime,
                "ram_gb": m.ram_gb,
                "vram_gb": m.vram_gb,
                "notes": m.notes,
            }
            for m in LOCAL_VISION_MODELS
        ],
        "presets": [
            {
                "id": p.id,
                "name": p.name,
                "base_url": p.base_url,
                "default_model": p.default_model,
                "tier": p.tier,
                "label": p.label,
                "requires_key": p.requires_key,
                "supports_images": p.supports_images,
                "notes": p.notes,
                "vendor": p.vendor,
            }
            for p in ALL_PRESETS
        ],
    }
