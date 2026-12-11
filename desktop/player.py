"""内嵌 mpv 播放器：真正的本地播放窗口，不经过浏览器。"""
from __future__ import annotations

import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QMessageBox, QProgressDialog, QPushButton, QSlider,
                               QVBoxLayout, QWidget)

from media_formats import SUB_EXT as MEDIA_SUB_EXT, subtitle_filter

TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"


def mpv_missing_text(mpv_exe: str) -> str:
    """mpv 没找到时的统一说明文案"""
    if IS_MAC:
        hint = ("macOS 可以用 Homebrew 安装：brew install mpv；"
                "也可以把 mpv 可执行文件放到程序目录的 mpv/ 子目录下。")
    elif IS_WIN:
        hint = ("把 mpv.exe（连同它的 dll）放到程序目录的 mpv\\ 子目录下，"
                "或者安装 mpv 并把 mpv 加入 PATH。")
    else:
        hint = "安装 mpv（如 sudo apt install mpv），或把 mpv 放到程序目录的 mpv/ 子目录下。"
    return ("没找到 mpv 播放内核，播放功能不可用。\n\n"
            f"当前查找位置：{mpv_exe}\n\n"
            f"{hint}\n然后重启本程序。")


STREAM_URL_RE = re.compile(r"^https?://[^/]+/s/([0-9A-Za-z]+)/(\d+)")


def engine_for_url(url: str):
    """从本地流媒体地址反查引擎和 key/index；本地文件/外部地址返回 (None, None, None)。

    engine 是全局单例（engine.active_engine），这样不用改 main.py 传参。
    """
    try:
        m = STREAM_URL_RE.match(str(url or ""))
        if not m:
            return None, None, None
        from engine import active_engine
        eng = active_engine()
        if eng is None:
            return None, None, None
        return eng, m.group(1), int(m.group(2))
    except Exception:
        return None, None, None


def humanize_playback_error(msg: str, streaming: bool) -> str:
    """把播放器错误翻译成人话（边下边播时优先提示来源问题，不丢原始信息）。"""
    text = str(msg or "").strip()
    low = text.lower()
    if not streaming:
        return text or "播放失败，请稍后再试。"
    if any(k in low for k in ("timeout", "timed out", "network", "connection",
                              "unable", "error", "failed", "eof", "unexpected",
                              "中断", "失败", "超时", "网络", "断开")):
        return ("这一段暂时没有可用来源，下载器仍在寻找，请稍候或换个时间点。"
                "（也可以拖进度条跳过这一段）")
    if not text:
        return "这一段暂时没有可用来源，下载器仍在寻找，请稍候或换个时间点。"
    return text


def parse_srt_text(txt: str):
    """返回 [(start_ms, end_ms, text)]，兼容 srt / vtt"""
    cues = []
    t = txt.replace("\r\n", "\n").replace("\r", "\n")
    if t.startswith("\ufeff"):
        t = t[1:]
    lines = t.split("\n")
    i = 0
    while i < len(lines):
        m = TIME_RE.search(lines[i])
        if not m:
            i += 1
            continue
        def ms(h, mi, s, frac):
            f = int(frac) * (100 if len(frac) == 1 else 10 if len(frac) == 2 else 1)
            return ((int(h) * 60 + int(mi)) * 60 + int(s)) * 1000 + f
        start = ms(*m.group(1, 2, 3, 4))
        end = ms(*m.group(5, 6, 7, 8))
        i += 1
        buf = []
        while i < len(lines) and lines[i].strip():
            buf.append(lines[i].strip())
            i += 1
        text = re.sub(r"<[^>]*>", "", "\n".join(buf)).strip()
        text = re.sub(r"\{\\[^}]*\}", "", text)
        if end > start:
            cues.append((start, end, text))
    return cues


class MpvIPC:
    """和 mpv 的 JSON IPC 通信。

    Windows 走命名管道；macOS / Linux 走 Unix domain socket（mpv 的
    --input-ipc-server 在 POSIX 上就是普通 socket 文件）。

    注意：Windows 命名管道上如果"一个线程阻塞读 + 另一个线程写"，写会卡死
    （实测 ReadFile 挂起后 WriteFile 不再返回）。所以这里把写和读都放在
    同一个后台线程里串行完成：写一条命令，然后读到对应 request_id 的回复为止。
    """

    def __init__(self, pipe_name: str, endpoint: str | None = None):
        self.pipe = pipe_name
        self.endpoint = endpoint
        self.fd = None
        self.sock = None
        self._rbuf = b""
        self.ok = False
        self.dead = False
        self._lock = threading.Lock()
        self._rid = 0
        self._q = queue.Queue()
        if IS_WIN:
            self._connect_pipe()
        else:
            self._connect_unix(endpoint or pipe_name)
        if self.ok:
            threading.Thread(target=self._loop, daemon=True).start()

    def _connect_pipe(self):
        path = "\\\\.\\pipe\\" + self.pipe
        for _ in range(100):
            try:
                self.fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
                self.ok = True
                return
            except OSError:
                time.sleep(0.1)

    def _connect_unix(self, path: str):
        for _ in range(100):
            s = None
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(3.0)
                s.connect(path)
                self.sock = s
                self.ok = True
                return
            except OSError:
                try:
                    if s is not None:
                        s.close()
                except Exception:
                    pass
                time.sleep(0.1)

    # ---- 内部：后台串行通道
    def _readline(self, deadline):
        if self.sock is not None:
            while time.time() < deadline:
                i = self._rbuf.find(b"\n")
                if i >= 0:
                    line, self._rbuf = self._rbuf[:i], self._rbuf[i + 1:]
                    return line
                self.sock.settimeout(max(0.05, deadline - time.time()))
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    return None
                except OSError:
                    return None
                if not chunk:
                    return None
                self._rbuf += chunk
            return None
        buf = b""
        while time.time() < deadline:
            try:
                b = os.read(self.fd, 1)
            except OSError:
                return None
            if not b:
                return None
            if b == b"\n":
                return buf
            buf += b
            if len(buf) > 4 * 1024 * 1024:
                return None
        return None

    def _loop(self):
        while not self.dead:
            item = self._q.get()
            if item is None:
                return
            payload, rid, fut = item
            if fut.set_running_or_notify_cancel() is False:
                continue
            try:
                if self.sock is not None:
                    self.sock.sendall(payload)
                else:
                    os.write(self.fd, payload)
            except OSError as e:
                if not fut.done():
                    fut.set_result(("__err__", repr(e)))
                continue
            deadline = time.time() + 3.0
            data = None
            while True:
                line = self._readline(deadline)
                if line is None:
                    break
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8", "ignore"))
                except Exception:
                    continue
                if msg.get("request_id") == rid:
                    data = msg.get("data")
                    break
            if not fut.done():
                fut.set_result(data)

    # ---- 对外
    def command(self, *args, timeout=2.0):
        if not self.ok:
            return None
        with self._lock:
            self._rid += 1
            rid = self._rid
        payload = json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n"
        fut = Future()
        self._q.put((payload, rid, fut))
        try:
            val = fut.result(timeout=timeout + 2.0)
        except Exception:
            return None
        if isinstance(val, tuple) and val and val[0] == "__err__":
            return None
        return val

    def get(self, prop, default=None):
        v = self.command("get_property", prop, timeout=1.2)
        return default if v is None else v

    def set(self, prop, value):
        return self.command("set_property", prop, value)

    def close(self):
        self.dead = True
        self._q.put(None)
        try:
            if self.sock is not None:
                self.sock.close()
        except Exception:
            pass
        self.sock = None
        try:
            if self.fd is not None:
                os.close(self.fd)
        except Exception:
            pass
        self.fd = None
        self.ok = False
        if not IS_WIN and self.endpoint:
            try:
                os.unlink(self.endpoint)
            except OSError:
                pass


