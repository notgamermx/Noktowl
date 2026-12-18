"""Secure API key storage using Windows Credential Manager.

Keys are stored in the current user's Windows Credential Manager under
`NoktOwl/<provider>` (never in plain text files, config files, or logs).
On non-Windows platforms this module returns None/False gracefully so the
macOS Keychain (Swift app) or environment variables handle secrets instead.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

TARGET_PREFIX = "NoktOwl/"

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


def target_name(provider_id: str) -> str:
    clean = provider_id.strip().lower().replace("/", "_")
    if not clean:
        raise ValueError("provider_id must not be empty")
    return f"{TARGET_PREFIX}{clean}"


if sys.platform == "win32":

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    _advapi32.CredReadW.restype = wintypes.BOOL
    _advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    _advapi32.CredWriteW.restype = wintypes.BOOL
    _advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _advapi32.CredDeleteW.restype = wintypes.BOOL
    _advapi32.CredFree.argtypes = [ctypes.c_void_p]
    _advapi32.CredFree.restype = None


def is_supported() -> bool:
    """True on Windows where Windows Credential Manager is available."""
    return sys.platform == "win32"


def get_secret(provider_id: str) -> str | None:
    """Read an API key from Windows Credential Manager, or None if absent."""
    if sys.platform != "win32":
        return None
    name = target_name(provider_id)
    pcred = ctypes.POINTER(_CREDENTIALW)()
    ok = _advapi32.CredReadW(name, _CRED_TYPE_GENERIC, 0, ctypes.byref(pcred))
    if not ok:
        return None
    try:
        cred = pcred.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or not cred.CredentialBlob:
            return None
        raw = ctypes.string_at(cred.CredentialBlob, size)
        return raw.decode("utf-16-le")
    finally:
        _advapi32.CredFree(pcred)


def set_secret(provider_id: str, secret: str) -> None:
    """Store an API key in Windows Credential Manager (current user only)."""
    if sys.platform != "win32":
        raise RuntimeError("Windows Credential Manager is only available on Windows")
    name = target_name(provider_id)
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob) if blob else None
    cred = _CREDENTIALW()
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = name
    cred.UserName = provider_id.strip().lower()
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = buf
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    if not _advapi32.CredWriteW(ctypes.byref(cred), 0):
        err = ctypes.get_last_error()
        raise OSError(err, f"CredWriteW failed for {name}")


def delete_secret(provider_id: str) -> bool:
    """Remove an API key from Windows Credential Manager. Returns True if removed."""
    if sys.platform != "win32":
        return False
    name = target_name(provider_id)
    ok = _advapi32.CredDeleteW(name, _CRED_TYPE_GENERIC, 0)
    if ok:
        return True
    err = ctypes.get_last_error()
    if err == _ERROR_NOT_FOUND:
        return False
    raise OSError(err, f"CredDeleteW failed for {name}")


def has_secret(provider_id: str) -> bool:
    """True when a non-empty key is saved for `provider_id`."""
    return bool(get_secret(provider_id))
