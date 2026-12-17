"""Tests for the NoktOwl local loopback desktop UI server and built-in Windows voice."""

from __future__ import annotations

import sys

from starlette.testclient import TestClient

from noktowl import ui_server
from noktowl.audio import tts_win


def test_ui_server_index_and_state(monkeypatch, tmp_path):
    monkeypatch.setattr(ui_server, "user_config_path", lambda: tmp_path / "config.toml")
    monkeypatch.setattr(ui_server, "log_file_path", lambda: tmp_path / "noktowl.log")

    client = TestClient(ui_server.create_ui_app())
    r = client.get("/")
    assert r.status_code == 200
    assert "NoktOwl" in r.text
    assert "Providers" in r.text

    s = client.get("/api/state")
    assert s.status_code == 200
    data = s.json()
    assert data["provider"].startswith("ollama:")
    assert data["decider"] == "local"
    assert data["stt"] == "parakeet:v3"
    assert data["first_run"] is True
    assert len(data["catalog"]["presets"]) >= 7
    assert len(data["catalog"]["local_vision_models"]) >= 4


def test_ui_save_settings_and_custom_provider_never_writes_key_to_toml(monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.toml"
    monkeypatch.setattr(ui_server, "user_config_path", lambda: cfg_path)
    monkeypatch.setattr(ui_server, "log_file_path", lambda: tmp_path / "noktowl.log")

    saved_secrets: dict[str, str] = {}
    monkeypatch.setattr(ui_server.credentials, "is_supported", lambda: True)
    monkeypatch.setattr(ui_server.credentials, "set_secret", lambda k, v: saved_secrets.__setitem__(k, v))
    monkeypatch.setattr(ui_server.credentials, "has_secret", lambda k: k in saved_secrets)
    monkeypatch.setattr(ui_server.credentials, "get_secret", lambda k: saved_secrets.get(k))
    monkeypatch.setattr(ui_server.credentials, "delete_secret", lambda k: bool(saved_secrets.pop(k, None)))

    client = TestClient(ui_server.create_ui_app())
    r = client.post(
        "/api/providers",
        json={
            "name": "my-free-api",
            "base_url": "https://api.example.com/v1",
            "model": "vision-model-1",
            "api_key": "sk-secret-never-on-disk",
        },
    )
    assert r.status_code == 200
    assert saved_secrets["provider:my-free-api"] == "sk-secret-never-on-disk"
    raw_toml = cfg_path.read_text(encoding="utf-8")
    assert "sk-secret-never-on-disk" not in raw_toml
    assert "https://api.example.com/v1" in raw_toml

    r2 = client.post("/api/settings", json={"ptt_hotkey": "Alt+Space", "speak_replies": True})
    assert r2.status_code == 200
    assert r2.json()["state"]["ptt_hotkey"] == "Alt+Space"
    assert r2.json()["state"]["speak_replies"] is True

    r3 = client.post("/api/providers/delete", json={"name": "my-free-api"})
    assert r3.status_code == 200
    assert "provider:my-free-api" not in saved_secrets


def test_windows_tts_supported_flag():
    assert tts_win.is_supported() == (sys.platform == "win32")
