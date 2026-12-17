"""Local loopback desktop UI server for NoktOwl (Windows, Linux, macOS).

Serves a self-contained offline desktop interface on 127.0.0.1 with:
- Compact Command Window (typed commands, offline demo, push-to-talk, 4 modes, monitor picker)
- Providers screen (FreeLLMAPI/OpenCode-inspired: local free defaults, curated
  free-tier presets labeled 'free plan, limits apply', optional BYOK paid
  models, custom OpenAI-compatible APIs, vision-capable Test Connection,
  backup provider with consent, Windows Credential Manager storage)
- Settings & First-Run Setup (push-to-talk hotkey, local Whisper/Parakeet STT,
  built-in Windows voice, offline local decider, safety disclosures, log viewer)

Never binds outside 127.0.0.1. API keys are never written to config files or
returned to the UI after saving; only key presence is reported.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import __version__, credentials
from .audio import local_speech, tts_win
from .capture import displays
from .config import load_config
from .providers.registry import (
    ALL_PRESETS,
    catalog_summary,
    probe_provider_connection,
)

DEFAULT_UI_HOST = "127.0.0.1"
DEFAULT_UI_PORT = 8767

OWL_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <rect x="24" y="24" width="464" height="464" rx="108" fill="#0F172A" stroke="#38BDF8" stroke-width="12" stroke-opacity="0.45"/>
  <path d="M396 86a42 42 0 1 0 38 58 34 34 0 1 1-38-58z" fill="#38BDF8" opacity="0.85"/>
  <path d="M132 184 L118 112 L188 156 Z" fill="#475569"/>
  <path d="M380 184 L394 112 L324 156 Z" fill="#475569"/>
  <path d="M136 220 C136 146 196 132 256 132 C316 132 376 146 376 220 L376 314 C376 382 324 426 256 426 C188 426 136 382 136 314 Z" fill="#334155" stroke="#64748B" stroke-width="6"/>
  <circle cx="204" cy="238" r="56" fill="#0F172A" stroke="#38BDF8" stroke-width="6"/>
  <circle cx="308" cy="238" r="56" fill="#0F172A" stroke="#38BDF8" stroke-width="6"/>
  <circle cx="204" cy="238" r="30" fill="#FBBF24"/>
  <circle cx="308" cy="238" r="30" fill="#FBBF24"/>
  <circle cx="204" cy="238" r="14" fill="#0F172A"/>
  <circle cx="308" cy="238" r="14" fill="#0F172A"/>
  <circle cx="196" cy="229" r="6" fill="#FFFFFF"/>
  <circle cx="300" cy="229" r="6" fill="#FFFFFF"/>
  <path d="M256 264 L236 296 L256 322 L276 296 Z" fill="#F59E0B"/>
</svg>"""


def user_config_path() -> Path:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "NoktOwl" / "config.toml"
    return Path.home() / ".config" / "noktowl" / "config.toml"


def log_file_path() -> Path:
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            return Path(local) / "NoktOwl" / "logs" / "noktowl.log"
    return Path.home() / ".noktowl" / "logs" / "noktowl.log"


