"""macOS 单窗口播放：libmpv render API 画进 QOpenGLWindow，再嵌进 Qt 对话框。

Windows 仍走原来的 mpv --wid 嵌入 + 命名管道，不会导入本模块。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import (CFUNCTYPE, POINTER, Structure, Union, byref, c_char_p, c_double,
                    c_int, c_int64, c_void_p, cast)

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QOpenGLContext, QSurfaceFormat
from PySide6.QtOpenGL import QOpenGLWindow
from PySide6.QtWidgets import QWidget, QVBoxLayout

from media_formats import SUB_EXT as MEDIA_SUB_EXT

MPV_FORMAT_NONE = 0
MPV_FORMAT_STRING = 1
MPV_FORMAT_FLAG = 3
MPV_FORMAT_INT64 = 4
MPV_FORMAT_DOUBLE = 5
MPV_FORMAT_NODE = 6
MPV_FORMAT_NODE_ARRAY = 7
MPV_FORMAT_NODE_MAP = 8

MPV_RENDER_PARAM_API_TYPE = 1
MPV_RENDER_PARAM_OPENGL_INIT_PARAMS = 2
MPV_RENDER_PARAM_OPENGL_FBO = 3
MPV_RENDER_PARAM_FLIP_Y = 4
MPV_RENDER_UPDATE_FRAME = 1


class _NodeList(Structure):
    pass


class _Node(Structure):
    pass


class _NodeUnion(Union):
    _fields_ = [("string", c_char_p), ("flag", c_int), ("int64", c_int64),
                ("double_", c_double), ("list", POINTER(_NodeList)), ("ba", c_void_p)]


_Node._fields_ = [("u", _NodeUnion), ("format", c_int)]
_NodeList._fields_ = [("num", c_int), ("values", POINTER(_Node)), ("keys", POINTER(c_char_p))]


class _GLInitParams(Structure):
    _fields_ = [("get_proc_address", c_void_p), ("ctx", c_void_p)]


class _GLFbo(Structure):
    _fields_ = [("fbo", c_int), ("w", c_int), ("h", c_int), ("internal_format", c_int)]


class _RenderParam(Structure):
    _fields_ = [("type", c_int), ("data", c_void_p)]


def find_libmpv() -> str | None:
    """返回 libmpv dylib 路径；找不到返回 None。"""
    env = os.environ.get("MAGNET_LIBMPV")
    roots = []
    if env:
        roots.append(env)
    here = os.path.dirname(os.path.abspath(__file__))
    for base in (getattr(sys, "_MEIPASS", ""), os.path.dirname(here),
                 os.path.dirname(os.path.dirname(here))):
        if base:
            roots += [os.path.join(base, "libmpv.2.dylib"),
                      os.path.join(base, "Frameworks", "libmpv.2.dylib"),
                      os.path.join(base, "lib", "libmpv.2.dylib")]
    roots += [
        "/opt/homebrew/lib/libmpv.2.dylib",
        "/usr/local/lib/libmpv.2.dylib",
        "/opt/homebrew/opt/mpv/lib/libmpv.2.dylib",
    ]
    for p in roots:
        if p and os.path.exists(p):
            return p
    return None


class MpvCore:
    """libmpv 句柄；对外提供和 MpvIPC 相同的 get/set/command 接口。"""

    _lib = None
    _lib_path = ""

    @classmethod
    def library(cls):
        if cls._lib is not None:
            return cls._lib
        path = find_libmpv()
        if not path:
            raise RuntimeError("没找到 libmpv.2.dylib（可执行 brew install mpv）")
        lib = ctypes.CDLL(path)
        lib.mpv_create.restype = c_void_p
        lib.mpv_initialize.argtypes = [c_void_p]
        lib.mpv_initialize.restype = c_int
        lib.mpv_terminate_destroy.argtypes = [c_void_p]
        lib.mpv_set_option_string.argtypes = [c_void_p, c_char_p, c_char_p]
        lib.mpv_set_option_string.restype = c_int
        lib.mpv_set_property_string.argtypes = [c_void_p, c_char_p, c_char_p]
        lib.mpv_set_property_string.restype = c_int
        lib.mpv_set_property.argtypes = [c_void_p, c_char_p, c_int, c_void_p]
        lib.mpv_set_property.restype = c_int
        lib.mpv_get_property.argtypes = [c_void_p, c_char_p, c_int, c_void_p]
        lib.mpv_get_property.restype = c_int
        lib.mpv_free_node_contents.argtypes = [c_void_p]
        lib.mpv_command.argtypes = [c_void_p, POINTER(c_char_p)]
        lib.mpv_command.restype = c_int
        lib.mpv_render_context_create.argtypes = [POINTER(c_void_p), c_void_p, POINTER(_RenderParam)]
        lib.mpv_render_context_create.restype = c_int
        lib.mpv_render_context_set_update_callback.argtypes = [c_void_p, c_void_p, c_void_p]
        lib.mpv_render_context_update.argtypes = [c_void_p]
        lib.mpv_render_context_update.restype = c_int64
        lib.mpv_render_context_render.argtypes = [c_void_p, POINTER(_RenderParam)]
        lib.mpv_render_context_render.restype = c_int
        lib.mpv_render_context_report_swap.argtypes = [c_void_p]
        lib.mpv_render_context_free.argtypes = [c_void_p]
        cls._lib, cls._lib_path = lib, path
        return lib

    def __init__(self, title: str = "", settings: dict | None = None):
        self.lib = self.library()
        self.h = self.lib.mpv_create()
        if not self.h:
            raise RuntimeError("mpv_create 失败")
        self._dead = False
        self.ok = True
        self._started = False
        self._played = False
        self._started = False
        self._load_t = 0.0
        self._lock = threading.RLock()
        cfg = settings or {}
        self.tenbit = bool(cfg.get("tenbit_output", False))
        opts = {
            "vo": "libmpv",
            "idle": "yes",
            "keep-open": "no",
            "osc": "no",
            "osd-level": "0",
            "input-default-bindings": "no",
            "input-vo-keyboard": "no",
            "terminal": "no",
            "hwdec": "auto-safe",
            "sub-auto": "fuzzy",
            "sub-font-size": "48",
            "sub-border-size": "2.2",
            "sub-shadow-offset": "1",
        }
        if cfg.get("hdr_tone_mapping", True):
            # 只做“把 HDR 正确映射到当前显示器”的通用设置；SDR 片源不会因此
            # 被强行切到 HDR。真正的 10bit/EDR 输出仍要显示器支持。
            opts["tone-mapping"] = "auto"
            opts["hdr-compute-peak"] = "yes"
            opts["target-colorspace-hint"] = "yes"
        else:
            opts["tone-mapping"] = "clip"
            opts["hdr-compute-peak"] = "no"
            opts["target-colorspace-hint"] = "no"
        if cfg.get("audio_passthrough", False):
            opts["audio-spdif"] = "ac3,eac3,dts,dts-hd,truehd"
        if cfg.get("audio_exclusive", False):
            opts["audio-exclusive"] = "yes"
        for k, v in opts.items():
            self.lib.mpv_set_option_string(self.h, k.encode(), v.encode())
        rc = self.lib.mpv_initialize(self.h)
        if rc < 0:
            raise RuntimeError(f"mpv_initialize 失败：{rc}")

    # ---- 和 MpvIPC 对齐的接口
    def command(self, *args):
        if self._dead or not self.h:
            return None
        if not args:
            return None
        arr = (c_char_p * (len(args) + 1))(*[str(a).encode("utf-8") for a in args], None)
        with self._lock:
            rc = self.lib.mpv_command(self.h, arr) if not self._dead else -1
        return True if rc == 0 else None

    def get(self, prop, default=None):
        if self._dead or not self.h:
            return default
        node = _Node()
        with self._lock:
            rc = self.lib.mpv_get_property(self.h, prop.encode(), MPV_FORMAT_NODE, byref(node))
        if rc < 0:
            return default
        try:
            val = self._node_value(node)
        finally:
            self.lib.mpv_free_node_contents(byref(node))
        if val is None:
            return default
        if prop == "time-pos" and isinstance(val, (int, float)) and not self._played and val > 0:
            self._played = True
        return val

    def set(self, prop, value):
        if self._dead or not self.h:
            return None
        name = prop.encode()
        with self._lock:
            if isinstance(value, bool):
                v = c_int(1 if value else 0)
                rc = self.lib.mpv_set_property(self.h, name, MPV_FORMAT_FLAG, byref(v))
            elif isinstance(value, int):
                v = c_int64(value)
                rc = self.lib.mpv_set_property(self.h, name, MPV_FORMAT_INT64, byref(v))
            elif isinstance(value, float):
                v = c_double(value)
                rc = self.lib.mpv_set_property(self.h, name, MPV_FORMAT_DOUBLE, byref(v))
            else:
                rc = self.lib.mpv_set_property_string(self.h, name, str(value).encode())
        return True if rc == 0 else None

    def load(self, url: str):
        self._started = True
        self._load_t = time.time()
        return self.command("loadfile", url, "replace")

    def alive(self) -> bool:
        if self._dead or not self.h:
            return False
        idle = bool(self.get("idle-active", False))
        if self._played and idle:
            return False
        # 打开失败（404/坏文件）时 mpv 会回到 idle，但 time-pos 始终为 0；
        # 给加载留 2 秒宽限，避免刚 load 时 idle 的瞬间误判。
        if self._started and idle and time.time() - self._load_t > 2.0:
            return False
        return True

    def quit(self):
        if self._dead:
            return
        try:
            self.command("quit")
        finally:
            self._dead = True
            self.ok = False

    def close(self):
        self.quit()

    def terminate(self):
        self._dead = True
        with self._lock:
            if self.h:
                try:
                    self.lib.mpv_terminate_destroy(self.h)
                finally:
                    self.h = None

    def _node_value(self, node):
        f = node.format
        if f == MPV_FORMAT_STRING:
            return node.u.string.decode("utf-8", "replace") if node.u.string else ""
        if f == MPV_FORMAT_FLAG:
            return bool(node.u.flag)
        if f == MPV_FORMAT_INT64:
            return node.u.int64
        if f == MPV_FORMAT_DOUBLE:
            return node.u.double_
        if f in (MPV_FORMAT_NODE_ARRAY, MPV_FORMAT_NODE_MAP):
            lst = node.u.list
            if not lst:
                return [] if f == MPV_FORMAT_NODE_ARRAY else {}
            nl = lst.contents
            if f == MPV_FORMAT_NODE_ARRAY:
                return [self._node_value(nl.values[i]) for i in range(nl.num)]
            out = {}
            for i in range(nl.num):
                key = nl.keys[i].decode("utf-8", "replace") if nl.keys[i] else str(i)
                out[key] = self._node_value(nl.values[i])
            return out
        return None


class _MpvGLWindow(QOpenGLWindow):
    """真正的原生 OpenGL 窗口；由 QWidget.createWindowContainer 嵌进对话框。

    不用 QOpenGLWidget：本机 Qt 6.12/macOS 27 上 QOpenGLWidget 的图层合成会把
    控制条倒着复制到画面顶部、画面本身全黑；QOpenGLWindow 是独立原生 surface，
    合成正常。
    """

    clicked = Signal()
    dbl = Signal()
    moved = Signal()
    failed = Signal(str)
    ready = Signal()
    frame_ready = Signal()
    key_pressed = Signal(int)
    dropped = Signal(str)

    def __init__(self, core: MpvCore, parent=None, tenbit: bool = False):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.CoreProfile)
        fmt.setDepthBufferSize(0)
        fmt.setStencilBufferSize(0)
        fmt.setSamples(0)
        if tenbit:
            # 请求 10bit surface；不支持时 Qt/驱动会回退到 8bit，不会崩溃。
            fmt.setRedBufferSize(10)
            fmt.setGreenBufferSize(10)
            fmt.setBlueBufferSize(10)
        self.setFormat(fmt)
        self.tenbit = tenbit
        self.core = core
        self.rc = c_void_p()
        self._cleaned = False
        self._callback = None
        self._proc_cb = None
        self.frame_ready.connect(self.update)

    def initializeGL(self):
        ctx = QOpenGLContext.currentContext()
        if ctx is None:
            self.failed.emit("无法创建 OpenGL 上下文，单窗口播放不可用")
            return

        @CFUNCTYPE(c_void_p, c_void_p, c_char_p)
        def get_proc(_ctx, name):
            try:
                addr = ctx.getProcAddress(name.decode("ascii", "ignore"))
                return int(addr) if addr else 0
            except Exception:
                return 0

        self._proc_cb = get_proc
        params = _GLInitParams(cast(get_proc, c_void_p), None)
        api = c_char_p(b"opengl")
        arr = (_RenderParam * 3)(
            (MPV_RENDER_PARAM_API_TYPE, cast(api, c_void_p)),
            (MPV_RENDER_PARAM_OPENGL_INIT_PARAMS, cast(byref(params), c_void_p)),
            (0, None),
        )
        rc = self.core.lib.mpv_render_context_create(byref(self.rc), self.core.h, arr)
        if rc < 0:
            self.failed.emit(f"libmpv 渲染初始化失败（错误码 {rc}）")
            self.rc = c_void_p()
            return

        @CFUNCTYPE(None, c_void_p)
        def on_update(_ctx):
            if not self._cleaned:
                self.frame_ready.emit()

        self._callback = on_update
        self.core.lib.mpv_render_context_set_update_callback(
            self.rc, cast(on_update, c_void_p), None)
        self.context().aboutToBeDestroyed.connect(self.cleanup)
        self.ready.emit()

    def paintGL(self):
        if not self.rc:
            return
        flags = self.core.lib.mpv_render_context_update(self.rc)
        if not (flags & MPV_RENDER_UPDATE_FRAME):
            return
        dpr = self.devicePixelRatio()
        w = max(1, int(self.width() * dpr))
        h = max(1, int(self.height() * dpr))
        fbo = _GLFbo(int(self.defaultFramebufferObject()), w, h, 0)
        flip = c_int(1)
        arr = (_RenderParam * 3)(
            (MPV_RENDER_PARAM_OPENGL_FBO, cast(byref(fbo), c_void_p)),
            (MPV_RENDER_PARAM_FLIP_Y, cast(byref(flip), c_void_p)),
            (0, None),
        )
        rc = self.core.lib.mpv_render_context_render(self.rc, arr)
        if rc >= 0:
            self.core.lib.mpv_render_context_report_swap(self.rc)

    def cleanup(self):
        if self._cleaned:
            return
        self._cleaned = True
        if self.rc:
            try:
                self.makeCurrent()
                self.core.lib.mpv_render_context_free(self.rc)
            except Exception:
                pass
            finally:
                try:
                    self.doneCurrent()
                except Exception:
                    pass
            self.rc = c_void_p()

    def mouseDoubleClickEvent(self, e):
        self.dbl.emit()
        e.accept()

    def mousePressEvent(self, e):
        self.clicked.emit()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        self.moved.emit()
        super().mouseMoveEvent(e)

    def dragEnterEvent(self, e):
        if any(u.toLocalFile().lower().endswith(tuple(MEDIA_SUB_EXT))
               for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith(tuple(MEDIA_SUB_EXT)):
                self.dropped.emit(p)
                e.acceptProposedAction()
                return

    def keyPressEvent(self, e):
        key = int(e.key())
        if key in (int(Qt.Key_Space), int(Qt.Key_F), int(Qt.Key_Escape),
                   int(Qt.Key_Left), int(Qt.Key_Right)):
            self.key_pressed.emit(key)
            e.accept()
            return
        super().keyPressEvent(e)


class MpvRenderWidget(QWidget):
    """薄封装：QOpenGLWindow + createWindowContainer，接口保持原样。"""

    clicked = Signal()
    dbl = Signal()
    moved = Signal()
    failed = Signal(str)
    ready = Signal()
    key_pressed = Signal(int)
    dropped = Signal(str)

    def __init__(self, core: MpvCore, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.win = _MpvGLWindow(core, tenbit=bool(getattr(core, "tenbit", False)))
        self.container = QWidget.createWindowContainer(self.win, self)
        self.container.setFocusPolicy(Qt.StrongFocus)
        lay.addWidget(self.container)
        self.win.clicked.connect(self.clicked)
        self.win.dbl.connect(self.dbl)
        self.win.moved.connect(self.moved)
        self.win.failed.connect(self.failed)
        self.win.ready.connect(self.ready)
        self.win.key_pressed.connect(self.key_pressed)
        self.win.dropped.connect(self.dropped)

    def cleanup(self):
        self.win.cleanup()

    def grab_frame(self):
        return self.win.grabFramebuffer()
