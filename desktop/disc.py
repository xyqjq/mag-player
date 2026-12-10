"""光盘镜像（ISO/IMG）挂载与标题扫描。

只做“把镜像挂载成目录，再列出里面的视频文件”，不解析 IFO/MPLS 播放列表。
macOS 用 hdiutil，Windows 用 Mount-DiskImage；Linux 暂不自动挂载。
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path


class DiscError(RuntimeError):
    pass


class DiscImage:
    def __init__(self, path: str):
        self.path = str(Path(path).resolve())
        self.mount_point: Path | None = None
        self._mounted = False

    def mount(self) -> Path:
        if self._mounted and self.mount_point:
            return self.mount_point
        if not os.path.isfile(self.path):
            raise DiscError("镜像文件不存在：" + self.path)
        if sys.platform == "darwin":
            self._mount_mac()
        elif os.name == "nt":
            self._mount_windows()
        else:
            raise DiscError("Linux 暂不自动挂载 ISO，请先手动 mount 后把目录里的视频拖进来")
        self._mounted = True
        return self.mount_point  # type: ignore[return-value]

    def _mount_mac(self):
        r = subprocess.run(
            ["hdiutil", "attach", "-nobrowse", "-readonly", "-plist", self.path],
            capture_output=True, text=True, timeout=90)
        if r.returncode != 0:
            raise DiscError((r.stderr or r.stdout or "hdiutil attach 失败").strip())
        try:
            data = plistlib.loads((r.stdout or "").encode("utf-8", "replace"))
        except Exception as e:
            raise DiscError(f"看不懂 hdiutil 输出：{e}")
        for ent in data.get("system-entities", []):
            mp = ent.get("mount-point")
            if mp:
                self.mount_point = Path(mp)
                return
        raise DiscError("镜像挂载成功，但没有拿到挂载目录")

    def _mount_windows(self):
        # 单引号转义，避免路径里的特殊字符破坏 PowerShell 字符串。
        p = self.path.replace("'", "''")
        ps = ("$ErrorActionPreference='Stop'; "
              f"$d=Mount-DiskImage -ImagePath '{p}' -PassThru; "
              "($d | Get-Volume).DriveLetter")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=90)
        letter = (r.stdout or "").strip().splitlines()
        letter = letter[-1].strip() if letter else ""
        if r.returncode != 0 or len(letter) != 1:
            raise DiscError((r.stderr or r.stdout or "Mount-DiskImage 失败").strip())
        self.mount_point = Path(letter + ":\\")

    def titles(self) -> list[dict]:
        if not self.mount_point:
            raise DiscError("还没有挂载镜像")
        root = self.mount_point
        found: list[Path] = []
        for sub in (root / "BDMV" / "STREAM", root / "VIDEO_TS", root):
            if not sub.is_dir():
                continue
            try:
                entries = list(sub.iterdir())
            except OSError:
                continue
            for p in entries:
                if p.is_file() and p.suffix.lower() in (".m2ts", ".mts", ".vob"):
                    found.append(p)
        uniq: dict[str, Path] = {}
        for p in found:
            try:
                if p.is_file() and p.stat().st_size > 0:
                    uniq[str(p)] = p
            except OSError:
                continue
        out = []
        for p in uniq.values():
            parent = p.parent.name.upper()
            if parent == "STREAM":
                name = "蓝光 · " + p.stem
            elif parent == "VIDEO_TS":
                name = "DVD · " + p.stem
            else:
                name = p.name
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            out.append({"path": str(p), "name": name, "size": size})
        out.sort(key=lambda x: x["size"], reverse=True)
        return out

    def unmount(self):
        if not self._mounted:
            return
        try:
            if sys.platform == "darwin" and self.mount_point:
                subprocess.run(["hdiutil", "detach", str(self.mount_point), "-force"],
                               capture_output=True, timeout=30)
            elif os.name == "nt":
                p = self.path.replace("'", "''")
                subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                f"Dismount-DiskImage -ImagePath '{p}'"],
                               capture_output=True, timeout=30)
        finally:
            self._mounted = False
            self.mount_point = None