def _load_ui_state() -> dict[str, Any]:
    path = user_config_path()
    raw: dict[str, Any] = {}
    if path.is_file():
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    cfg = load_config(path if path.is_file() else None)
    custom_out: list[dict[str, Any]] = []
    for name, table in sorted(cfg.custom_providers.items()):
        custom_out.append(
            {
                "name": name,
                "base_url": table.get("base_url", ""),
                "model": table.get("model", ""),
                "tier": table.get("tier", "custom"),
                "label": table.get("label", "custom OpenAI-compatible"),
                "has_key": credentials.has_secret(f"provider:{name}")
                or bool(table.get("key_env") and os.environ.get(str(table.get("key_env")))),
            }
        )
    mons = []
    try:
        for d in displays.list_displays():
            mons.append(
                {
                    "id": d.display_id,
                    "width": int(d.width_pt),
                    "height": int(d.height_pt),
                    "scale": d.scale,
                    "is_main": d.is_main,
                }
            )
    except Exception:
        pass
    return {
        "version": __version__,
        "platform": sys.platform,
        "first_run": not path.is_file(),
        "provider": cfg.provider,
        "fallback_provider": cfg.fallback_provider,
        "decider": cfg.decider,
        "stt": cfg.stt,
        "stt_language": cfg.stt_language,
        "display": cfg.display,
        "drive_allowed": cfg.drive_allowed,
        "confirmations": cfg.confirmations,
        "speak_replies": bool(raw.get("speak_replies", False)),
        "ptt_hotkey": str(raw.get("ptt_hotkey", "Ctrl+Shift+Space")),
        "custom_providers": custom_out,
        "presets_with_keys": {
            p.id: credentials.has_secret(p.vendor if p.vendor != "openai-compatible" else f"provider:{p.id}")
            for p in ALL_PRESETS
        },
        "monitors": mons,
        "local_stt_models": [{"spec": spec, "installed": local_speech.installed(spec)} for spec in local_speech.MODELS],
        "credential_manager": credentials.is_supported(),
        "windows_voice": tts_win.is_supported(),
        "log_path": str(log_file_path()),
        "catalog": catalog_summary(),
    }


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _save_ui_config(updates: dict[str, Any]) -> None:
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if path.is_file():
        try:
            existing = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    allowed_scalars = {
        "provider",
        "fallback_provider",
        "decider",
        "stt",
        "stt_language",
        "display",
        "drive_allowed",
        "confirmations",
        "speak_replies",
        "ptt_hotkey",
    }
    for k, v in updates.items():
        if k in allowed_scalars:
            existing[k] = v

    if "custom_providers" in updates and isinstance(updates["custom_providers"], dict):
        cp = existing.get("custom_providers")
        if not isinstance(cp, dict):
            cp = {}
        for name, entry in updates["custom_providers"].items():
            if entry is None:
                cp.pop(name, None)
            elif isinstance(entry, dict):
                clean = {ek: ev for ek, ev in entry.items() if ek not in ("api_key", "key")}
                cp[name] = clean
        existing["custom_providers"] = cp

    lines: list[str] = ["# NoktOwl user configuration (API keys are stored in OS Credential Manager, never here)"]
    for k in sorted(allowed_scalars):
        if k not in existing:
            continue
        v = existing[k]
        if isinstance(v, bool):
            lines.append(f"{k} = {'true' if v else 'false'}")
        elif isinstance(v, int):
            lines.append(f"{k} = {v}")
        elif isinstance(v, str):
            lines.append(f"{k} = {_toml_str(v)}")

    custom = existing.get("custom_providers")
    if isinstance(custom, dict):
        for pname, ptable in sorted(custom.items()):
            if not isinstance(ptable, dict):
                continue
            lines.append("")
            lines.append(f"[custom_providers.{_toml_str(pname)}]")
            for ek, ev in sorted(ptable.items()):
                if ek in ("api_key", "key"):
                    continue
                if isinstance(ev, str):
                    lines.append(f"{ek} = {_toml_str(ev)}")
                elif isinstance(ev, bool):
                    lines.append(f"{ek} = {'true' if ev else 'false'}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def _api_state(_request: Request) -> JSONResponse:
    return JSONResponse(_load_ui_state())


async def _api_save_settings(request: Request) -> JSONResponse:
    body = await request.json()
    _save_ui_config(body)
    return JSONResponse({"ok": True, "state": _load_ui_state()})


async def _api_save_provider(request: Request) -> JSONResponse:
    body = await request.json()
    name = str(body.get("name") or "").strip().lower().replace(" ", "-")
    base_url = str(body.get("base_url") or "").strip().rstrip("/")
    model = str(body.get("model") or "").strip()
    api_key = str(body.get("api_key") or "").strip()
    tier = str(body.get("tier") or "custom").strip()
    label = str(body.get("label") or "custom OpenAI-compatible").strip()
    if not name or not base_url or not model:
        return JSONResponse({"ok": False, "error": "Name, Base URL, and Model Name are required."}, status_code=400)
    if api_key:
        if credentials.is_supported():
            credentials.set_secret(f"provider:{name}", api_key)
        else:
            env_name = f"NOKTOWL_PROVIDER_{name.upper().replace('-', '_')}_API_KEY"
            return JSONResponse(
                {"ok": False, "error": f"OS Credential Manager is unavailable here; export {env_name} instead."},
                status_code=400,
            )
    _save_ui_config(
        {
            "custom_providers": {
                name: {
                    "base_url": base_url,
                    "model": model,
                    "tier": tier,
                    "label": label,
                }
            }
        }
    )
    return JSONResponse({"ok": True, "state": _load_ui_state()})


async def _api_delete_provider(request: Request) -> JSONResponse:
    body = await request.json()
    name = str(body.get("name") or "").strip().lower()
    if not name:
        return JSONResponse({"ok": False, "error": "Provider name is required."}, status_code=400)
    if credentials.is_supported():
        credentials.delete_secret(f"provider:{name}")
    _save_ui_config({"custom_providers": {name: None}})
    return JSONResponse({"ok": True, "state": _load_ui_state()})


async def _api_test_provider(request: Request) -> JSONResponse:
    body = await request.json()
    base_url = str(body.get("base_url") or "").strip()
    model = str(body.get("model") or "").strip()
    api_key = str(body.get("api_key") or "").strip()
    name = str(body.get("name") or "").strip().lower()
    if not api_key and name and credentials.is_supported():
        api_key = credentials.get_secret(f"provider:{name}") or ""
    res = await probe_provider_connection(base_url, model, api_key=api_key or None)
    return JSONResponse(
        {
            "ok": res.ok,
            "vision_ok": res.vision_ok,
            "latency_ms": round(res.latency_ms, 1),
            "message": res.message,
        }
    )


async def _api_run_command(request: Request) -> JSONResponse:
    """Execute a typed command through the NoktOwl brain in the requested mode."""
    body = await request.json()
    text = str(body.get("text") or "").strip()
    mode = str(body.get("mode") or "dry-run").strip().lower()
    demo = bool(body.get("demo", False))
    if not text:
        return JSONResponse({"ok": False, "error": "Please enter a command."}, status_code=400)
    if mode not in {"dry-run", "background", "drive", "guide"}:
        return JSONResponse({"ok": False, "error": f"Unknown mode: {mode}"}, status_code=400)

    cfg = load_config(user_config_path() if user_config_path().is_file() else None)
    if mode == "drive" and not cfg.drive_allowed:
        return JSONResponse(
            {"ok": False, "error": "Drive mode is off. Turn on 'Allow Drive mode' in Settings first."},
            status_code=403,
        )

    provider = "fake:demo" if demo else cfg.provider
    args = [
        sys.executable,
        "-m",
        "noktowl.cli",
        "run",
        "--text",
        text,
        "--provider",
        provider,
        "--decider",
        cfg.decider,
    ]
    if mode == "drive" and not demo:
        args.extend(["--live", "--yes-live"])
    else:
        args.append("--dry-run")

    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
    out_text = stdout.decode("utf-8", errors="replace")
    err_text = stderr.decode("utf-8", errors="replace")
    ok = proc.returncode == 0
    if ok and _load_ui_state().get("speak_replies"):
        for line in out_text.splitlines():
            if "say:" in line:
                tts_win.speak(line.split("say:", 1)[1].strip().strip('"'))
                break
    return JSONResponse({"ok": ok, "returncode": proc.returncode, "output": out_text, "error": err_text})


async def _api_speak_test(request: Request) -> JSONResponse:
    body = await request.json()
    text = str(body.get("text") or "NoktOwl is ready using the built-in Windows voice.")
    started = tts_win.speak(text)
    return JSONResponse({"ok": started})


async def _api_logs(_request: Request) -> JSONResponse:
    p = log_file_path()
    if not p.is_file():
        return JSONResponse({"path": str(p), "content": "(No log entries yet.)"})
    text = p.read_text(encoding="utf-8", errors="replace")
    return JSONResponse({"path": str(p), "content": text[-12000:]})


async def _icon_svg(_request: Request) -> Response:
    return Response(content=OWL_SVG, media_type="image/svg+xml")


UI_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NoktOwl</title>
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<style>
  :root {
    --bg:#0b1120; --surface:#111827; --card:#172033; --border:#26334d;
    --muted:#94a3b8; --text:#f8fafc; --accent:#38bdf8; --accent2:#0ea5e9;
    --gold:#fbbf24; --danger:#ef4444; --ok:#22c55e;
  }
  * { box-sizing:border-box; font-family:"Segoe UI Variable","Segoe UI",system-ui,sans-serif; }
  html, body { height:100%; margin:0; background:var(--bg); color:var(--text); font-size:13.5px; }
  body { display:flex; flex-direction:column; }
  header {
    display:flex; align-items:center; justify-content:space-between;
    padding:10px 16px; background:var(--surface); border-bottom:1px solid var(--border);
  }
  .brand { display:flex; align-items:center; gap:10px; font-weight:700; font-size:15px; letter-spacing:0.2px; }
  .brand img { width:26px; height:26px; border-radius:6px; }
  .pill { font-size:11px; padding:3px 9px; border-radius:999px; font-weight:600; }
  .pill.free { background:#14532d; color:#bbf7d0; }
  .pill.paid { background:#451a03; color:#fde68a; }
  .pill.info { background:#0c4a6e; color:#bae6fd; }
  nav { display:flex; gap:4px; }
  nav button {
    background:transparent; color:var(--muted); border:1px solid transparent;
    padding:6px 12px; border-radius:8px; cursor:pointer; font-weight:500;
  }
  nav button:hover { color:var(--text); background:#1e293b; }
  nav button.active { background:var(--card); color:var(--text); border-color:var(--border); }
  main { flex:1; overflow:auto; padding:14px 16px; max-width:900px; width:100%; margin:0 auto; }
  .panel { display:none; }
  .panel.active { display:flex; flex-direction:column; gap:12px; height:100%; }
  .card {
    background:var(--card); border:1px solid var(--border); border-radius:12px; padding:14px 16px;
  }
  .status-grid { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; }
  .stat { background:var(--surface); border:1px solid var(--border); border-radius:10px; padding:9px 11px; }
  .stat .k { font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:0.4px; }
  .stat .v { font-size:12.5px; font-weight:600; margin-top:3px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  h2 { margin:0 0 10px 0; font-size:14px; font-weight:600; }
  .row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom:8px; }
  input, select {
    background:var(--bg); color:var(--text); border:1px solid #334155;
    border-radius:8px; padding:8px 10px; font-size:13px;
  }
  input:focus, select:focus { outline:none; border-color:var(--accent); }
  input[type="text"], input[type="password"], input[type="url"], select { flex:1; min-width:160px; }
  button.primary {
    background:linear-gradient(135deg,var(--accent),var(--accent2)); color:#082f49;
    border:none; border-radius:8px; padding:8px 16px; font-weight:700; cursor:pointer;
  }
  button.primary:hover { filter:brightness(1.08); }
  button.secondary {
    background:#1e293b; color:var(--text); border:1px solid #334155;
    border-radius:8px; padding:7px 12px; cursor:pointer; font-weight:500;
  }
  button.secondary:hover { background:#273549; }
  .modes { display:flex; gap:6px; flex-wrap:wrap; }
  .modes button {
    background:var(--surface); color:var(--muted); border:1px solid var(--border);
    border-radius:8px; padding:6px 12px; cursor:pointer; font-weight:500;
  }
  .modes button.active { border-color:var(--accent); color:var(--text); background:#0c4a6e; }
  pre {
    background:#050914; border:1px solid #1e293b; border-radius:10px; padding:12px;
    overflow:auto; flex:1; min-height:170px; max-height:290px; font-size:12px;
    line-height:1.45; white-space:pre-wrap; margin:8px 0 0 0; color:#cbd5e1;
  }
  .hint { color:var(--muted); font-size:12px; line-height:1.4; }
  .quick-bar { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-top:8px; }
  table { width:100%; border-collapse:collapse; font-size:12px; }
  th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--border); }
  th { color:var(--muted); font-weight:600; }
  .status-ok { color:var(--ok); }
  .status-err { color:#fca5a5; }
  footer {
    padding:7px 16px; background:var(--surface); border-top:1px solid var(--border);
    display:flex; justify-content:space-between; font-size:11.5px; color:var(--muted);
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <img src="/icon.svg" alt="NoktOwl">
    <span>NoktOwl</span>
    <span class="pill free">100% Free &amp; Local First</span>
  </div>
  <nav>
    <button class="active" onclick="showTab('cmd', this)">Command</button>
    <button onclick="showTab('providers', this)">Providers</button>
    <button onclick="showTab('settings', this)">Settings</button>
    <button onclick="showTab('logs', this)">Logs</button>
  </nav>
</header>

<main>
  <section id="tab-cmd" class="panel active">
    <div class="status-grid">
      <div class="stat"><div class="k">Active Model</div><div class="v" id="st-model">Connecting...</div></div>
      <div class="stat"><div class="k">Safety Decider</div><div class="v" id="st-decider">local (offline)</div></div>
      <div class="stat"><div class="k">Voice Input</div><div class="v" id="st-stt">parakeet:v3</div></div>
      <div class="stat"><div class="k">Push-to-Talk</div><div class="v" id="st-hotkey">Ctrl+Shift+Space</div></div>
    </div>

    <div class="card" style="flex:1; display:flex; flex-direction:column;">
      <div class="row" style="justify-content:space-between; margin-bottom:10px;">
        <div class="modes">
          <button class="active" data-mode="dry-run" onclick="setMode('dry-run', this)">Dry-run (Safe)</button>
          <button data-mode="background" onclick="setMode('background', this)">Background</button>
          <button data-mode="drive" onclick="setMode('drive', this)">Drive</button>
          <button data-mode="guide" onclick="setMode('guide', this)">Guide</button>
        </div>
        <button class="secondary" onclick="runDemo()">Try Offline Demo</button>
      </div>
      <div id="mode-note" class="hint">Dry-run plans actions on your screen and clicks nothing. Press Esc twice at any time to stop everything.</div>

      <div class="row" style="margin-top:10px;">
        <input id="cmd-input" type="text" placeholder="Tell NoktOwl what to do (e.g. 'scroll down', 'open notepad', 'search for weather')..." onkeydown="if(event.key==='Enter') runCmd(false)">
        <button class="primary" onclick="runCmd(false)">Run</button>
      </div>

      <div class="quick-bar">
        <span class="hint">Quick start:</span>
        <button class="secondary" onclick="showTab('providers', document.querySelectorAll('nav button')[1])">Configure Ollama / Free API</button>
        <button class="secondary" onclick="showTab('settings', document.querySelectorAll('nav button')[2])">Voice &amp; Hotkey</button>
      </div>

      <pre id="cmd-output">NoktOwl is ready.
• Click "Try Offline Demo" to test screen capture &amp; planning with zero setup.
• Or install Ollama (ollama pull qwen2.5vl:7b) / pick a Free Plan preset in Providers.
• Press Esc twice at any time to stop everything.</pre>
    </div>
  </section>

  <section id="tab-providers" class="panel">
    <div class="card">
      <h2>Active &amp; Backup Provider</h2>
      <div class="row">
        <label style="min-width:130px;">Primary Model</label>
        <input id="set-provider" type="text" placeholder="ollama:qwen2.5vl:7b">
      </div>
      <div class="row">
        <label style="min-width:130px;">Backup (on limit)</label>
        <input id="set-fallback" type="text" placeholder="Optional: custom:gemini-free">
      </div>
      <div class="hint">NoktOwl defaults to free local models and never auto-switches to a paid service. Before sending your screen to a backup service, NoktOwl always asks for consent.</div>
      <div class="row" style="margin-top:10px;">
        <button class="primary" onclick="saveProviderSelection()">Save Active / Backup</button>
        <span id="provider-save-msg" class="hint"></span>
      </div>
    </div>

    <div class="card">
      <h2>Add Custom OpenAI-Compatible API</h2>
      <div class="row">
        <input id="cp-name" type="text" placeholder="Name (e.g. my-api)">
        <input id="cp-url" type="url" placeholder="Base URL (https://.../v1)">
      </div>
      <div class="row">
        <input id="cp-model" type="text" placeholder="Model name (must support images)">
        <input id="cp-key" type="password" placeholder="API Key (optional; saved in Windows Credential Manager)">
      </div>
      <div class="row">
        <button class="secondary" onclick="testCustomProvider()">Test Connection &amp; Vision</button>
        <button class="primary" onclick="saveCustomProvider()">Save Provider</button>
      </div>
      <div id="cp-test-result" class="hint"></div>
    </div>

    <div class="card">
      <h2>Built-in Presets (Local Free, Free Plan &amp; Optional BYOK)</h2>
      <table id="presets-table"><thead><tr><th>Provider</th><th>Plan</th><th>Model</th><th>Notes</th><th></th></tr></thead><tbody></tbody></table>
    </div>

    <div class="card">
      <h2>Local Vision Models (RAM / GPU Memory Guide)</h2>
      <table id="local-models-table"><thead><tr><th>Model</th><th>RAM</th><th>GPU VRAM</th><th>Notes</th></tr></thead><tbody></tbody></table>
    </div>
  </section>

  <section id="tab-settings" class="panel">
    <div class="card">
      <h2>Voice, Hotkey, Monitor &amp; Safety</h2>
      <div class="row">
        <label style="min-width:165px;">Push-to-talk hotkey</label>
        <input id="set-hotkey" type="text" value="Ctrl+Shift+Space">
      </div>
      <div class="row">
        <label style="min-width:165px;">Speech-to-text (local)</label>
        <select id="set-stt">
          <option value="parakeet:v3">Parakeet v3 (local, recommended)</option>
          <option value="whisper:small">Whisper Small (local, 99 languages)</option>
          <option value="whisper-local">Local Whisper server (127.0.0.1)</option>
          <option value="off">Off (typed commands only)</option>
        </select>
      </div>
      <div class="row">
        <label style="min-width:165px;">Decision model</label>
        <input id="set-decider" type="text" value="local">
      </div>
      <div class="row">
        <label style="min-width:165px;">Display / Monitor</label>
        <select id="set-display"></select>
      </div>
      <div class="row">
        <label><input id="set-speak" type="checkbox"> Speak replies using built-in Windows voice</label>
        <button class="secondary" onclick="testVoice()">Test Voice</button>
      </div>
      <div class="row">
        <label><input id="set-drive" type="checkbox"> Allow Drive mode (mouse &amp; keyboard control)</label>
      </div>
      <div class="row">
        <label><input id="set-confirm" type="checkbox" checked> Ask before sending, deleting, paying, or passwords</label>
      </div>
      <div class="row">
        <button class="primary" onclick="saveSettings()">Save Settings</button>
        <span id="settings-msg" class="hint"></span>
      </div>
    </div>
  </section>

  <section id="tab-logs" class="panel">
    <div class="card" style="flex:1; display:flex; flex-direction:column;">
      <h2>Log File</h2>
      <div id="log-path" class="hint"></div>
      <div class="row" style="margin-top:8px;"><button class="secondary" onclick="loadLogs()">Refresh Logs</button></div>
      <pre id="log-content">Loading...</pre>
    </div>
  </section>
</main>

<footer>
  <span>Safety: Esc twice stops everything • Never reads password fields • Zero telemetry</span>
  <span id="foot-ver">NoktOwl</span>
</footer>

<script>
let currentMode = 'dry-run';
let appState = null;

function showTab(name, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('nav button').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  if (btn) btn.classList.add('active');
  if (name === 'logs') loadLogs();
}

function setMode(mode, btn) {
  currentMode = mode;
  document.querySelectorAll('.modes button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  const notes = {
    'dry-run': 'Dry-run plans actions on your screen and clicks nothing. Press Esc twice to stop.',
    'background': 'Background acts inside one chosen app via UI Automation. Modifier shortcuts (Ctrl+S) require Drive mode on Windows.',
    'drive': 'Drive uses your real mouse and keyboard. Move the mouse or press Esc twice to take over immediately.',
    'guide': 'Guide explains steps and highlights on screen without clicking or typing.'
  };
  document.getElementById('mode-note').textContent = notes[mode];
}

async function loadState(attempt = 0) {
  try {
    const res = await fetch('/api/state', { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    appState = await res.json();

    document.getElementById('st-model').textContent = appState.provider;
    document.getElementById('st-decider').textContent = appState.decider;
    document.getElementById('st-stt').textContent = appState.stt;
    document.getElementById('st-hotkey').textContent = appState.ptt_hotkey || 'Ctrl+Shift+Space';
    document.getElementById('foot-ver').textContent = 'NoktOwl v' + appState.version;

    document.getElementById('set-provider').value = appState.provider;
    document.getElementById('set-fallback').value = appState.fallback_provider || '';
    document.getElementById('set-hotkey').value = appState.ptt_hotkey || 'Ctrl+Shift+Space';
    document.getElementById('set-stt').value = appState.stt || 'parakeet:v3';
    document.getElementById('set-decider').value = appState.decider || 'local';
    document.getElementById('set-speak').checked = !!appState.speak_replies;
    document.getElementById('set-drive').checked = !!appState.drive_allowed;
    document.getElementById('set-confirm').checked = appState.confirmations !== false;

    const disp = document.getElementById('set-display');
    disp.innerHTML = '<option value="0">Auto (display under cursor)</option>';
    (appState.monitors || []).forEach(m => {
      const opt = document.createElement('option');
      opt.value = String(m.id);
      opt.textContent = `Display ${m.id}: ${m.width}x${m.height}${m.is_main ? ' (Primary)' : ''}`;
      disp.appendChild(opt);
    });
    disp.value = String(appState.display || 0);

    const ptbody = document.querySelector('#presets-table tbody');
    ptbody.innerHTML = '';
    (appState.catalog.presets || []).forEach(p => {
      const tr = document.createElement('tr');
      const cls = p.tier === 'paid' ? 'paid' : 'free';
      const spec = p.vendor === 'openai-compatible' ? `custom:${p.id}` : `${p.vendor}:${p.default_model}`;
      tr.innerHTML = `<td><b>${p.name}</b></td><td><span class="pill ${cls}">${p.label}</span></td><td><code>${p.default_model}</code></td><td>${p.notes}</td><td><button class="secondary" onclick="usePreset('${spec}','${p.id}','${p.base_url}','${p.default_model}')">Use</button></td>`;
      ptbody.appendChild(tr);
    });

    const ltbody = document.querySelector('#local-models-table tbody');
    ltbody.innerHTML = '';
    (appState.catalog.local_vision_models || []).forEach(m => {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td><b>${m.display_name}</b><br><code>ollama:${m.model_id}</code></td><td>${m.ram_gb} GB</td><td>${m.vram_gb} GB</td><td>${m.notes}</td>`;
      ltbody.appendChild(tr);
    });
  } catch (err) {
    if (attempt < 5) {
      setTimeout(() => loadState(attempt + 1), 600);
    } else {
      document.getElementById('st-model').textContent = 'Offline (retry failed)';
    }
  }
}

function usePreset(spec, id, url, model) {
  document.getElementById('set-provider').value = spec;
  document.getElementById('cp-name').value = id;
  document.getElementById('cp-url').value = url;
  document.getElementById('cp-model').value = model;
}

async function saveProviderSelection() {
  const res = await fetch('/api/settings', {
    method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({
      provider: document.getElementById('set-provider').value.trim(),
      fallback_provider: document.getElementById('set-fallback').value.trim()
    })
  });
  const data = await res.json();
  document.getElementById('provider-save-msg').textContent = data.ok ? 'Saved!' : (data.error || 'Error');
  loadState();
}

async function testCustomProvider() {
  const el = document.getElementById('cp-test-result');
  el.textContent = 'Testing connection and image support...';
  const res = await fetch('/api/providers/test', {
    method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({
      name: document.getElementById('cp-name').value,
      base_url: document.getElementById('cp-url').value,
      model: document.getElementById('cp-model').value,
      api_key: document.getElementById('cp-key').value
    })
  });
  const d = await res.json();
  el.className = 'hint ' + (d.ok && d.vision_ok ? 'status-ok' : 'status-err');
  el.textContent = d.message;
}

async function saveCustomProvider() {
  const res = await fetch('/api/providers', {
    method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({
      name: document.getElementById('cp-name').value,
      base_url: document.getElementById('cp-url').value,
      model: document.getElementById('cp-model').value,
      api_key: document.getElementById('cp-key').value
    })
  });
  const d = await res.json();
  document.getElementById('cp-test-result').textContent = d.ok ? 'Provider saved (API key stored in Windows Credential Manager).' : d.error;
  document.getElementById('cp-key').value = '';
  loadState();
}

async function saveSettings() {
  const res = await fetch('/api/settings', {
    method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({
      ptt_hotkey: document.getElementById('set-hotkey').value.trim(),
      stt: document.getElementById('set-stt').value,
      decider: document.getElementById('set-decider').value.trim(),
      display: parseInt(document.getElementById('set-display').value, 10) || 0,
      speak_replies: document.getElementById('set-speak').checked,
      drive_allowed: document.getElementById('set-drive').checked,
      confirmations: document.getElementById('set-confirm').checked
    })
  });
  const d = await res.json();
  document.getElementById('settings-msg').textContent = d.ok ? 'Settings saved.' : (d.error || 'Error');
  loadState();
}

async function runDemo() {
  document.getElementById('cmd-input').value = 'show me a dry run';
  await runCmd(true);
}

async function runCmd(demo = false) {
  const text = document.getElementById('cmd-input').value.trim();
  if (!text) return;
  const out = document.getElementById('cmd-output');
  out.textContent = demo ? 'Running offline demo... (no model or network needed)' : 'Running... (Press Esc twice to stop)';
  try {
    const res = await fetch('/api/run', {
      method: 'POST', headers: {'content-type':'application/json'},
      body: JSON.stringify({ text, mode: demo ? 'dry-run' : currentMode, demo })
    });
    const d = await res.json();
    out.textContent = (d.output || '') + (d.error ? '\\n' + d.error : '');
  } catch (err) {
    out.textContent = 'Error contacting local NoktOwl server: ' + err;
  }
}

async function testVoice() {
  await fetch('/api/voice/test', {
    method: 'POST', headers: {'content-type':'application/json'},
    body: JSON.stringify({ text: 'NoktOwl is ready using the built-in Windows voice.' })
  });
}

async function loadLogs() {
  const res = await fetch('/api/logs');
  const d = await res.json();
  document.getElementById('log-path').textContent = 'Log file: ' + d.path;
  document.getElementById('log-content').textContent = d.content;
}

loadState();
</script>
</body>
</html>
"""


async def _index(_request: Request) -> HTMLResponse:
    return HTMLResponse(UI_HTML)


def create_ui_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/", _index, methods=["GET"]),
            Route("/icon.svg", _icon_svg, methods=["GET"]),
            Route("/api/state", _api_state, methods=["GET"]),
            Route("/api/settings", _api_save_settings, methods=["POST"]),
            Route("/api/providers", _api_save_provider, methods=["POST"]),
            Route("/api/providers/delete", _api_delete_provider, methods=["POST"]),
            Route("/api/providers/test", _api_test_provider, methods=["POST"]),
            Route("/api/run", _api_run_command, methods=["POST"]),
            Route("/api/voice/test", _api_speak_test, methods=["POST"]),
            Route("/api/logs", _api_logs, methods=["GET"]),
        ]
    )


def serve_ui(host: str = DEFAULT_UI_HOST, port: int = DEFAULT_UI_PORT) -> None:
    import uvicorn

    if host not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("NoktOwl UI server only binds to loopback (127.0.0.1)")
    uvicorn.run(create_ui_app(), host=host, port=port, log_level="warning")
