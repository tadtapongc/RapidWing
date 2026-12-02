"""Local protection for the Studio's saved cluster SSH password.

On Windows the password is encrypted with DPAPI (``CryptProtectData``), which ties it to
the current Windows user: the saved file is useless to other users or other machines.
Elsewhere it is stored as-is, like RapidFOAM does, and the file is restricted to the
owner. Stdlib only (ctypes), so no extra dependency is needed.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

_CRYPTPROTECT_UI_FORBIDDEN = 0x1


def dpapi_available() -> bool:
    return os.name == "nt"


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(
        ctypes.byref(blob_in), None, None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError(f"DPAPI {'encrypt' if protect else 'decrypt'} failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def encode_password(password: str) -> dict[str, str]:
    """Fields to store in the config file for ``password``."""
    if dpapi_available():
        token = _dpapi(password.encode("utf-8"), protect=True)
        return {"password_dpapi": base64.b64encode(token).decode("ascii")}
    return {"password": password}


def decode_password(cfg: dict[str, Any]) -> str | None:
    """The password stored in ``cfg`` (either form), or ``None`` if absent or unreadable."""
    token = cfg.get("password_dpapi")
    if isinstance(token, str) and token and dpapi_available():
        try:
            return _dpapi(base64.b64decode(token), protect=False).decode("utf-8")
        except (OSError, ValueError):
            return None  # saved by another Windows user or machine
    plain = cfg.get("password")
    return plain if isinstance(plain, str) and plain else None


SECRET_KEYS = ("password", "password_dpapi")


def restrict_file_access(path: Path) -> None:
    """Best-effort: make ``path`` readable by the current user only."""
    try:
        path.chmod(0o600)
    except OSError:
        pass
    if os.name == "nt":
        try:
            import getpass
            import subprocess

            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:F"],
                capture_output=True,
                check=False,
            )
        except Exception:
            pass
