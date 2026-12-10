"""mpv IPC 冒烟测试（Windows 命名管道 / macOS、Linux Unix socket 通用）"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from player import IS_WIN, MpvIPC  # noqa: E402

mpv = shutil.which("mpv") or os.path.join(HERE, "mpv", "mpv.exe")
name = "mctest_%d" % os.getpid()
if IS_WIN:
    endpoint = "\\\\.\\pipe\\" + name
    server = "--input-ipc-server=" + endpoint
else:
    endpoint = os.path.join(tempfile.gettempdir(), name + ".sock")
    server = "--input-ipc-server=" + endpoint
print("mpv:", mpv, flush=True)
print("endpoint:", endpoint, flush=True)
proc = subprocess.Popen([mpv, "--no-terminal", "--idle=yes", "--vo=null", "--ao=null", server],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
ipc = MpvIPC(name, None if IS_WIN else endpoint)
print("IPC 连接:", ipc.ok, flush=True)
print("mpv 版本:", ipc.get("mpv-version"), flush=True)
print("设置字幕字号:", ipc.set("sub-font-size", 60), "读回:", ipc.get("sub-font-size"), flush=True)
print("设置 sub-pos:", ipc.set("sub-pos", 80), "读回:", ipc.get("sub-pos"), flush=True)
print("设置 sub-delay:", ipc.set("sub-delay", 0.5), "读回:", ipc.get("sub-delay"), flush=True)
ipc.command("quit")
time.sleep(1)
proc.terminate()
print("DONE", flush=True)
