"""端到端播放自测：本地 HTTP(Range) 视频 -> Qt 窗口内 mpv -> IPC 字幕控制"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CLIP = os.path.join(HERE, "_test_clip.mp4")
SRT = os.path.join(HERE, "_test.srt")


def ensure_clip():
    """没有测试片就现生成一个，mac/Linux 不再依赖 Windows 版留下的文件"""
    if os.path.exists(CLIP) and os.path.getsize(CLIP) > 10000:
        return True
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    if not os.path.exists(ffmpeg):
        print("缺少 ffmpeg，无法生成测试片；请先 brew install ffmpeg", flush=True)
        return False
    print("生成测试片", CLIP, flush=True)
    cmd = [ffmpeg, "-v", "error", "-y",
           "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
           "-f", "lavfi", "-i", "sine=frequency=440",
           "-t", "20", "-c:v", "libx264", "-preset", "ultrafast",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", CLIP]
    return subprocess.run(cmd).returncode == 0


if not ensure_clip():
    sys.exit(2)


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        size = os.path.getsize(CLIP)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = int(m.group(2))
                code = 206
        length = max(0, end - start + 1)
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(CLIP, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(262144, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except Exception:
                    return
                left -= len(chunk)

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{port}/clip.mp4"
print("serve", url, flush=True)

with open(SRT, "w", encoding="utf-8") as f:
    f.write("1\n00:00:01,000 --> 00:00:04,000\n第一句测试字幕\n\n"
            "2\n00:00:04,000 --> 00:00:08,000\n第二句测试字幕\n\n")

from player import PlayerDialog  # noqa: E402
from main import find_mpv  # noqa: E402

app = QApplication(sys.argv)
mpv = str(find_mpv())
print("mpv", mpv, "exists", os.path.exists(mpv), flush=True)
if not os.path.exists(mpv):
    print("没有找到 mpv，先 brew install mpv", flush=True)
    sys.exit(2)

dlg = PlayerDialog(mpv, "测试播放", url)
dlg.resize(1000, 620)
dlg.show()
print("dialog shown", flush=True)

state = {}


def step1():
    ipc = dlg.video_widget.ipc
    state["pos1"] = ipc.get("time-pos", -1)
    state["w"] = ipc.get("width", 0)
    state["h"] = ipc.get("height", 0)
    state["fmt"] = ipc.get("video-format", "")
    state["paused"] = ipc.get("pause", None)
    print("5s:", state, flush=True)
    dlg.load_subtitle(SRT)
    dlg.video_widget.ipc.set("sub-font-size", 64)
    dlg.video_widget.ipc.set("sub-pos", 70)
    dlg.video_widget.ipc.set("sub-delay", 0.4)
    dlg.video_widget.ipc.command("seek", 4.5, "absolute")


def step2():
    ipc = dlg.video_widget.ipc
    print("10s: pos=", ipc.get("time-pos", -1),
          "font=", ipc.get("sub-font-size", None),
          "pos=", ipc.get("sub-pos", None),
          "delay=", ipc.get("sub-delay", None),
          "subvis=", ipc.get("sub-visibility", None),
          "sublen=", len(ipc.get("sub-text", "") or ""), flush=True)
    print("PLAYTEST DONE", flush=True)
    dlg.close()
    app.quit()


QTimer.singleShot(5000, step1)
QTimer.singleShot(10000, step2)
QTimer.singleShot(20000, app.quit)
app.exec()
srv.shutdown()
print("exit", flush=True)