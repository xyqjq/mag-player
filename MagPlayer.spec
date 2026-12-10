# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包配置：在仓库根目录执行
#   ..\.venv\Scripts\python.exe -m PyInstaller MagPlayer.spec
# 产物：dist\MagPlayer\MagPlayer.exe（onedir）
import shutil
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
APP_DIR = ROOT / "desktop"
NAME = "MagPlayer"

a = Analysis(
    [str(APP_DIR / "main.py")],
    pathex=[str(APP_DIR)],
    binaries=[],
    datas=[(str(APP_DIR / "icon.ico"), ".")],
    hiddenimports=["libtorrent"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(APP_DIR / "icon.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=NAME)

# 把 mpv 一起放进产物目录（存在才复制）
mpv_dir = APP_DIR / "mpv"
if mpv_dir.is_dir():
    target = Path(DISTPATH) / NAME / "mpv"
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(mpv_dir, target)