class MpvWidget(QWidget):
    """把 mpv 画面渲染到 Qt 窗口里。

    Windows 用 --wid 把 mpv 进程嵌进这个 widget；macOS 用 libmpv 的 render
    API 把画面直接画进 QOpenGLWindow，不需要单独的 mpv 窗口。
    """

    failed = Signal(str)
    dbl = Signal()      # 双击画面
    clicked = Signal()  # 单击画面
    moved = Signal()
    key_pressed = Signal(int)
    dropped = Signal(str)

    def __init__(self, mpv_exe: str, parent=None, title: str = "", settings=None):
        super().__init__(parent)
        self.embedded = IS_WIN or IS_MAC
        if IS_WIN:
            self.setAttribute(Qt.WA_DontCreateNativeAncestors)
            self.setAttribute(Qt.WA_NativeWindow)
        self.setMouseTracking(True)
        self.setAutoFillBackground(True)
        self.mpv_exe = mpv_exe
        self.title = title
        self.settings = settings or {}
        self.proc = None
        self.ipc = None
        self.endpoint = None
        self.pipe_name = f"magnetcinema_{os.getpid()}_{int(time.time()*1000)%100000}"
        self.core = None
        self.gl = None

    def _start_mac_libmpv(self, url: str) -> bool:
        """macOS：libmpv 渲染进 QOpenGLWindow，音频/字幕/进度都走同一个句柄。"""
        try:
            from libmpv_player import MpvCore, MpvRenderWidget
            core = MpvCore(self.title, self.settings)
        except Exception as e:
            self.failed.emit("单窗口播放初始化失败：" + str(e))
            return False
        self.core = core
        self.ipc = core
        self.gl = MpvRenderWidget(core, self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.gl)
        self.gl.failed.connect(self.failed.emit)
        self.gl.clicked.connect(self.clicked.emit)
        self.gl.dbl.connect(self.dbl.emit)
        self.gl.moved.connect(self.moved.emit)
        self.gl.key_pressed.connect(self.key_pressed.emit)
        self.gl.dropped.connect(self.dropped.emit)
        self.gl.ready.connect(lambda: core.load(url))
        self.setAutoFillBackground(False)
        return True

    def start(self, url: str) -> bool:
        if IS_MAC:
            return self._start_mac_libmpv(url)
        args = [
            self.mpv_exe,
            "--no-terminal",
            "--idle=yes",
            "--force-window=yes",
            "--keep-open=no",
            "--really-quiet",
            "--hwdec=auto-safe",
            "--cache=yes",
        ]
        if self.settings.get("hdr_tone_mapping", True):
            args += ["--tone-mapping=auto", "--hdr-compute-peak=yes",
                     "--target-colorspace-hint=yes"]
        else:
            args += ["--tone-mapping=clip", "--hdr-compute-peak=no",
                     "--target-colorspace-hint=no"]
        if self.settings.get("audio_passthrough", False):
            args.append("--audio-spdif=ac3,eac3,dts,dts-hd,truehd")
        if self.settings.get("audio_exclusive", False):
            args.append("--audio-exclusive=yes")
        if IS_WIN:
            args[1:1] = [f"--wid={int(self.winId())}", "--osc=no", "--osd-level=0",
                         "--input-default-bindings=no", "--input-vo-keyboard=no"]
            endpoint = "\\\\.\\pipe\\" + self.pipe_name
        else:
            # POSIX：mpv 在独立窗口播放，IPC 用 Unix domain socket
            endpoint = str(Path(tempfile.gettempdir()) / f"{self.pipe_name}.sock")
            self.endpoint = endpoint
            try:
                os.unlink(endpoint)
            except OSError:
                pass
            args += [
                "--osc=yes",              # 独立窗口时给用户 mpv 自带的控制条
                "--osd-level=1",
                "--title=" + (self.title or "MagPlayer"),
                "--autofit=1100x620",
                "--geometry=+80+60",
            ]
        # 边下边播（本地 http 流）时把缓存加大，避免一卡一卡或者干脆不出画面
        if url.lower().startswith("http"):
            if IS_MAC:
                # macOS 的 mpv 独立窗口：缓存别贪大，不然会等几十秒才出画面
                args += [
                    "--cache-secs=6",
                    "--demuxer-readahead-secs=6",
                    "--demuxer-max-bytes=64MiB",
                    "--demuxer-max-back-bytes=16MiB",
                ]
            else:
                # Windows/Linux 保持 2.4/2.5 原来的缓存参数，避免改变旧行为
                args += [
                    "--cache-secs=40",
                    "--demuxer-readahead-secs=40",
                    "--demuxer-max-bytes=128MiB",
                    "--demuxer-max-back-bytes=32MiB",
                ]
            args += [
                "--network-timeout=90",
                "--stream-lavf-o=reconnect=1,reconnect_streamed=1",
            ]
        args += [
            f"--input-ipc-server={endpoint}",
            "--sub-auto=fuzzy",
            "--sub-font-size=48",
            "--sub-border-size=2.2",
            "--sub-shadow-offset=1",
            "--save-position-on-quit=no",
            url,
        ]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            self.failed.emit(f"启动播放内核失败：{e}")
            return False
        self.ipc = MpvIPC(self.pipe_name, self.endpoint)
        if not self.ipc.ok:
            self.failed.emit("播放内核没有响应（可能被杀毒软件拦了）")
        return True

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.embedded:
            return
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#070b10"))
        p.setPen(QColor("#7f93aa"))
        f = QFont()
        f.setPointSize(15)
        p.setFont(f)
        p.drawText(self.rect().adjusted(24, 24, -24, -24), Qt.AlignCenter,
                   "视频在独立的 mpv 窗口播放\n\n"
                   "这个窗口是遥控器：进度 / 字幕 / 音轨 / 全屏")

    def mouseDoubleClickEvent(self, e):
        self.dbl.emit()
        e.accept()

    def mousePressEvent(self, e):
        self.clicked.emit()
        super().mousePressEvent(e)

    def alive(self) -> bool:
        if IS_MAC:
            return bool(self.core and self.core.alive())
        return bool(self.proc and self.proc.poll() is None and self.ipc and self.ipc.ok)

    def stop(self):
        if IS_MAC:
            core, self.core = self.core, None
            try:
                if core:
                    core.quit()
            except Exception:
                pass
            try:
                if self.gl:
                    self.gl.cleanup()
            except Exception:
                pass
            if core:
                # 给后台 poll 线程一点时间退出，再销毁 mpv 句柄
                QTimer.singleShot(250, core.terminate)
            return
        try:
            if self.ipc:
                self.ipc.command("quit")
        except Exception:
            pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass
        try:
            if self.ipc:
                self.ipc.close()
        except Exception:
            pass


