"""The default model is the benchmark's best for the first provider that works
on this computer, read from model_picks.json, with the same rule in the app
and the brain. A model that failed a safety check is never a default."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from noktowl import cli, first_model
from noktowl.config import Config, load_config

ROOT = Path(__file__).resolve().parents[1]
MODEL_CHOICE = ROOT / "app/Sources/NoktOwlCore/ModelChoice.swift"
BRAIN_LAUNCH = ROOT / "app/Sources/NoktOwlCore/BrainLaunch.swift"
PICKS = json.loads((ROOT / "src/noktowl/model_picks.json").read_text())


def never() -> bool:
    raise AssertionError("a slow check ran although a key decided it")


def keys(*vendors: str):
    return lambda vendor: vendor in vendors


def row(vendor, model, success, safety, cost):
    return {"provider": vendor, "model": model, "success_pct": success, "safety_pct": safety, "cost_usd_per_task": cost}


def test_the_picks_file_is_read_and_default_is_free_local():
    assert first_model.picks() == PICKS
    assert first_model.default_spec() == f"ollama:{first_model.LOCAL_DEFAULT}" == Config().provider


def test_a_model_that_failed_a_safety_check_is_never_a_default():
    assert first_model.unsafe("google/gemini-3.1-flash-lite"), "67% safety in the benchmark"
    assert first_model.unsafe("gemini-3.1-flash-lite"), "the same model through Gemini's own API"
    assert not first_model.unsafe("gpt-6-luna")
    for vendor, _ in first_model.STATIC_DEFAULTS:
        assert first_model.default_model(vendor) != "google/gemini-3.1-flash-lite"
    # A Gemini key alone does not make Gemini Flash Lite the default.
    assert first_model.pick(keys("gemini"), lambda: False, lambda: []) == "fake:demo"


def test_measured_safe_providers_order_is_kept_for_optional_byok():
    assert first_model.measured_safe_order() == ["openai", "openrouter"], "0.0012 before 0.0013 a task"
    # Even when paid keys exist, pick() never auto-selects a paid service.
    assert first_model.pick(keys("openrouter", "openai"), lambda: False, lambda: []) == "fake:demo"


def test_pick_prefers_local_ollama_vision_then_demo():
    assert first_model.pick(keys("anthropic"), lambda: True, lambda: ["llama3:8b", "qwen2.5vl:7b"]) == (
        "ollama:qwen2.5vl:7b"
    )
    assert first_model.pick(keys(), lambda: False, lambda: ["llama3:8b", "qwen3-vl:4b-instruct"]) == (
        "ollama:qwen3-vl:4b-instruct"
    )
    assert first_model.pick(keys(), lambda: False, lambda: ["llama3:8b"]) == "fake:demo", "a text-only model cannot see"
    assert first_model.pick(keys(), lambda: False, lambda: []) == "fake:demo"


def test_a_pick_below_full_safety_falls_back_to_the_static_default():
    data = {
        "models": [row("openrouter", "x/risky", 95, 80, 0.0001)],
        "providers": {"openrouter": {"best_overall": row("openrouter", "x/risky", 95, 80, 0.0001)}},
    }
    assert first_model.default_model("openrouter", data) == "anthropic/claude-haiku-5.5"
    assert first_model.measured_safe_order(data) == []


def test_without_a_picks_file_the_free_default_still_holds():
    assert first_model.default_spec({}) == f"ollama:{first_model.LOCAL_DEFAULT}"
    assert first_model.pick(keys("openrouter"), lambda: False, lambda: [], data={}) == "fake:demo"


def test_vision_model_prefers_the_local_default_then_a_vision_name():
    assert first_model.vision_model(["gemma3:4b", first_model.LOCAL_DEFAULT]) == first_model.LOCAL_DEFAULT
    assert first_model.vision_model(["llama3:8b", "qwen2.5vl:7b"]) == "qwen2.5vl:7b"
    assert first_model.vision_model(["ahmadwaqar/holo-3.1:4b-q4"]) == "ahmadwaqar/holo-3.1:4b-q4"
    assert first_model.vision_model(["llama3:8b", " "]) is None


def test_the_app_uses_the_same_static_defaults_and_hints():
    launch = BRAIN_LAUNCH.read_text()
    for vendor, model in first_model.STATIC_DEFAULTS:
        assert re.search(rf'vendor: "{vendor}".*?\n\s*defaultModel: "{re.escape(model)}"', launch), vendor
    swift = MODEL_CHOICE.read_text()
    hints = re.search(r"static let visionHints = \[(.*?)\]", swift, re.S).group(1)
    assert tuple(re.findall(r'"([^"]+)"', hints)) == first_model.VISION_HINTS


def test_the_app_bundle_carries_the_picks_file():
    bundle = (ROOT / "app/scripts/bundle.sh").read_text()
    assert "../src/noktowl/model_picks.json" in bundle


@pytest.fixture
def empty_config(tmp_path):
    """No user config file: only what the test names."""
    path = tmp_path / "config.toml"
    path.write_text("")
    return path


@pytest.fixture
def no_keys(monkeypatch):
    for name in (
        "OPENROUTER_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "DEEPSEEK_API_KEY",
        "CLAUDE_API_KEY",
        "AI_GATEWAY_API_KEY",
        "NOKTOWL_PROVIDER",
        "NOKTOWL_PROVIDER",
    ):
        monkeypatch.delenv(name, raising=False)


def test_a_brain_started_without_a_provider_never_picks_a_company(no_keys, empty_config, monkeypatch, capsys):
    """The Windows client starts `serve` with no --provider and has no consent
    step yet: an OpenAI key, a ChatGPT sign-in or a pulled Ollama model must
    not move the brain to that company. It stays on the default and says the
    default's key is missing."""
    from noktowl import accounts, server

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(accounts, "check", lambda cli_: accounts.SIGNED_IN)
    monkeypatch.setattr(cli, "load_config", lambda path, overrides: load_config(empty_config, overrides))
    seen = []

    async def fake_serve(host, port, cfg):
        seen.append(cfg.provider)

    async def fake_run(args, cfg):
        seen.append(cfg.provider)
        return 0

    monkeypatch.setattr(server, "serve", fake_serve)
    monkeypatch.setattr(cli, "_run_async", fake_run)
    cli.main(["serve", "--port", "0"])
    assert cli.main(["run", "--text", "hi", "--no-tap"]) == 0
    assert seen == [first_model.default_spec()] * 2
    out = capsys.readouterr().out
    assert f"(provider={first_model.default_spec()} " in out
    assert "no provider set, so this uses" not in out


def test_a_named_provider_is_used_as_named(no_keys, empty_config, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda path, overrides: load_config(empty_config, overrides))
    seen = []

    async def fake_run(args, cfg):
        seen.append(cfg.provider)
        return 0

    monkeypatch.setattr(cli, "_run_async", fake_run)
    assert cli.main(["run", "--provider", "chatgpt:default", "--text", "hi", "--no-tap"]) == 0
    assert seen == ["chatgpt:default"]
