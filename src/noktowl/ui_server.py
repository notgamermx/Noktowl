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


async def _icon_png(_request: Request) -> Response:
    p = Path(__file__).with_name("noktowl-icon.png")
    if p.is_file():
        return Response(content=p.read_bytes(), media_type="image/png")
    return Response(content=OWL_SVG, media_type="image/svg+xml")


UI_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NoktOwl</title>
<link rel="icon" type="image/png" href="/icon.png">
<style>
  :root {
    --bg:#090a0d; --surface:#111318; --card:rgba(255,255,255,0.035);
    --card-hover:rgba(255,255,255,0.06); --border:rgba(255,255,255,0.085);
    --border-strong:rgba(255,255,255,0.16); --text:#f4f4f6; --muted:#8e95a5;
    --accent:#38bdf8; --emerald:#34d399; --amber:#fbbf24; --danger:#f87171;
  }
  * { box-sizing:border-box; font-family:"Segoe UI Variable","Inter","Segoe UI",system-ui,sans-serif; }
  html, body { height:100%; margin:0; background:var(--bg); color:var(--text); font-size:13.5px; -webkit-font-smoothing:antialiased; }
  body {
    display:flex; flex-direction:column; overflow:hidden;
    background-image: radial-gradient(circle at 50% -10%, rgba(56,189,248,0.14), transparent 55%);
  }

  /* Top minimal chrome */
  header {
    display:flex; align-items:center; justify-content:space-between;
    padding:12px 16px; border-bottom:1px solid var(--border);
    backdrop-filter:blur(16px); background:rgba(9,10,13,0.75);
  }
  .brand { display:flex; align-items:center; gap:9px; font-weight:650; font-size:14.5px; letter-spacing:-0.1px; }
  .orb-mini {
    width:26px; height:26px; border-radius:8px; padding:2px;
    background:linear-gradient(135deg, rgba(56,189,248,0.28), rgba(251,191,36,0.22));
    box-shadow:0 0 14px rgba(56,189,248,0.22);
    display:flex; align-items:center; justify-content:center;
  }
  .orb-mini img { width:22px; height:22px; border-radius:6px; }
  .live-dot { width:7px; height:7px; border-radius:50%; background:var(--emerald); box-shadow:0 0 8px var(--emerald); }
  .top-actions { display:flex; gap:4px; }
  .icon-btn {
    background:transparent; color:var(--muted); border:1px solid transparent;
    border-radius:9px; padding:6px 10px; font-size:12px; font-weight:500; cursor:pointer;
    display:flex; align-items:center; gap:5px; transition:all .15s ease;
  }
  .icon-btn:hover { background:var(--card-hover); color:var(--text); border-color:var(--border); }
  .icon-btn.active { background:rgba(56,189,248,0.14); color:#e0f2fe; border-color:rgba(56,189,248,0.35); }

  main { flex:1; overflow-y:auto; padding:16px; display:flex; flex-direction:column; gap:14px; }
  main::-webkit-scrollbar { width:6px; }
  main::-webkit-scrollbar-thumb { background:rgba(255,255,255,0.12); border-radius:99px; }

  .view { display:none; flex-direction:column; gap:14px; flex:1; }
  .view.active { display:flex; }

  /* Skydive-style breathing companion header */
  .companion {
    display:flex; flex-direction:column; align-items:center; text-align:center;
    padding:10px 6px 4px;
  }
  .orb {
    width:58px; height:58px; border-radius:50%; padding:6px;
    background:radial-gradient(circle at 30% 30%, rgba(56,189,248,0.32), rgba(15,23,42,0.9));
    border:1px solid rgba(56,189,248,0.38);
    box-shadow:0 0 32px rgba(56,189,248,0.22), inset 0 0 18px rgba(56,189,248,0.18);
    display:flex; align-items:center; justify-content:center;
    animation: breathe 3.6s ease-in-out infinite;
    transition: all .25s ease;
  }
  .orb.working {
    border-color:rgba(251,191,36,0.7);
    box-shadow:0 0 38px rgba(251,191,36,0.32), inset 0 0 18px rgba(251,191,36,0.25);
    animation: pulse 1.1s ease-in-out infinite;
  }
  .orb.done {
    border-color:rgba(52,211,153,0.7);
    box-shadow:0 0 34px rgba(52,211,153,0.28);
  }
  .orb img { width:40px; height:40px; border-radius:50%; }
  @keyframes breathe { 0%,100% { transform:scale(1); } 50% { transform:scale(1.04); } }
  @keyframes pulse { 0%,100% { transform:scale(1); opacity:1; } 50% { transform:scale(1.08); opacity:.88; } }
  .companion-title { margin-top:10px; font-size:15px; font-weight:600; letter-spacing:-0.2px; }
  .companion-sub {
    margin-top:3px; font-size:12px; color:var(--muted);
    display:flex; align-items:center; gap:6px; flex-wrap:wrap; justify-content:center;
  }
  .chip {
    font-size:11px; padding:2px 8px; border-radius:999px;
    background:var(--card); border:1px solid var(--border); color:#cbd5e1;
  }
  .chip.free { background:rgba(52,211,153,0.12); border-color:rgba(52,211,153,0.3); color:#a7f3d0; }
  .chip.paid { background:rgba(251,191,36,0.12); border-color:rgba(251,191,36,0.3); color:#fde68a; }

  /* Floating spotlight command bar */
  .composer {
    background:rgba(255,255,255,0.045); border:1px solid var(--border-strong);
    border-radius:16px; padding:8px 8px 8px 14px;
    display:flex; align-items:center; gap:8px;
    box-shadow:0 10px 30px rgba(0,0,0,0.45);
    transition: border-color .15s ease, box-shadow .15s ease;
  }
  .composer:focus-within {
    border-color:rgba(56,189,248,0.65);
    box-shadow:0 10px 34px rgba(0,0,0,0.55), 0 0 0 3px rgba(56,189,248,0.12);
  }
  .composer input {
    flex:1; background:transparent; border:none; color:var(--text);
    font-size:14px; padding:6px 0; outline:none;
  }
  .composer input::placeholder { color:#64748b; }
  .send-btn {
    width:34px; height:34px; border-radius:11px; border:none; cursor:pointer;
    background:#f8fafc; color:#090a0d; font-weight:800; font-size:15px;
    display:flex; align-items:center; justify-content:center; transition:transform .12s ease, opacity .12s;
  }
  .send-btn:hover { transform:translateY(-1px); opacity:.92; }
  .mic-btn {
    width:34px; height:34px; border-radius:11px; border:1px solid var(--border);
    background:var(--card); color:#cbd5e1; cursor:pointer; font-size:14px;
    display:flex; align-items:center; justify-content:center; transition:all .15s;
  }
  .mic-btn:hover { border-color:var(--accent); color:var(--accent); }

  /* Segmented mode pill */
  .mode-bar {
    display:grid; grid-template-columns:repeat(4,1fr); gap:4px;
    background:var(--surface); border:1px solid var(--border);
    border-radius:12px; padding:3px;
  }
  .mode-bar button {
    background:transparent; border:none; color:var(--muted);
    padding:6px 4px; border-radius:9px; font-size:12px; font-weight:500; cursor:pointer;
    transition:all .15s ease;
  }
  .mode-bar button:hover { color:var(--text); }
  .mode-bar button.active {
    background:rgba(255,255,255,0.1); color:#fff;
    box-shadow:0 1px 4px rgba(0,0,0,0.4);
  }
  .mode-hint { font-size:11.5px; color:var(--muted); text-align:center; margin-top:-6px; }

  /* Quick action pills */
  .quick-pills { display:flex; gap:6px; flex-wrap:wrap; justify-content:center; }
  .quick-pills button {
    background:var(--card); border:1px solid var(--border); color:#cbd5e1;
    border-radius:999px; padding:5px 11px; font-size:11.5px; cursor:pointer; transition:all .15s;
  }
  .quick-pills button:hover { background:var(--card-hover); border-color:var(--border-strong); color:#fff; }

  /* Step timeline */
  .timeline {
    flex:1; background:var(--surface); border:1px solid var(--border);
    border-radius:14px; padding:12px; display:flex; flex-direction:column; gap:8px;
    min-height:170px; overflow-y:auto;
  }
  .step {
    display:flex; align-items:flex-start; gap:9px; padding:7px 9px;
    border-radius:10px; background:var(--card); border:1px solid rgba(255,255,255,0.04);
    font-size:12.5px; line-height:1.4;
  }
  .step .dot { width:7px; height:7px; border-radius:50%; margin-top:5px; flex-shrink:0; background:var(--accent); }
  .step.ok .dot { background:var(--emerald); }
  .step.warn .dot { background:var(--amber); }
  .step.err .dot { background:var(--danger); }
  .step .label { color:#e2e8f0; word-break:break-word; }
  details { margin-top:auto; font-size:11.5px; color:var(--muted); }
  details summary { cursor:pointer; padding:4px 2px; }
  pre {
    background:#050608; border:1px solid var(--border); border-radius:10px;
    padding:10px; font-size:11.5px; overflow:auto; max-height:180px;
    white-space:pre-wrap; color:#94a3b8; margin:6px 0 0;
  }

  /* Secondary screens (Providers / Settings / Logs) */
  .card {
    background:var(--surface); border:1px solid var(--border);
    border-radius:14px; padding:14px; display:flex; flex-direction:column; gap:10px;
  }
  .card h2 { margin:0; font-size:13.5px; font-weight:600; color:#f8fafc; }
  .field { display:flex; flex-direction:column; gap:4px; }
  .field label { font-size:11.5px; color:var(--muted); }
  .field input, .field select {
    background:var(--bg); color:var(--text); border:1px solid var(--border-strong);
    border-radius:10px; padding:8px 10px; font-size:13px; outline:none;
  }
  .field input:focus, .field select:focus { border-color:var(--accent); }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .btn-primary {
    background:#f8fafc; color:#090a0d; border:none; border-radius:10px;
    padding:8px 14px; font-weight:650; font-size:12.5px; cursor:pointer;
  }
  .btn-primary:hover { opacity:.9; }
  .btn-ghost {
    background:var(--card); color:var(--text); border:1px solid var(--border);
    border-radius:10px; padding:7px 12px; font-size:12.5px; cursor:pointer;
  }
  .btn-ghost:hover { background:var(--card-hover); border-color:var(--border-strong); }
  .preset-item {
    display:flex; justify-content:space-between; align-items:center; gap:10px;
    padding:9px 10px; border-radius:10px; background:var(--card); border:1px solid var(--border);
  }
  .preset-meta { display:flex; flex-direction:column; gap:2px; min-width:0; }
  .preset-title { font-size:12.5px; font-weight:600; display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
  .preset-desc { font-size:11.5px; color:var(--muted); }
  .status-ok { color:var(--emerald); }
  .status-err { color:var(--danger); }

  footer {
    padding:8px 16px; border-top:1px solid var(--border); background:rgba(9,10,13,0.85);
    display:flex; justify-content:space-between; align-items:center;
    font-size:11px; color:var(--muted);
  }
  kbd {
    background:var(--card); border:1px solid var(--border-strong); border-radius:5px;
    padding:1px 5px; font-size:10.5px; color:#cbd5e1;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="orb-mini"><img src="/icon.png" alt="NoktOwl"></div>
    <span>NoktOwl</span>
    <span class="live-dot" title="Local brain connected"></span>
  </div>
  <div class="top-actions">
    <button class="icon-btn active" id="nav-cmd" onclick="showTab('cmd')">Ask</button>
    <button class="icon-btn" id="nav-providers" onclick="showTab('providers')">Providers</button>
    <button class="icon-btn" id="nav-settings" onclick="showTab('settings')">Settings</button>
    <button class="icon-btn" id="nav-logs" onclick="showTab('logs')">Logs</button>
  </div>
</header>

<main>
  <!-- COMMAND VIEW (Skydive-inspired floating assistant) -->
  <section id="tab-cmd" class="view active">
    <div class="companion">
      <div class="orb" id="companion-orb"><img src="/icon.png" alt="NoktOwl"></div>
      <div class="companion-title" id="companion-title">What should I do?</div>
      <div class="companion-sub">
        <span class="chip free" id="st-model">Connecting...</span>
        <span class="chip" id="st-decider">local safety</span>
        <span class="chip" id="st-hotkey">Ctrl+Shift+Space</span>
      </div>
    </div>

    <div class="composer">
      <input id="cmd-input" type="text" placeholder="Ask NoktOwl to click, type, or search..." onkeydown="if(event.key==='Enter') runCmd(false)">
      <button class="mic-btn" title="Voice push-to-talk (hold your hotkey)" onclick="showTab('settings')">🎤</button>
      <button class="send-btn" title="Run command" onclick="runCmd(false)">↑</button>
    </div>

    <div class="mode-bar">
      <button class="active" data-mode="dry-run" onclick="setMode('dry-run', this)">Dry-run</button>
      <button data-mode="background" onclick="setMode('background', this)">Background</button>
      <button data-mode="drive" onclick="setMode('drive', this)">Drive</button>
      <button data-mode="guide" onclick="setMode('guide', this)">Guide</button>
    </div>
    <div class="mode-hint" id="mode-note">Plans every click and key on your screen without acting.</div>

    <div class="quick-pills">
      <button onclick="runDemo()">✨ Try Offline Demo</button>
      <button onclick="quickAsk('scroll down')">↓ Scroll down</button>
      <button onclick="showTab('providers')">⚡ Free APIs &amp; Ollama</button>
    </div>

    <div class="timeline" id="timeline">
      <div class="step ok"><span class="dot"></span><span class="label">Ready. 100% free local defaults active — zero data leaves your PC unless you pick a cloud provider.</span></div>
      <details>
        <summary>Raw output</summary>
        <pre id="cmd-output">Waiting for your first command...</pre>
      </details>
    </div>
  </section>

  <!-- PROVIDERS VIEW (FreeLLMAPI & OpenCode-inspired) -->
  <section id="tab-providers" class="view">
    <div class="card">
      <h2>Active &amp; Backup Model</h2>
      <div class="field">
        <label>Primary Model (default: free local Ollama)</label>
        <input id="set-provider" type="text" placeholder="ollama:qwen2.5vl:7b">
      </div>
      <div class="field">
        <label>Backup Provider on rate limit (asks consent before sending screen)</label>
        <input id="set-fallback" type="text" placeholder="Optional: custom:gemini-free">
      </div>
      <div class="row">
        <button class="btn-primary" onclick="saveProviderSelection()">Save Model</button>
        <span id="provider-save-msg" class="preset-desc"></span>
      </div>
    </div>

    <div class="card">
      <h2>Add Custom OpenAI-Compatible API</h2>
      <div class="field"><label>Name</label><input id="cp-name" type="text" placeholder="my-api"></div>
      <div class="field"><label>Base URL</label><input id="cp-url" type="url" placeholder="https://.../v1"></div>
      <div class="field"><label>Model Name (vision capable)</label><input id="cp-model" type="text" placeholder="model-id"></div>
      <div class="field"><label>API Key (optional — stored in Windows Credential Manager)</label><input id="cp-key" type="password" placeholder="Never saved in plain text"></div>
      <div class="row">
        <button class="btn-ghost" onclick="testCustomProvider()">Test Connection &amp; Vision</button>
        <button class="btn-primary" onclick="saveCustomProvider()">Save Provider</button>
      </div>
      <div id="cp-test-result" class="preset-desc"></div>
    </div>

    <div class="card">
      <h2>Presets — Local Free, Free Plan &amp; Optional BYOK</h2>
      <div id="presets-list" style="display:flex; flex-direction:column; gap:8px;"></div>
    </div>

    <div class="card">
      <h2>Local Vision Models (RAM / VRAM Guide)</h2>
      <div id="local-models-list" style="display:flex; flex-direction:column; gap:8px;"></div>
    </div>
  </section>

  <!-- SETTINGS VIEW -->
  <section id="tab-settings" class="view">
    <div class="card">
      <h2>Voice, Hotkey &amp; Display</h2>
      <div class="field">
        <label>Push-to-talk hotkey</label>
        <input id="set-hotkey" type="text" value="Ctrl+Shift+Space">
      </div>
      <div class="field">
        <label>Speech-to-text (local)</label>
        <select id="set-stt">
          <option value="parakeet:v3">Parakeet v3 (local, recommended)</option>
          <option value="whisper:small">Whisper Small (local, 99 languages)</option>
          <option value="whisper-local">Local Whisper server (127.0.0.1)</option>
          <option value="off">Off (typed commands only)</option>
        </select>
      </div>
      <div class="field">
        <label>Decision model</label>
        <input id="set-decider" type="text" value="local">
      </div>
      <div class="field">
        <label>Monitor</label>
        <select id="set-display"></select>
      </div>
      <div class="row">
        <label style="font-size:12.5px;"><input id="set-speak" type="checkbox"> Speak replies (built-in Windows voice)</label>
        <button class="btn-ghost" onclick="testVoice()">Test Voice</button>
      </div>
      <div class="row">
        <label style="font-size:12.5px;"><input id="set-drive" type="checkbox"> Allow Drive mode (mouse &amp; keyboard control)</label>
      </div>
      <div class="row">
        <label style="font-size:12.5px;"><input id="set-confirm" type="checkbox" checked> Ask before sending, deleting, paying, or passwords</label>
      </div>
      <div class="row">
        <button class="btn-primary" onclick="saveSettings()">Save Settings</button>
        <span id="settings-msg" class="preset-desc"></span>
      </div>
    </div>
  </section>

  <!-- LOGS VIEW -->
  <section id="tab-logs" class="view">
    <div class="card" style="flex:1;">
      <div class="row" style="justify-content:space-between;">
        <h2>Log File</h2>
        <button class="btn-ghost" onclick="loadLogs()">Refresh</button>
      </div>
      <div id="log-path" class="preset-desc"></div>
      <pre id="log-content" style="flex:1; max-height:none;">Loading...</pre>
    </div>
  </section>
</main>

<footer>
  <span><kbd>Esc</kbd> <kbd>Esc</kbd> stops everything • No telemetry</span>
  <span id="foot-ver">NoktOwl</span>
</footer>

<script>
let currentMode = 'dry-run';
let appState = null;

function showTab(name) {
  document.querySelectorAll('.view').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.icon-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  const btn = document.getElementById('nav-' + name);
  if (btn) btn.classList.add('active');
  if (name === 'logs') loadLogs();
}

function setMode(mode, btn) {
  currentMode = mode;
  document.querySelectorAll('.mode-bar button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  const notes = {
    'dry-run': 'Plans every click and key on your screen without acting.',
    'background': 'Acts inside one app via UI Automation (shortcuts need Drive mode on Windows).',
    'drive': 'Uses your mouse and keyboard. Move the mouse or press Esc twice to take over.',
    'guide': 'Explains and highlights steps on screen without clicking or typing.'
  };
  document.getElementById('mode-note').textContent = notes[mode];
}

function setOrb(state, title) {
  const orb = document.getElementById('companion-orb');
  orb.className = 'orb' + (state ? ' ' + state : '');
  if (title) document.getElementById('companion-title').textContent = title;
}

function renderTimeline(rawText, errText) {
  const tl = document.getElementById('timeline');
  const steps = [];
  (rawText || '').split(/\\r?\\n/).forEach(line => {
    const t = line.trim();
    if (t.includes('capture:')) steps.push({ cls: 'ok', text: 'Captured screen: ' + t.split('capture:')[1].trim() });
    else if (t.includes('say:')) steps.push({ cls: 'ok', text: 'Reply: ' + t.split('say:')[1].trim() });
    else if (t.includes('would post:')) steps.push({ cls: '', text: 'Planned: ' + t.split('would post:')[1].trim() });
    else if (t.includes('result:')) steps.push({ cls: 'ok', text: t.split('result:')[1].trim() });
    else if (t.includes('gate: confirm')) steps.push({ cls: 'warn', text: 'Safety gate: requires confirmation' });
  });
  if (errText && errText.trim()) steps.push({ cls: 'err', text: errText.trim().slice(0, 260) });
  if (!steps.length) steps.push({ cls: '', text: (rawText || 'Done.').trim().slice(0, 220) });

  tl.innerHTML = steps.map(s => `<div class="step ${s.cls}"><span class="dot"></span><span class="label"></span></div>`).join('')
    + `<details><summary>Raw output</summary><pre id="cmd-output"></pre></details>`;
  tl.querySelectorAll('.step .label').forEach((el, i) => { el.textContent = steps[i].text; });
  document.getElementById('cmd-output').textContent = (rawText || '') + (errText ? '\\n' + errText : '');
}

async function loadState(attempt = 0) {
  try {
    const res = await fetch('/api/state', { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    appState = await res.json();

    document.getElementById('st-model').textContent = appState.provider;
    document.getElementById('st-decider').textContent = 'safety: ' + appState.decider;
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

    const plist = document.getElementById('presets-list');
    plist.innerHTML = '';
    (appState.catalog.presets || []).forEach(p => {
      const cls = p.tier === 'paid' ? 'paid' : 'free';
      const spec = p.vendor === 'openai-compatible' ? `custom:${p.id}` : `${p.vendor}:${p.default_model}`;
      const div = document.createElement('div');
      div.className = 'preset-item';
      div.innerHTML = `<div class="preset-meta"><div class="preset-title">${p.name} <span class="chip ${cls}">${p.label}</span></div><div class="preset-desc">${p.default_model} — ${p.notes}</div></div><button class="btn-ghost" onclick="usePreset('${spec}','${p.id}','${p.base_url}','${p.default_model}')">Use</button>`;
      plist.appendChild(div);
    });

    const llist = document.getElementById('local-models-list');
    llist.innerHTML = '';
    (appState.catalog.local_vision_models || []).forEach(m => {
      const div = document.createElement('div');
      div.className = 'preset-item';
      div.innerHTML = `<div class="preset-meta"><div class="preset-title">${m.display_name} <span class="chip free">${m.ram_gb}GB RAM · ${m.vram_gb}GB VRAM</span></div><div class="preset-desc"><code>ollama pull ${m.model_id}</code> — ${m.notes}</div></div>`;
      llist.appendChild(div);
    });
  } catch (err) {
    if (attempt < 6) {
      setTimeout(() => loadState(attempt + 1), 600);
    } else {
      document.getElementById('st-model').textContent = 'Server offline';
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
  el.className = 'preset-desc ' + (d.ok && d.vision_ok ? 'status-ok' : 'status-err');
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
  document.getElementById('cp-test-result').textContent = d.ok ? 'Saved (API key stored in Windows Credential Manager).' : d.error;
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
  document.getElementById('settings-msg').textContent = d.ok ? 'Saved!' : (d.error || 'Error');
  loadState();
}

async function quickAsk(text) {
  document.getElementById('cmd-input').value = text;
  await runCmd(false);
}

async function runDemo() {
  document.getElementById('cmd-input').value = 'show me a dry run';
  await runCmd(true);
}

async function runCmd(demo = false) {
  const text = document.getElementById('cmd-input').value.trim();
  if (!text) return;
  setOrb('working', demo ? 'Running offline demo...' : 'Working on it...');
  try {
    const res = await fetch('/api/run', {
      method: 'POST', headers: {'content-type':'application/json'},
      body: JSON.stringify({ text, mode: demo ? 'dry-run' : currentMode, demo })
    });
    const d = await res.json();
    renderTimeline(d.output, d.error);
    setOrb(d.ok ? 'done' : '', d.ok ? 'Done' : 'Needs attention');
  } catch (err) {
    renderTimeline('', 'Could not reach local NoktOwl server: ' + err);
    setOrb('', 'Connection error');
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
  document.getElementById('log-path').textContent = d.path;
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
            Route("/icon.png", _icon_png, methods=["GET"]),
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