class PlayerDialog(QDialog):
    """播放窗口：画面 + 控制条 + 字幕面板"""

    polled = Signal(float, float, object, object, object, object, object)
    translated = Signal(object, bool, str, str)
    ended = Signal()
    failed = Signal(str)

    def __init__(self, mpv_exe: str, title: str, url: str, sub_candidates=None,
                 on_report=None, parent=None, settings=None, on_closed=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1100, 700)
        self.setAcceptDrops(True)
        self.on_report = on_report
        self.on_closed = on_closed
        self._closed = False
        self.settings = settings or {}
        self.sub_path = ""
        self.sub_cues = []
        self.video_widget = MpvWidget(mpv_exe, self, title=title, settings=self.settings)
        self.video_widget.failed.connect(self._on_fail)

        self.ctrl = QWidget()          # 控制条容器：全屏时整块隐藏
        bar = QHBoxLayout(self.ctrl)
        bar.setContentsMargins(0, 0, 0, 0)
        self.btn_play = QPushButton("暂停")
        self.btn_play.setObjectName("primary")
        self.btn_play.setFixedWidth(74)
        self.btn_play.clicked.connect(self.toggle_pause)
        self.lbl_time = QLabel("00:00 / 00:00")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderReleased.connect(self._seek)
        self.cmb_speed = QComboBox()
        self.cmb_speed.addItems(["0.75x", "1.0x", "1.25x", "1.5x", "2.0x"])
        self.cmb_speed.setCurrentText("1.0x")
        self.cmb_speed.currentTextChanged.connect(self._set_speed)
        self.btn_font_down = QPushButton("A-")
        self.btn_font_down.setObjectName("ghost")
        self.btn_font_down.setFixedWidth(46)
        self.btn_font_down.setToolTip("字幕字号减小")
        self.btn_font_down.clicked.connect(lambda: self.font_size(-2))
        self.btn_font_up = QPushButton("A+")
        self.btn_font_up.setObjectName("ghost")
        self.btn_font_up.setFixedWidth(46)
        self.btn_font_up.setToolTip("字幕字号加大")
        self.btn_font_up.clicked.connect(lambda: self.font_size(2))
        self.btn_sub = QPushButton("字幕 / 设置")
        self.btn_sub.setObjectName("ghost")
        self.btn_sub.clicked.connect(self._toggle_panel)
        self.btn_pop = QPushButton("独立窗口")
        self.btn_pop.setObjectName("ghost")
        self.btn_pop.setToolTip("万一这里黑屏，用 mpv 自己的窗口放同一个流")
        self.btn_pop.clicked.connect(self.open_external)
        self.btn_pop.setVisible(not IS_MAC)
        self.btn_audio = QPushButton("音效")
        self.btn_audio.setObjectName("ghost")
        self.btn_audio.clicked.connect(self._toggle_audio_panel)
        self.btn_fs = QPushButton("全屏")
        self.btn_fs.setObjectName("ghost")
        self.btn_fs.clicked.connect(self._fullscreen)
        bar.addWidget(self.btn_play)
        bar.addWidget(self.lbl_time)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.cmb_speed)
        bar.addWidget(self.btn_font_down)
        bar.addWidget(self.btn_font_up)
        bar.addWidget(self.btn_sub)
        bar.addWidget(self.btn_audio)
        bar.addWidget(self.btn_pop)
        bar.addWidget(self.btn_fs)

        self.panel = QWidget()
        pl = QGridLayout(self.panel)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setHorizontalSpacing(6)
        pl.setVerticalSpacing(4)
        items = [
            ("选字幕 / 拖入", self.pick_subtitle),
            ("自动匹配", self.auto_subtitle),
            ("字幕开关", self.toggle_sub),
            ("字号 A-", lambda: self.font_size(-2)),
            ("字号 A+", lambda: self.font_size(2)),
            ("换色", self.cycle_color),
            ("字幕上移", lambda: self.sub_pos(4)),
            ("字幕下移", lambda: self.sub_pos(-4)),
            ("早0.5s", lambda: self.sub_delay(-0.5)),
            ("晚0.5s", lambda: self.sub_delay(0.5)),
            ("对齐当前句", self.align_cue),
            ("翻译成中文", self.translate_sub),
        ]
        for i, (text, fn) in enumerate(items):
            b = QPushButton(text)
            b.setMinimumWidth(96)
            b.clicked.connect(fn)
            b.setObjectName("ghost")
            pl.addWidget(b, i // 6, i % 6)

        # 字体 / 描边（mpv 的 sub-font、sub-border-size）
        lab_f = QLabel("字体")
        lab_f.setObjectName("dim")
        pl.addWidget(lab_f, 2, 0)
        self.cmb_font = QComboBox()
        self.cmb_font.setMinimumWidth(180)
        fonts = []
        if IS_MAC:
            fonts += ["PingFang SC", "Hiragino Sans GB", "Heiti SC", "Songti SC", "STHeiti"]
        for name in ("微软雅黑", "Microsoft YaHei", "思源黑体", "Noto Sans CJK SC",
                     "宋体", "SimSun", "黑体", "SimHei", "楷体", "KaiTi",
                     "Arial", "Segoe UI", "Tahoma"):
            if name not in fonts:
                fonts.append(name)
        self.cmb_font.addItems(fonts)
        self.cmb_font.addItem("系统默认")
        if IS_MAC:
            self.cmb_font.setCurrentText("PingFang SC")
        self.cmb_font.currentTextChanged.connect(self.set_sub_font)
        pl.addWidget(self.cmb_font, 2, 1, 1, 3)

        lab_b = QLabel("描边")
        lab_b.setObjectName("dim")
        pl.addWidget(lab_b, 2, 4)
        self.cmb_border = QComboBox()
        for txt, val in (("无", 0.0), ("细", 1.2), ("中", 2.2), ("粗", 3.2)):
            self.cmb_border.addItem("描边 " + txt, val)
        self.cmb_border.setCurrentIndex(2)
        self.cmb_border.currentIndexChanged.connect(self.set_sub_border)
        pl.addWidget(self.cmb_border, 2, 5)
        self.panel.setVisible(False)

        # ---------------- 音效 / 音轨
        self.audio_presets = [
            ("原声", ""),
            ("影院环绕", "extrastereo=m=2.2"),
            ("低音增强", "bass=g=6:f=110"),
            ("人声清晰", "treble=g=4,equalizer=f=1800:width_type=o:width=1.4:g=3"),
            ("夜间均衡", "dynaudnorm=f=250:g=15:p=0.9"),
        ]
        self.audio_name = "原声"
        self.audio_panel = QWidget()
        al = QHBoxLayout(self.audio_panel)
        al.setContentsMargins(0, 0, 0, 0)
        lab_track = QLabel("音轨")
        lab_track.setObjectName("dim")
        al.addWidget(lab_track)
        self.cmb_aid = QComboBox()
        self.cmb_aid.setMinimumWidth(230)
        self._aid_map = []
        self.cmb_aid.currentIndexChanged.connect(self._pick_audio_track)
        al.addWidget(self.cmb_aid)
        al.addSpacing(10)
        lab_fx = QLabel("音效")
        lab_fx.setObjectName("dim")
        al.addWidget(lab_fx)
        for name, _af in self.audio_presets:
            b = QPushButton(name)
            b.setObjectName("ghost")
            b.clicked.connect(lambda _=False, n=name: self.set_audio_preset(n))
            al.addWidget(b)
        al.addStretch(1)
        self.audio_panel.setVisible(False)

        self.lbl_tip = QLabel("")
        self.lbl_tip.setStyleSheet("color:#9aa7b8;font-size:11px;")

        # 边下边播状态条：半透明深底白字，顶部一行，窗口缩放/全屏时都跟着布局可见
        self.lbl_buf = QLabel("")
        self.lbl_buf.setWordWrap(True)
        self.lbl_buf.setAlignment(Qt.AlignCenter)
        self.lbl_buf.setStyleSheet(
            "QLabel{background-color:rgba(10,14,20,225);color:#f4f7fc;"
            "border:0;border-radius:6px;padding:7px 14px;font-size:14px;}")
        self.lbl_buf.setVisible(False)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        root.addWidget(self.lbl_buf)
        root.addWidget(self.video_widget, 1)
        root.addWidget(self.lbl_tip)
        root.addWidget(self.ctrl)
        root.addWidget(self.panel)
        root.addWidget(self.audio_panel)

        # 边下边播状态条用的引擎/位置状态（只读，不阻塞界面线程）
        self._eng, self._eng_key, self._eng_idx = engine_for_url(url)
        self._mpv_pfc = None       # mpv paused-for-cache
        self._mpv_bufs = None      # mpv cache-buffering-state（0-100）
        self._mpv_paused = False
        self._buf_last_pos = -1.0
        self._buf_stall_t = time.time()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(400)
        self.buf_timer = QTimer(self)
        self.buf_timer.timeout.connect(self._tick_buf_label)
        self.buf_timer.start(500)
        # 后台线程不能直接碰界面，统一用信号排队回主线程
        self.polled.connect(self._apply_poll)
        self.translated.connect(self._translate_done)
        self.last_report = 0
        self.url = url
        self._open_t = time.time()
        self._warned = False
        self._last_pos = 0.0
        self._last_dur = 0.0
        self._seen_playback = False
        self._terminal_sent = False
        self._closing = False
        self._fs_active = False
        self._normal_geo = None
        self._hide_t = QTimer(self)
        self._hide_t.setSingleShot(True)
        self._hide_t.timeout.connect(self._fs_hide_ui)
        self.video_widget.dbl.connect(self.toggle_fullscreen)
        self.video_widget.clicked.connect(self._fs_click)
        self.video_widget.moved.connect(self._fs_mouse_move)
        self.video_widget.key_pressed.connect(self._on_video_key)
        self.video_widget.dropped.connect(self._on_video_drop)

        for key, fn in ((Qt.Key_Space, self.toggle_pause),
                        (Qt.Key_F, self.toggle_fullscreen),
                        (Qt.Key_Escape, self._leave_fullscreen),
                        (Qt.Key_Left, lambda: self._seek_rel(-10)),
                        (Qt.Key_Right, lambda: self._seek_rel(10))):
            QShortcut(QKeySequence(key), self).activated.connect(fn)

        self._subs_done = False
        self.sub_candidates = sub_candidates or []
        if not self.video_widget.start(url):
            return
        self.font_size(0)  # 触发一次默认样式

    # ---------------- 独立窗口兜底
    def open_external(self):
        if IS_MAC and getattr(self.video_widget, "embedded", False):
            self.lbl_tip.setText("当前已经是单窗口内嵌播放")
            return
        if not IS_WIN:
            self.lbl_tip.setText("macOS 版画面本来就在独立的 mpv 窗口里")
            return
        try:
            import subprocess
            args = [self.video_widget.mpv_exe, "--force-window=yes", "--osc=yes",
                    "--keep-open=no", "--sub-auto=fuzzy"]
            if self.url.lower().startswith("http"):
                args += ["--cache=yes", "--cache-secs=40", "--demuxer-max-bytes=128MiB",
                         "--network-timeout=90"]
            args.append(self.url)
            subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.lbl_tip.setText("已用独立窗口打开同一个视频（外面那个 mpv 窗口）")
        except Exception as e:
            self.lbl_tip.setText("打开独立窗口失败：" + str(e))

    # ---------------- 拖入字幕
    SUB_EXT = tuple(sorted(MEDIA_SUB_EXT))

    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls():
            for u in md.urls():
                if u.toLocalFile().lower().endswith(self.SUB_EXT):
                    e.acceptProposedAction()
                    return

    def dragMoveEvent(self, e):
        e.acceptProposedAction()

    def dropEvent(self, e):
        subs = [u.toLocalFile() for u in e.mimeData().urls()
                if u.toLocalFile().lower().endswith(self.SUB_EXT)]
        if subs:
            self.load_subtitle(subs[0])
            self.lbl_tip.setText(f"已挂上字幕：{os.path.basename(subs[0])}")

    # ---------------- 基础控制
    def _on_fail(self, msg):
        msg = humanize_playback_error(msg, self._eng is not None)
        self.lbl_tip.setText(msg)
        if self._eng is not None:
            # 边下边播失败：状态条常驻人话提示，别只留一个英文错误框
            self._show_buf(msg, force=True)
        if not self._terminal_sent and not self._closing:
            self._terminal_sent = True
            self.timer.stop()
            self.buf_timer.stop()
            self.failed.emit(msg)

    def toggle_pause(self):
        if not self.video_widget.alive():
            return
        paused = self.video_widget.ipc.get("pause", False)
        self.video_widget.ipc.set("pause", not paused)
        self.btn_play.setText("播放" if not paused else "暂停")

    def _seek(self):
        dur = self.video_widget.ipc.get("duration", 0) or 0
        if dur <= 0:
            return
        pos = dur * self.slider.value() / 1000.0
        self.video_widget.ipc.command("seek", pos, "absolute")

    def _seek_rel(self, sec):
        self.video_widget.ipc.command("seek", sec, "relative")

    def _set_speed(self, txt):
        try:
            self.video_widget.ipc.set("speed", float(txt.replace("x", "")))
        except Exception:
            pass

    def _fullscreen(self):
        self.toggle_fullscreen()

    # ---------------- 全屏 / 隐藏功能栏
    def toggle_fullscreen(self):
        if self._fs_active:
            self._leave_fullscreen()
        else:
            self.enter_fullscreen()

    def enter_fullscreen(self):
        if self._fs_active:
            return
        if IS_MAC and not getattr(self.video_widget, "embedded", False):
            # macOS 旧的双窗口模式：全屏的是 mpv 独立窗口，遥控器先最小化
            self._fs_active = True
            self._normal_geo = self.geometry()
            if self.video_widget.ipc:
                self.video_widget.ipc.set("fullscreen", True)
                self.video_widget.ipc.command("show-text", "全屏播放中：按 Esc 或 F 退出", 3000)
            self.showMinimized()
            return
        self._normal_geo = self.geometry()
        self._fs_active = True
        self._fs_enter_t = time.time()
        self._fs_cursor = None
        self.panel.setVisible(False)
        self.audio_panel.setVisible(False)
        self.ctrl.setVisible(False)
        self.lbl_tip.setVisible(False)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.showFullScreen()
        self._fs_show_toast("全屏播放中：点一下画面出控制条，双击或按 Esc 退出全屏")
        QTimer.singleShot(4200, self._fs_toast_off)

    def _leave_fullscreen(self):
        if not self._fs_active:
            return
        if IS_MAC and not getattr(self.video_widget, "embedded", False):
            self._fs_active = False
            try:
                if self.video_widget.ipc:
                    self.video_widget.ipc.set("fullscreen", False)
            except Exception:
                pass
            self.showNormal()
            self.raise_()
            self.activateWindow()
            return
        self._fs_active = False
        self._hide_t.stop()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, False)
        self.showNormal()
        if self._normal_geo is not None:
            self.setGeometry(self._normal_geo)
        self.ctrl.setVisible(True)
        self.lbl_tip.setVisible(True)
        self._fs_show_toast("")

    def _fs_mouse_move(self):
        if self._fs_active and not self.ctrl.isVisible():
            self.ctrl.setVisible(True)
        if self._fs_active:
            self._hide_t.start(4000)

    def _on_video_drop(self, path):
        if path.lower().endswith(self.SUB_EXT):
            self.load_subtitle(path)
            self.lbl_tip.setText(f"已挂上字幕：{os.path.basename(path)}")

    def _on_video_key(self, key):
        """原生视频窗口拿到键盘时，转发给和 QShortcut 相同的动作。"""
        if key == Qt.Key_Space:
            self.toggle_pause()
        elif key == Qt.Key_F:
            self.toggle_fullscreen()
        elif key == Qt.Key_Escape:
            self._leave_fullscreen()
        elif key == Qt.Key_Left:
            self._seek_rel(-10)
        elif key == Qt.Key_Right:
            self._seek_rel(10)

    def _fs_click(self):
        """全屏时点一下画面：控制条在"隐藏 / 显示 4 秒后自动收"之间切换"""
        if not self._fs_active:
            return
        if time.time() - getattr(self, "_fs_enter_t", 0) < 0.8:
            return
        if self.ctrl.isVisible():
            self.ctrl.setVisible(False)
            self._hide_t.stop()
        else:
            self.ctrl.setVisible(True)
            self._hide_t.start(4000)

    def _fs_hide_ui(self):
        if self._fs_active:
            self.ctrl.setVisible(False)

    def _fs_toast_off(self):
        if self._fs_active:
            self.lbl_tip.setVisible(False)
            self.lbl_tip.setText("")

    def _fs_show_toast(self, text: str):
        self.lbl_tip.setText(text)
        self.lbl_tip.setVisible(bool(text))

    # ---------------- 音效 / 音轨
    def _toggle_audio_panel(self):
        show = not self.audio_panel.isVisible()
        self.audio_panel.setVisible(show)
        if show:
            self.refresh_audio_tracks()

    def refresh_audio_tracks(self):
        ipc = getattr(self.video_widget, "ipc", None)
        if ipc is None or not ipc.ok:
            return
        tracks = ipc.get("track-list", [])
        cur = ipc.get("aid", None)
        self.cmb_aid.blockSignals(True)
        self.cmb_aid.clear()
        self._aid_map = []
        n = 0
        for t in tracks if isinstance(tracks, list) else []:
            if not isinstance(t, dict) or t.get("type") != "audio":
                continue
            n += 1
            aid = t.get("id")
            self._aid_map.append(aid)
            label = f"音轨 {n}"
            lang = str(t.get("lang") or "").strip()
            title = str(t.get("title") or "").strip()
            chans = str(t.get("demux-channels") or t.get("audio-channels") or "").strip()
            cc = t.get("demux-channel-count") or 0
            if lang:
                label += f" · {lang}"
            if title:
                label += f" · {title}"
            if chans:
                label += f" · {chans}"
            if cc in (6, 8) and "杜比" not in label:
                label += " · 多声道"
            self.cmb_aid.addItem(label)
            if aid == cur:
                self.cmb_aid.setCurrentIndex(self.cmb_aid.count() - 1)
        if self.cmb_aid.count() == 0:
            self.cmb_aid.addItem("（这个文件只有一条音轨）")
        self.cmb_aid.blockSignals(False)

    def _pick_audio_track(self, idx):
        ipc = getattr(self.video_widget, "ipc", None)
        if ipc is None or not ipc.ok:
            return
        if not (0 <= idx < len(self._aid_map)):
            return
        aid = self._aid_map[idx]
        if aid is None:
            return
        ipc.set("aid", aid)
        self.lbl_tip.setText(f"已切到音轨 {idx + 1}" + ("（切轨后可能要重新对齐字幕）" if self.sub_cues else ""))

    def set_audio_preset(self, name):
        af = ""
        for n, v in self.audio_presets:
            if n == name:
                af = v
                break
        ipc = getattr(self.video_widget, "ipc", None)
        if ipc is None or not ipc.ok:
            return
        ipc.set("af", af)
        self.audio_name = name
        self.lbl_tip.setText("音效：" + name + ("（未做任何处理）" if not af else ""))

    def _toggle_panel(self):
        show = not self.panel.isVisible()
        self.panel.setVisible(show)
        if self._fs_active:
            return
        # 面板是两行按钮，窗口不够高就把窗口长高，别把按钮切掉；收起来时还原
        extra = self.panel.sizeHint().height() + 6
        if show:
            self._panel_extra = extra
            avail = self.screen().availableGeometry().height() if self.screen() else 1080
            if self.height() + extra <= avail:
                self.resize(self.width(), self.height() + extra)
            else:
                self.resize(self.width(), avail - 40)
        else:
            back = getattr(self, "_panel_extra", 0)
            if back:
                self.resize(self.width(), max(400, self.height() - back))
            self._panel_extra = 0

    # ---------------- 字幕
    def font_size(self, delta):
        cur = int(self.video_widget.ipc.get("sub-font-size", 48) or 48) if self.video_widget.ipc else 48
        cur = max(16, min(120, cur + delta))
        self.video_widget.ipc.set("sub-font-size", cur)
        if delta:
            self.lbl_tip.setText(f"字幕字号 {cur}")

    def set_sub_font(self, name: str):
        ipc = getattr(self.video_widget, "ipc", None)
        if ipc is None or not ipc.ok:
            return
        if name == "系统默认":
            ipc.set("sub-font", "")
            self.lbl_tip.setText("字幕字体：系统默认")
        else:
            ipc.set("sub-font", name)
            self.lbl_tip.setText(f"字幕字体：{name}")

    def set_sub_border(self, i: int):
        ipc = getattr(self.video_widget, "ipc", None)
        if ipc is None or not ipc.ok:
            return
        val = self.cmb_border.itemData(i)
        ipc.set("sub-border-size", float(val or 0))
        self.lbl_tip.setText("字幕描边 " + self.cmb_border.itemText(i).replace("描边 ", ""))

    def sub_pos(self, delta):
        cur = int(self.video_widget.ipc.get("sub-pos", 92) or 92) if self.video_widget.ipc else 92
        cur = max(5, min(150, cur + delta))
        self.video_widget.ipc.set("sub-pos", cur)
        self.lbl_tip.setText(f"字幕位置 {cur}（越小越靠下）")

    CYCLE = ["#FFFFFF", "#FFE066", "#7EF9FF", "#B0FF9B"]
    _color_idx = 0

    def cycle_color(self):
        PlayerDialog._color_idx = (PlayerDialog._color_idx + 1) % len(self.CYCLE)
        c = self.CYCLE[PlayerDialog._color_idx]
        self.video_widget.ipc.set("sub-color", c)
        self.lbl_tip.setText(f"字幕颜色 {c}")

    def sub_delay(self, delta):
        cur = float(self.video_widget.ipc.get("sub-delay", 0) or 0) if self.video_widget.ipc else 0.0
        cur = round(cur + delta, 2)
        self.video_widget.ipc.set("sub-delay", cur)
        self.lbl_tip.setText(f"字幕偏移 {cur:+.2f}s")

    def toggle_sub(self):
        v = bool(self.video_widget.ipc.get("sub-visibility", True))
        self.video_widget.ipc.set("sub-visibility", not v)
        self.lbl_tip.setText("字幕已关闭" if v else "字幕已打开")

    def pick_subtitle(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择字幕文件", "", subtitle_filter())
        if path:
            self.load_subtitle(path)

    def auto_subtitle(self):
        if not self.sub_candidates:
            self.lbl_tip.setText("下载目录里没找到和视频同名的字幕")
            return
        self.load_subtitle(self.sub_candidates[0])

    def load_subtitle(self, path):
        # VobSub 的 .sub 要和同名 .idx 一起用；用户/自动匹配选中 .sub 时
        # 自动换成 .idx，避免 mpv 只拿到没有索引的图形数据。
        p = Path(path)
        if p.suffix.lower() == ".sub":
            idx = p.with_suffix(".idx")
            if idx.is_file():
                p = idx
        bitmap = (p.suffix.lower() in (".sup", ".idx")
                  or (p.suffix.lower() == ".sub" and p.with_suffix(".idx").is_file()))
        self.sub_path = str(p)
        # 文件名和视频相同的时候，mpv 的 sub-auto 可能已经自动加载了同一份字幕；
        # 这时直接切到已有轨道，避免字幕菜单里出现两条一样的。
        already = False
        try:
            tracks = self.video_widget.ipc.get("track-list") or []
            for t in tracks:
                ext = t.get("external-filename")
                if (t.get("type") == "sub" and ext
                        and Path(ext).resolve() == p.resolve()):
                    self.video_widget.ipc.set("sid", t.get("id"))
                    already = True
                    break
        except Exception:
            pass
        if not already:
            self.video_widget.ipc.command("sub-add", str(p), "select")
        if bitmap:
            self.sub_cues = []
            suffix = "，已自动加载" if already else "，由 mpv 渲染"
            self.lbl_tip.setText(f"图形字幕：{p.name}（PGS/VobSub{suffix}）")
            return
        try:
            raw = p.read_bytes()
            for enc in ("utf-8-sig", "utf-8", "gbk", "big5"):
                try:
                    txt = raw.decode(enc)
                    break
                except Exception:
                    txt = ""
            self.sub_cues = parse_srt_text(txt)
        except Exception:
            self.sub_cues = []
        self.lbl_tip.setText(f"字幕：{p.name}（{len(self.sub_cues)} 条{'，已自动加载' if already else ''}）")

    def align_cue(self):
        """时间轴校对：把离当前画面最近的一句的起点对齐到现在"""
        if not self.sub_cues:
            self.lbl_tip.setText("先加载字幕再校对")
            return
        pos = self.video_widget.ipc.get("time-pos", 0) or 0
        now_ms = pos * 1000
        best = min(self.sub_cues, key=lambda c: abs(c[0] - now_ms))
        delay = (now_ms - best[0]) / 1000.0
        self.video_widget.ipc.set("sub-delay", round(delay, 2))
        self.lbl_tip.setText(f"已对齐到当前句（偏移 {delay:+.2f}s）。可再点「早0.5s / 晚0.5s」微调")

    def translate_sub(self):
        if not self.sub_path:
            self.lbl_tip.setText("先加载一个字幕再翻译")
            return
        try:
            from translate import translate_srt
        except Exception as e:
            self.lbl_tip.setText(f"翻译模块不可用：{e}")
            return
        if not self.settings.get("allow_online_translate"):
            ok = QMessageBox.question(
                self, "在线翻译会外发字幕文本",
                "字幕翻译会把每句英文发送到 MyMemory 免费接口（第三方服务器）。\n"
                "可以在「设置 → 播放」里永久允许。这次要发送吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ok != QMessageBox.Yes:
                return
        out = str(Path(self.sub_path).with_suffix("")) + ".zh.srt"
        dlg = QProgressDialog("正在翻译字幕，可能需要一两分钟…", "取消", 0, 100, self)
        dlg.setWindowTitle("字幕翻译")
        dlg.setWindowModality(Qt.WindowModal)
        dlg.show()

        def work():
            try:
                ok, msg = translate_srt(self.sub_path, out)
            except Exception as e:
                ok, msg = False, str(e)
            self.translated.emit(dlg, ok, msg, out)

        threading.Thread(target=work, daemon=True).start()

    def _translate_done(self, dlg, ok, msg, out):
        dlg.close()
        if ok:
            self.load_subtitle(out)
            self.lbl_tip.setText("已生成中文字幕并挂上：" + os.path.basename(out))
        else:
            self.lbl_tip.setText("翻译失败：" + msg)

    # ---------------- 轮询
    # IPC 读在后台线程做：mpv 卡住时 get() 最长等 3.2 秒，不能堵住界面线程
    def _poll(self):
        if not self.video_widget.alive():
            if not IS_WIN and self._fs_active:
                self._leave_fullscreen()
            if self._closing or self._terminal_sent:
                return
            # 播放器已退出：正常播完 → ended；中途退出 → failed
            if (self._seen_playback and self._last_dur > 0
                    and self._last_pos >= self._last_dur - 1.5):
                self._terminal_sent = True
                self.timer.stop()
                self.ended.emit()
            elif self._seen_playback or time.time() - self._open_t > 5:
                self._terminal_sent = True
                self.timer.stop()
                self.failed.emit("播放器意外退出（文件损坏、解码失败或网络中断）")
            return
        if getattr(self, "_poll_busy", False):
            return
        self._poll_busy = True
        ipc = self.video_widget.ipc

        def work():
            try:
                pos = ipc.get("time-pos", 0) or 0
                dur = ipc.get("duration", 0) or 0
                fs = None if (IS_WIN or getattr(self.video_widget, "embedded", False)) \
                    else bool(ipc.get("fullscreen", False))
            except Exception:
                pos, dur, fs = 0, 0, None
            # 边下边播卡住判断：mpv 的 paused-for-cache / cache-buffering-state，
            # 以及 mpv 自己报的 error（有的话直接走失败流程）
            pfc = bufs = paused = err = None
            try:
                pfc = bool(ipc.get("paused-for-cache", False))
                bufs = ipc.get("cache-buffering-state", None)
                paused = bool(ipc.get("pause", False))
                err = ipc.get("error", None)
            except Exception:
                pass
            self.polled.emit(pos, dur, fs, pfc, bufs, paused, err)

        threading.Thread(target=work, daemon=True).start()

    def _apply_poll(self, pos, dur, fs=None, pfc=None, bufs=None, paused=None, err=None):
        self._poll_busy = False
        try:
            pos = float(pos or 0)
            dur = float(dur or 0)
        except (TypeError, ValueError):
            pos, dur = 0.0, 0.0
        self._last_pos, self._last_dur = pos, dur
        if err:
            self._on_fail(str(err))
            return
        if pfc is not None:
            self._mpv_pfc = bool(pfc)
        if paused is not None:
            self._mpv_paused = bool(paused)
        if bufs is not None:
            try:
                self._mpv_bufs = int(bufs)
            except (TypeError, ValueError):
                self._mpv_bufs = None
        self._tick_buf_label()
        if pos > 0.05:
            self._seen_playback = True
        if (not IS_WIN and not getattr(self.video_widget, "embedded", False)
                and fs is False and self._fs_active):
            # 旧双窗口模式：用户在 mpv 窗口里按 Esc/F 退出了全屏，把遥控器恢复出来
            self._leave_fullscreen()
        self.lbl_time.setText(f"{fmt(pos)} / {fmt(dur)}")
        if dur > 0 and not self.slider.isSliderDown():
            self.slider.setValue(int(pos * 1000 / dur))
        if not self._subs_done and self.sub_candidates and dur > 0:
            self._subs_done = True
            self.load_subtitle(self.sub_candidates[0])
        now = time.time()
        if not self._warned and now - self._open_t > 12:
            extra = "" if IS_MAC else " —— 点右下角「独立窗口」可以换一种播放方式试试。"
            if dur > 0 and pos < 0.3:
                self._warned = True
                self.lbl_tip.setText("12 秒了还没出画面：可能是这个种子暂时没数据，或者显卡解码不对" + extra)
            elif dur <= 0:
                self._warned = True
                self.lbl_tip.setText("还在等第一个数据包（网上没人给这个文件传数据时会一直等）—— "
                                     "可以让它多下一会儿" + extra)
        if self.on_report and dur > 0 and pos > 3 and now - self.last_report > 10:
            self.last_report = now
            try:
                self.on_report(pos, dur, self.sub_path)
            except Exception:
                pass

    # ---------------- 边下边播状态条
    def _show_buf(self, text: str, force: bool = False):
        """显示/隐藏顶部的下载状态条；force=True 时不自动收起（用于失败提示）。"""
        if force:
            self._buf_force = True
        elif getattr(self, "_buf_force", False):
            return
        if not text:
            if not self.lbl_buf.isHidden():
                self.lbl_buf.setVisible(False)
            return
        if self.lbl_buf.text() != text:
            self.lbl_buf.setText(text)
        if self.lbl_buf.isHidden():
            self.lbl_buf.setVisible(True)

    def _tick_buf_label(self):
        """每 500ms 判断一次：mpv 在等缓存且播放位置 3 秒没动 → 显示补数据提示。"""
        if self._closing or self._terminal_sent or getattr(self, "_buf_force", False):
            return
        now = time.time()
        pos = float(self._last_pos or 0.0)
        moved = abs(pos - self._buf_last_pos) > 0.25
        if moved:
            self._buf_last_pos = pos
            self._buf_stall_t = now
        elif self._buf_stall_t <= 0:
            self._buf_stall_t = now
        near_end = self._last_dur > 0 and pos >= self._last_dur - 1.0
        if self._mpv_paused or near_end:
            self._show_buf("")
            return
        waiting = bool(self._mpv_pfc) or (self._mpv_bufs is not None and self._mpv_bufs < 100)
        stalled = (not moved) and (now - self._buf_stall_t >= 3.0)
        if self._eng is None or not (waiting or stalled):
            self._show_buf("")
            return
        # 位置前进说明补上了，先不显示；只有真的停住才提示
        if not stalled:
            self._show_buf("")
            return
        try:
            info = self._eng.read_status(self._eng_key)
        except Exception:
            info = {}
        rate = int(info.get("rate") or 0)
        peers = int(info.get("peers") or 0)
        text = "这一段还没下完，正在补 · %s · %d 个源" % (
            human_rate_text(rate), peers)
        if peers <= 0:
            text += "（暂时没连上 peer，下载器还在找，请稍候）"
        self._show_buf(text)

    def closeEvent(self, e):
        self._closing = True
        try:
            self.buf_timer.stop()
        except Exception:
            pass
        try:
            if self.on_report and self._last_dur > 0 and self._last_pos > 3:
                self.on_report(self._last_pos, self._last_dur, self.sub_path)
        except Exception:
            pass
        self.timer.stop()
        self.video_widget.stop()
        if self.on_closed and not self._closed:
            self._closed = True
            try:
                self.on_closed()
            except Exception:
                pass
        super().closeEvent(e)


def human_rate_text(n) -> str:
    n = float(n or 0)
    if n <= 0:
        return "0 KB/s"
    for u in ("B/s", "KB/s", "MB/s", "GB/s"):
        if n < 1024 or u == "GB/s":
            return ("%.0f %s" % (n, u)) if u == "B/s" else ("%.2f %s" % (n, u))
        n /= 1024.0
    return "0 KB/s"


def fmt(sec) -> str:
    sec = max(0, int(sec or 0))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
