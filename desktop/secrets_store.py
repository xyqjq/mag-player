"""WebDAV 密码存储：优先系统钥匙串，绝不把明文写进 config.json。

macOS  : Keychain（security 命令行）
Windows: DPAPI（CryptProtectData，绑定当前 Windows 用户）加密后落盘
Linux  : secret-tool（libsecret）；没有时退回 0600 权限的本地文件
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

SERVICE = "MagnetCinema.WebDAV"
_FALLBACK_DIR = Path.home() / ".magnet-cinema"
_data_dir: Path | None = None
_lock = threading.RLock()


def configure(data_dir: Path) -> None:
    global _data_dir
    _data_dir = Path(data_dir)


def _dir() -> Path:
    d = _data_dir or _FALLBACK_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _secrets_file() -> Path:
    return _dir() / "secrets.json"


def _account(user: str) -> str:
    return (user or "").strip() or "default"


def _read_local() -> dict:
    try:
        raw = json.loads(_secrets_file().read_text("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_local(data: dict) -> None:
    from storage import atomic_write_json
    atomic_write_json(_secrets_file(), data, mode=0o600)


# ---------------- macOS Keychain
def _mac_set(account: str, password: str) -> bool:
    if not shutil.which("security"):
        return False
    try:
        if not password:
            subprocess.run(["security", "delete-generic-password", "-s", SERVICE,
                            "-a", account], capture_output=True, timeout=10)
            return True
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", SERVICE,
                            "-a", account, "-w", password],
                           capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def _mac_get(account: str) -> str:
    if not shutil.which("security"):
        return ""
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", SERVICE,
                            "-a", account, "-w"],
                           capture_output=True, text=True, timeout=10)
        return (r.stdout or "").strip() if r.returncode == 0 else ""
    except Exception:
        return ""


# ---------------- Windows DPAPI
def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(b, len(b))
        return DATA_BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    src = blob(data)
    out = DATA_BLOB()
    if protect:
        ok = fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
    else:
        ok = fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI 调用失败")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _win_set(account: str, password: str) -> bool:
    try:
        store = _read_local()
        win = store.setdefault("win", {})
        if password:
            token = base64.b64encode(_dpapi(password.encode("utf-8"), True)).decode("ascii")
            win[account] = token
        else:
            win.pop(account, None)
        _write_local(store)
        return True
    except Exception:
        return False


def _win_get(account: str) -> str:
    try:
        token = (_read_local().get("win") or {}).get(account)
        if not token:
            return ""
        return _dpapi(base64.b64decode(token), False).decode("utf-8", "ignore")
    except Exception:
        return ""


# ---------------- Linux / fallback
def _secret_tool_set(account: str, password: str) -> bool:
    if not shutil.which("secret-tool"):
        return False
    try:
        if not password:
            subprocess.run(["secret-tool", "clear", "service", SERVICE, "account", account],
                           capture_output=True, timeout=10)
            return True
        r = subprocess.run(["secret-tool", "store", "--label", "MagnetCinema WebDAV",
                            "service", SERVICE, "account", account],
                           input=password, text=True, capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def _secret_tool_get(account: str) -> str:
    if not shutil.which("secret-tool"):
        return ""
    try:
        r = subprocess.run(["secret-tool", "lookup", "service", SERVICE, "account", account],
                           capture_output=True, text=True, timeout=10)
        return (r.stdout or "").rstrip("\n") if r.returncode == 0 else ""
    except Exception:
        return ""


def set_password(user: str, password: str) -> bool:
    account = _account(user)
    with _lock:
        if sys.platform == "darwin":
            if _mac_set(account, password):
                # 钥匙串成功后清掉旧文件里的残留
                store = _read_local()
                store.get("plain", {}).pop(account, None)
                store.get("win", {}).pop(account, None)
                _write_local(store)
                return True
        elif os.name == "nt":
            if _win_set(account, password):
                return True
        else:
            if _secret_tool_set(account, password):
                return True
        store = _read_local()
        plain = store.setdefault("plain", {})
        if password:
            plain[account] = password
        else:
            plain.pop(account, None)
        _write_local(store)
        return True


def get_password(user: str) -> str:
    account = _account(user)
    with _lock:
        if sys.platform == "darwin":
            p = _mac_get(account)
            if p:
                return p
        elif os.name == "nt":
            p = _win_get(account)
            if p:
                return p
        else:
            p = _secret_tool_get(account)
            if p:
                return p
        return ((_read_local().get("plain") or {}).get(account)) or ""


def delete_password(user: str) -> None:
    set_password(user, "")
