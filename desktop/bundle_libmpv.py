"""把 Homebrew 的 libmpv 及其非系统依赖收进 .app/Contents/Frameworks。

PyInstaller 不会分析 ctypes 动态加载的 libmpv；这里用 otool 递归复制并改写
install_name，让干净 Mac 不装 Homebrew 也能播放。只处理 /opt/homebrew、
/usr/local 下的 dylib，系统库（/usr/lib、/System）保持原样。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SYSTEM_PREFIXES = ("/usr/lib/", "/System/", "/Library/Apple/")
HOMEBREW_PREFIXES = ("/opt/homebrew/", "/usr/local/")


def _deps(path: Path) -> list[str]:
    try:
        out = subprocess.check_output(["otool", "-L", str(path)], text=True,
                                      stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return []
    lines = out.splitlines()[1:]
    deps = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        deps.append(line.split(" (", 1)[0].strip())
    return deps


def _is_brew(path: str) -> bool:
    return path.startswith(HOMEBREW_PREFIXES) and not path.startswith(SYSTEM_PREFIXES)


def _resolve_dep(dep: str) -> Path | None:
    """把 @rpath/... 解析到 Homebrew 的 lib 目录；绝对路径直接返回。"""
    if dep.startswith("@rpath/"):
        name = dep[len("@rpath/"):]
        cands = [Path("/opt/homebrew/lib") / name,
                 Path("/usr/local/lib") / name]
        for base in (Path("/opt/homebrew/opt"), Path("/usr/local/opt")):
            try:
                cands.extend(base.glob(f"*/lib/{name}"))
            except OSError:
                pass
        return next((p for p in cands if p.exists()), None)
    if dep.startswith("@loader_path/"):
        return None
    if _is_brew(dep):
        return Path(dep)
    return None


def collect(libmpv: Path, dest: Path) -> int:
    dest.mkdir(parents=True, exist_ok=True)
    seen: dict[str, str] = {}
    copied = 0

    def visit(src: Path, is_root: bool = False) -> None:
        nonlocal copied
        name = src.name
        if name in seen:
            return
        target = dest / name
        seen[name] = str(target)
        if not target.exists():
            shutil.copy2(src, target)
            copied += 1
        try:
            os.chmod(target, 0o755)
        except OSError:
            pass
        subprocess.run(["install_name_tool", "-id",
                        f"@rpath/{name}" if is_root else f"@loader_path/{name}",
                        str(target)], check=False, stderr=subprocess.DEVNULL)
        for dep in _deps(src):
            dep_path = _resolve_dep(dep)
            if dep_path is None:
                continue
            if not dep_path.exists():
                print(f"  ! missing dependency: {dep}", file=sys.stderr)
                continue
            visit(dep_path, False)
            subprocess.run(["install_name_tool", "-change", dep,
                            f"@loader_path/{dep_path.name}", str(target)],
                           check=False, stderr=subprocess.DEVNULL)

    visit(libmpv, True)
    return copied


def bundle_mpv(app: Path, dest: Path) -> bool:
    src = Path("/opt/homebrew/bin/mpv")
    if not src.exists():
        src = Path("/usr/local/bin/mpv")
    if not src.exists():
        print("mpv binary not found; app will rely on system mpv", file=sys.stderr)
        return False
    target = app / "Contents" / "MacOS" / "mpv"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)
    os.chmod(target, 0o755)
    for dep in _deps(src):
        dep_path = _resolve_dep(dep)
        if dep_path is None or not dep_path.exists():
            continue
        lib = dest / dep_path.name
        if not lib.exists():
            collect(dep_path, dest)
        subprocess.run(["install_name_tool", "-change", dep,
                        f"@loader_path/../Frameworks/{dep_path.name}", str(target)],
                       check=False, stderr=subprocess.DEVNULL)
    print(f"bundled mpv binary -> {target}")
    return True


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: bundle_libmpv.py <Frameworks-dir> [libmpv-path]", file=sys.stderr)
        return 2
    dest = Path(sys.argv[1])
    app = dest.parent.parent
    candidates = [Path(sys.argv[2])] if len(sys.argv) > 2 else [
        Path("/opt/homebrew/lib/libmpv.2.dylib"),
        Path("/usr/local/lib/libmpv.2.dylib"),
    ]
    lib = next((p for p in candidates if p.exists()), None)
    if lib is None:
        print("libmpv not found; install it with: brew install mpv", file=sys.stderr)
        return 1
    n = collect(lib, dest)
    print(f"bundled libmpv + {n - 1} dependencies into {dest}")
    if (app / "Contents").is_dir():
        bundle_mpv(app, dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
