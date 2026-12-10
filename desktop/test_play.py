"""端到端播放自测：本地 HTTP(Range) 视频 -> Qt 窗口内 mpv -> IPC 字幕控制"""
import os
import re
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

app = QApplication(sys.argv)
mpv = os.path.join(HERE, "mpv", "mpv.exe")
print("mpv exists", os.path.exists(mpv), flush=True)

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