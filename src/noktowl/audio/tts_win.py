"""Built-in Windows spoken replies using Windows SAPI (free, offline, no keys).

Uses PowerShell's built-in System.Speech.Synthesis.SpeechSynthesizer (available
on every Windows 10 and Windows 11 machine with no extra packages). Speaking
runs in a subprocess so Esc or the push-to-talk hotkey can stop it immediately.
"""

from __future__ import annotations

import subprocess
import sys
import threading

_LOCK = threading.Lock()
_CURRENT: subprocess.Popen | None = None


def is_supported() -> bool:
    return sys.platform == "win32"


def stop() -> None:
    """Stop any currently speaking Windows voice immediately."""
    global _CURRENT
    with _LOCK:
        proc = _CURRENT
        _CURRENT = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass


def speak(text: str, *, blocking: bool = False) -> bool:
    """Speak `text` using the built-in Windows voice. Returns True if started."""
    clean = (text or "").strip()
    if not clean or sys.platform != "win32":
        return False
    stop()
    # Pass text via stdin so quotes/special characters can never inject PowerShell code.
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$t = [Console]::In.ReadToEnd(); "
        "if ($t) { $s.Speak($t) }"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    except OSError:
        return False
    with _LOCK:
        global _CURRENT
        _CURRENT = proc
    try:
        if proc.stdin is not None:
            proc.stdin.write(clean.encode("utf-8"))
            proc.stdin.close()
    except OSError:
        return False
    if blocking:
        proc.wait(timeout=30)
    return True
