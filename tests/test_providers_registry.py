"""Tests for free-first defaults, provider registry, custom providers,
connection/vision testing, rate-limit fallback with consent, and Windows
Credential Manager wrapper."""

from __future__ import annotations

import json
import sys

import httpx
import pytest

from noktowl import credentials, first_model
from noktowl.config import Config, load_config
from noktowl.providers import get_provider
from noktowl.providers.registry import (
    ALL_PRESETS,
    BYOK_PRESETS,
    FREE_PLAN_LABEL,
    FREE_PRESETS,
    LOCAL_VISION_MODELS,
    FallbackConsentRequired,
    catalog_summary,
    is_paid_spec,
    is_rate_limit_error,
    probe_provider_connection,
    select_fallback,
)


def test_defaults_are_free_and_local():
    cfg = Config()
    assert cfg.provider.startswith("ollama:")
    assert cfg.decider == "local"
    assert cfg.stt == "parakeet:v3"
    assert not is_paid_spec(cfg.provider, cfg)


def test_first_model_never_auto_picks_paid():
    assert first_model.default_spec().startswith("ollama:")
    # Even when paid keys exist, pick() prefers Ollama or falls back to fake:demo.
    picked = first_model.pick(
        has_key=lambda v: True,
        chatgpt_signed_in=lambda: True,
        ollama_models=lambda: ["qwen2.5vl:7b"],
    )
    assert picked == "ollama:qwen2.5vl:7b"

    picked_empty = first_model.pick(
        has_key=lambda v: True,
        chatgpt_signed_in=lambda: True,
        ollama_models=lambda: [],
    )
    assert picked_empty == first_model.DEMO_SPEC


def test_free_presets_all_labeled_and_byok_kept():
    assert len(FREE_PRESETS) >= 3
    for p in FREE_PRESETS:
        assert p.label == FREE_PLAN_LABEL
        assert p.tier == "free"
    assert len(BYOK_PRESETS) >= 3
    assert len(LOCAL_VISION_MODELS) >= 4
    summary = catalog_summary()
    assert len(summary["presets"]) == len(ALL_PRESETS)
    assert all(m["ram_gb"] > 0 and m["vram_gb"] > 0 for m in summary["local_vision_models"])


def test_custom_provider_resolves_and_rejects_raw_keys_in_toml(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text('[custom_providers.myapi]\nbase_url = "https://example.com/v1"\nmodel = "m"\napi_key = "secret"\n')
    with pytest.raises(Exception, match="must not store raw API keys"):
        load_config(bad)

    good = tmp_path / "good.toml"
    good.write_text(
        '[custom_providers.myapi]\nbase_url = "https://example.com/v1"\nmodel = "vision-1"\nkey_env = "MY_API_KEY"\n'
    )
    cfg = load_config(good)
    p = get_provider("custom:myapi", cfg)
    assert p.base_url == "https://example.com/v1"
    assert p.model == "vision-1"

    p_override = get_provider("custom:myapi:vision-2", cfg)
    assert p_override.model == "vision-2"


def test_fallback_asks_consent_and_never_switches_to_paid():
    cfg = Config(provider="custom:openrouter-free", fallback_provider="custom:gemini-free")
    err_429 = RuntimeError("HTTP 429 Too Many Requests")
    assert is_rate_limit_error(err_429)

    with pytest.raises(FallbackConsentRequired) as info:
        select_fallback(cfg.provider, err_429, cfg, consented_providers=set())
    assert info.value.backup == "custom:gemini-free"

    chosen = select_fallback(cfg.provider, err_429, cfg, consented_providers={"custom:gemini-free"})
    assert chosen == "custom:gemini-free"

    # Never auto-switch to a paid backup
    cfg_paid = Config(provider="custom:openrouter-free", fallback_provider="openai:gpt-4o-mini")
    assert select_fallback(cfg_paid.provider, err_429, cfg_paid, consented_providers={"openai:gpt-4o-mini"}) is None


@pytest.mark.anyio
async def test_connection_test_checks_vision(monkeypatch):
    from noktowl.providers import _http

    def fake_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        # Verify an image_url part was sent
        content = body["messages"][0]["content"]
        assert any(part.get("type") == "image_url" for part in content)
        sse = 'data: {"choices":[{"delta":{"content":"OK blue"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(fake_handler)
    client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(_http, "client", lambda _url: client)

    res = await probe_provider_connection("https://api.example.com/v1", "vision-test", api_key="k")
    await client.aclose()
    assert res.ok is True
    assert res.vision_ok is True
    assert "OK blue" in res.message


def test_windows_credential_manager_roundtrip():
    if sys.platform != "win32":
        assert not credentials.is_supported()
        assert credentials.get_secret("test-key") is None
        return
    test_id = "noktowl-unit-test-temp-key"
    try:
        credentials.set_secret(test_id, "super-secret-value-123")
        assert credentials.has_secret(test_id)
        assert credentials.get_secret(test_id) == "super-secret-value-123"
    finally:
        credentials.delete_secret(test_id)
    assert credentials.get_secret(test_id) is None
