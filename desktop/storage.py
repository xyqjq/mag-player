"""小工具：JSON 原子写、备份恢复、文件权限。

桌面端所有需要跨次启动保存的数据都走这里，避免直接 write_text 在崩溃、
断电或两个线程同时写时把 JSON 截断，导致收藏/记录/任务整体丢失。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

_WRITE_LOCK = threading.RLock()


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """写临时文件 → fsync → os.replace；可选保留上一版 .bak。

    临时文件放在同目录，保证 os.replace 是同一文件系统内的原子操作。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            try:
                os.chmod(path, mode)
            except OSError:
                pass
            try:
                dir_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
            try:
                shutil.copy2(path, backup_path(path))
            except OSError:
                pass
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_LOCK:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            try:
                os.chmod(path, mode)
            except OSError:
                pass
            try:
                shutil.copy2(path, backup_path(path))
            except OSError:
                pass
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass


def atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2), mode=mode)


def load_json_with_backup(path: Path, default: Any) -> tuple[Any, bool]:
    """读主文件；损坏时读 .bak，并用备份内容修复主文件。

    返回 (数据, 是否从备份恢复)。两个文件都坏时返回 default。
    """
    path = Path(path)
    for candidate in (path, backup_path(path)):
        if not candidate.exists():
            continue
        try:
            raw = candidate.read_text("utf-8")
            data = json.loads(raw)
            if candidate != path:
                try:
                    atomic_write_text(path, raw, mode=0o600)
                except OSError:
                    pass
                return data, True
            return data, False
        except (OSError, ValueError, TypeError):
            continue
    return default, False
