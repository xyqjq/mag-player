"""内嵌 mpv 播放器：真正的本地播放窗口，不经过浏览器。"""
from __future__ import annotations

import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import Future
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
                               QMessageBox, QProgressDialog, QPushButton, QSlider,
                               QVBoxLayout, QWidget)

TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def mpv_missing_text(mpv_exe: str) -> str:
    """mpv 没找到时的统一说明文案"""
    return ("没找到 mpv 播放内核，播放功能不可用。\n\n"
            f"当前查找位置：{mpv_exe}\n\n"
            "把 mpv.exe（连同它的 dll）放到程序目录的 mpv\\ 子目录下，"
            "或者安装 mpv 并把 mpv 加入 PATH，然后重启本程序。")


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

    注意：Windows 命名管道上如果"一个线程阻塞读 + 另一个线程写"，写会卡死
    （实测 ReadFile 挂起后 WriteFile 不再返回）。所以这里把写和读都放在
    同一个后台线程里串行完成：写一条命令，然后读到对应 request_id 的回复为止。
    """

    def __init__(self, pipe_name: str):
        self.pipe = pipe_name
        self.fd = None
        self.ok = False
        self.dead = False
        self._lock = threading.Lock()
        self._rid = 0
        self._q = queue.Queue()
        path = "\\\\.\\pipe\\" + pipe_name
        for _ in range(100):
            try:
                self.fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
                self.ok = True
                break
            except OSError:
                time.sleep(0.1)
        if self.ok:
            threading.Thread(target=self._loop, daemon=True).start()

    # ---- 内部：后台串行通道
    def _readline(self, deadline):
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
            if self.fd is not None:
                os.close(self.fd)
        except Exception:
            pass
        self.fd = None
        self.ok = False


class MpvWidget(QWidget):
    """把 mpv 进程渲染到 Qt 窗口里"""

    failed = Signal(str)
    dbl = Signal()      # 双击画面
    clicked = Signal()  # 单击画面

    def __init__(self, mpv_exe: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setMouseTracking(True)
        self.setAutoFillBackground(True)
        self.mpv_exe = mpv_exe
        self.proc = None
        self.ipc = None
        self.pipe_name = f"magnetcinema_{os.getpid()}_{int(time.time()*1000)%100000}"

    def start(self, url: str) -> bool:
        hwnd = int(self.winId())
        args = [
            self.mpv_exe,
            f"--wid={hwnd}",
            "--no-terminal",
            "--idle=yes",
            "--force-window=yes",
            "--osc=no",
            "--osd-level=0",
            "--keep-open=no",
            "--really-quiet",
            "--input-default-bindings=no",
            "--input-vo-keyboard=no",
            "--hwdec=auto-safe",
            "--cache=yes",
        ]
        # 边下边播（本地 http 流）时把缓存加大，避免一卡一卡或者干脆不出画面
        if url.lower().startswith("http"):
            args += [
                "--cache-secs=40",
                "--demuxer-readahead-secs=40",
                "--demuxer-max-bytes=128MiB",
                "--demuxer-max-back-bytes=32MiB",
                "--network-timeout=90",
                "--stream-lavf-o=reconnect=1,reconnect_streamed=1",
            ]
        args += [
            f"--input-ipc-server=\\\\.\\pipe\\{self.pipe_name}",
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
        self.ipc = MpvIPC(self.pipe_name)
        if not self.ipc.ok:
            self.failed.emit("播放内核没有响应（可能被杀毒软件拦了）")
        return True

    def mouseDoubleClickEvent(self, e):
        self.dbl.emit()
        e.accept()

    def mousePressEvent(self, e):
        self.clicked.emit()
        super().mousePressEvent(e)

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None and self.ipc and self.ipc.ok)

    def stop(self):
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


class PlayerDialog(QDialog):
    """播放窗口：画面 + 控制条 + 字幕面板"""

    def __init__(self, mpv_exe: str, title: str, url: str, sub_candidates=None,
                 on_report=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1100, 700)
        self.setAcceptDrops(True)
        self.on_report = on_report
        self.sub_path = ""
        self.sub_cues = []
        self.video_widget = MpvWidget(mpv_exe, self)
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
        for name in ("微软雅黑", "Microsoft YaHei", "思源黑体", "Noto Sans CJK SC",
                     "宋体", "SimSun", "黑体", "SimHei", "楷体", "KaiTi",
                     "Arial", "Segoe UI", "Tahoma"):
            fonts.append(name)
        self.cmb_font.addItems(fonts)
        self.cmb_font.addItem("系统默认")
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

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        root.addWidget(self.video_widget, 1)
        root.addWidget(self.lbl_tip)
        root.addWidget(self.ctrl)
        root.addWidget(self.panel)
        root.addWidget(self.audio_panel)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(400)
        self.last_report = 0
        self.url = url
        self._open_t = time.time()
        self._warned = False
        self._fs_active = False
        self._normal_geo = None
        self._hide_t = QTimer(self)
        self._hide_t.setSingleShot(True)
        self._hide_t.timeout.connect(self._fs_hide_ui)
        self.video_widget.dbl.connect(self.toggle_fullscreen)
        self.video_widget.clicked.connect(self._fs_click)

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
    SUB_EXT = (".srt", ".vtt", ".ass", ".ssa")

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
        self.lbl_tip.setText(msg)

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
        self._fs_active = False
        self._hide_t.stop()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, False)
        self.showNormal()
        if self._normal_geo is not None:
            self.setGeometry(self._normal_geo)
        self.ctrl.setVisible(True)
        self.lbl_tip.setVisible(True)
        self._fs_show_toast("")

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
            self, "选择字幕文件", "", "字幕 (*.srt *.vtt *.ass *.ssa);;所有文件 (*.*)")
        if path:
            self.load_subtitle(path)

    def auto_subtitle(self):
        if not self.sub_candidates:
            self.lbl_tip.setText("下载目录里没找到和视频同名的字幕")
            return
        self.load_subtitle(self.sub_candidates[0])

    def load_subtitle(self, path):
        self.sub_path = path
        self.video_widget.ipc.command("sub-add", path, "select")
        try:
            raw = Path(path).read_bytes()
            for enc in ("utf-8-sig", "utf-8", "gbk", "big5"):
                try:
                    txt = raw.decode(enc)
                    break
                except Exception:
                    txt = ""
            self.sub_cues = parse_srt_text(txt)
        except Exception:
            self.sub_cues = []
        self.lbl_tip.setText(f"字幕：{os.path.basename(path)}（{len(self.sub_cues)} 条）")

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
            QTimer.singleShot(0, lambda: self._translate_done(dlg, ok, msg, out))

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
            return
        if getattr(self, "_poll_busy", False):
            return
        self._poll_busy = True
        ipc = self.video_widget.ipc

        def work():
            try:
                pos = ipc.get("time-pos", 0) or 0
                dur = ipc.get("duration", 0) or 0
            except Exception:
                pos, dur = 0, 0
            QTimer.singleShot(0, lambda: self._apply_poll(pos, dur))

        threading.Thread(target=work, daemon=True).start()

    def _apply_poll(self, pos, dur):
        self._poll_busy = False
        self.lbl_time.setText(f"{fmt(pos)} / {fmt(dur)}")
        if dur > 0 and not self.slider.isSliderDown():
            self.slider.setValue(int(pos * 1000 / dur))
        if not self._subs_done and self.sub_candidates and dur > 0:
            self._subs_done = True
            self.load_subtitle(self.sub_candidates[0])
        now = time.time()
        if not self._warned and now - self._open_t > 12:
            if dur > 0 and pos < 0.3:
                self._warned = True
                self.lbl_tip.setText("12 秒了还没出画面：可能是这个种子暂时没数据，或者显卡解码不对 —— "
                                     "点右下角「独立窗口」可以换一种播放方式试试。")
            elif dur <= 0:
                self._warned = True
                self.lbl_tip.setText("还在等第一个数据包（网上没人给这个文件传数据时会一直等）—— "
                                     "可以让它多下一会儿，或者点「独立窗口」看是不是同样卡住。")
        if self.on_report and dur > 0 and pos > 3 and now - self.last_report > 10:
            self.last_report = now
            try:
                self.on_report(pos, dur, self.sub_path)
            except Exception:
                pass

    def closeEvent(self, e):
        try:
            if self.on_report:
                ipc = self.video_widget.ipc
                pos = ipc.get("time-pos", 0) or 0
                dur = ipc.get("duration", 0) or 0
                if dur > 0 and pos > 3:
                    self.on_report(pos, dur, self.sub_path)
        except Exception:
            pass
        self.timer.stop()
        self.video_widget.stop()
        super().closeEvent(e)


def fmt(sec) -> str:
    sec = max(0, int(sec or 0))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
