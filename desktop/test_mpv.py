import sys, subprocess, time, os
sys.path.insert(0, r"C:\Users\Admin\Doubao\chats\2026-12-10\magnet-player\desktop")
from player import MpvIPC
mpv = r"C:\Users\Admin\Doubao\chats\2026-12-10\magnet-player\desktop\mpv\mpv.exe"
pipe = "mctest_%d" % os.getpid()
proc = subprocess.Popen([mpv, "--no-terminal", "--idle=yes", "--vo=null", "--ao=null",
                         "--input-ipc-server=\\\\.\\pipe\\" + pipe],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
ipc = MpvIPC(pipe)
print("IPC 连接:", ipc.ok, flush=True)
print("mpv 版本:", ipc.get("mpv-version"), flush=True)
print("设置字幕字号:", ipc.set("sub-font-size", 60), "读回:", ipc.get("sub-font-size"), flush=True)
print("设置 sub-pos:", ipc.set("sub-pos", 80), "读回:", ipc.get("sub-pos"), flush=True)
print("设置 sub-delay:", ipc.set("sub-delay", 0.5), "读回:", ipc.get("sub-delay"), flush=True)
ipc.command("quit")
time.sleep(1)
proc.terminate()
print("DONE", flush=True)
