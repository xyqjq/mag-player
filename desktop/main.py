"""MagPlayer 桌面独立版 —— 原生窗口，内置 BT 下载内核与 mpv 播放器，不依赖浏览器。"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from pathlib import Path

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
                               QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QStyle, QTextEdit,
                               QScrollArea, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from engine import Engine, human_rate, human_size
from history import History, sync_now
from player import IS_WIN, MpvIPC, PlayerDialog
from library import Library
from media_formats import is_subtitle, subtitle_filter
from movieui import MovieLibraryDialog
from sites import SiteStore, clean_keyword, search_url
from stream import StreamServer
import sync as syncmod
from syncui import SyncDialog

APP_NAME = "MagPlayer"          # 目录/包名用，保持稳定，别改
APP_TITLE = "MagPlayer"          # 界面上显示的名字
VERSION = "2.6.2"


def base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE = base_dir()


def app_data_dir() -> Path:
    """macOS 打包版优先便携 data/，否则用 ~/Library/Application Support；
    Windows/Linux 保持 exe 同级 data/。"""
    if not getattr(sys, "frozen", False):
        return BASE / "data"
    portable = BASE / "data"
    if portable.exists():
        return portable
    # 只有 macOS 的 .app 内部不适合写数据；Windows/Linux 保持原来的
    # 「exe 同级 data/」行为，避免影响旧版本用户。
    if sys.platform != "darwin":
        return portable
    d = Path.home() / "Library" / "Application Support" / APP_NAME
    # 品牌改名前的目录是 ~/Library/Application Support/MagPlayer。
    # 同一卷优先 rename（下载目录可能很大，不能复制一份）；跨卷才退回复制。
    old = d.parent / "MagPlayer"
    if old.is_dir() and not d.exists():
        try:
            old.rename(d)
            return d
        except OSError:
            pass
    d.mkdir(parents=True, exist_ok=True)
    if old.is_dir() and not any(d.iterdir()):
        try:
            for child in old.iterdir():
                target = d / child.name
                if child.is_dir():
                    shutil.copytree(child, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(child, target)
        except Exception:
            # 迁移失败就让用户继续用旧目录，不能因为改名打不开
            if not any(d.iterdir()):
                shutil.rmtree(d, ignore_errors=True)
                return old
    return d


DATA_DIR = app_data_dir()

import secrets_store
secrets_store.configure(DATA_DIR)


def _install_crash_log():
    """windowed 版崩溃时窗口直接没了；把 traceback 追加到 data/crash.log。"""
    log = DATA_DIR / "crash.log"

    def append(text: str):
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as f:
                f.write(time.strftime("[%Y-%m-%d %H:%M:%S]\n") + text + "\n")
        except Exception:
            pass

    def hook(tp, value, tb):
        append("".join(traceback.format_exception(tp, value, tb)))
        sys.__excepthook__(tp, value, tb)

    def thread_hook(args):
        append("".join(traceback.format_exception(args.exc_type, args.exc_value,
                                                  args.exc_traceback)))

    sys.excepthook = hook
    threading.excepthook = thread_hook


_install_crash_log()


def _ver_tuple(v: str):
    try:
        return tuple(int(x) for x in str(v).strip().lstrip("v").split("."))
    except Exception:
        return (0,)


def check_update(parent=None, manual=False):
    """读随包 latest.json，比较版本；每天最多自动提示一次。"""
    try:
        import json as _json
        p = None
        for cand in (res("latest.json"), BASE / "latest.json"):
            if cand.exists():
                p = cand
                break
        if p is None:
            if manual:
                QMessageBox.information(parent, "检查更新", "没有找到 latest.json，无法检查更新。")
            return
        data = _json.loads(p.read_text("utf-8"))
        latest = str(data.get("desktop_version") or "")
        if not latest or _ver_tuple(latest) <= _ver_tuple(VERSION):
            if manual:
                QMessageBox.information(parent, "检查更新", f"当前已是最新版本（{VERSION}）。")
            return
        engine = getattr(parent, "engine", None)
        if not manual and engine is not None:
            try:
                if time.time() - float(engine.cfg.get("update_check_ts") or 0) < 86400:
                    return
                engine.cfg["update_check_ts"] = time.time()
                engine.save_cfg()
            except Exception:
                pass
        url = data.get("desktop") or data.get("desktop_backup") or ""
        notes = (data.get("notes") or "").strip()
        text = f"发现新版本 {latest}（当前 {VERSION}）。"
        if notes:
            text += "\n\n" + notes[:600]
        text += "\n\n现在打开下载页吗？"
        if QMessageBox.question(parent, "发现新版本", text,
                                QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.Yes) == QMessageBox.Yes and url:
            import webbrowser as _wb
            _wb.open(url)
    except Exception:
        if manual:
            QMessageBox.warning(parent, "检查更新", "检查更新失败，请稍后再试。")



def res(*parts) -> Path:
    """开发目录、PyInstaller 的 _MEIPASS、macOS .app 的 Resources 都找一遍。"""
    roots = [BASE]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        roots.append(BASE.parent / "Resources")
    roots.append(BASE / "_internal")
    for root in roots:
        p = root.joinpath(*parts)
        if p.exists():
            return p
    return roots[0].joinpath(*parts)


def mpv_candidates() -> list[Path]:
    """所有会尝试的 mpv 位置，按优先级排列。"""
    cands: list[Path] = [
        res("mpv"),
        res("mpv", "mpv.exe"),
        res("mpv", "mpv"),
        res("mpv", "mpv.app", "Contents", "MacOS", "mpv"),
    ]
    on_path = shutil.which("mpv")
    if on_path:
        cands.append(Path(on_path))
    if os.name == "nt":
        for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            d = os.environ.get(env)
            if d:
                cands.append(Path(d) / "mpv" / "mpv.exe")
    elif sys.platform == "darwin":
        home = Path.home()
        for p in ("/opt/homebrew/bin/mpv", "/usr/local/bin/mpv",
                  "/Applications/mpv.app/Contents/MacOS/mpv",
                  str(home / "Applications/mpv.app/Contents/MacOS/mpv")):
            cands.append(Path(p))
    else:
        for p in ("/usr/bin/mpv", "/usr/local/bin/mpv", "/snap/bin/mpv"):
            cands.append(Path(p))
    seen: set[str] = set()
    out: list[Path] = []
    for p in cands:
        k = str(p)
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def find_mpv() -> Path:
    cands = mpv_candidates()
    for p in cands:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return cands[0]


MPV_EXE = find_mpv()


def mpv_missing_text() -> str:
    if sys.platform == "darwin":
        hint = ("用 Homebrew 安装：brew install mpv；"
                "也可以把 mpv 可执行文件放到程序目录的 mpv/ 子目录下。")
    elif os.name == "nt":
        hint = ("把 mpv.exe（连同它的 dll）放到程序目录的 mpv\\ 子目录下，"
                "或者安装 mpv 并把它加入 PATH。")
    else:
        hint = "安装 mpv（如 sudo apt install mpv），或把 mpv 放到程序目录的 mpv/ 子目录下。"
    paths = "\n".join(f"  {p}" for p in mpv_candidates())
    return ("没找到 mpv 播放内核，播放功能不可用。\n\n"
            f"查找过这些位置：\n{paths}\n\n"
            f"{hint}\n然后重启本程序。")


def ensure_mpv(parent=None) -> bool:
    """播放前检查 mpv：缺了就弹一次说明，返回 False"""
    try:
        if MPV_EXE.is_file():
            return True
    except OSError:
        pass
    QMessageBox.warning(parent, "缺少 mpv 播放内核", mpv_missing_text())
    return False

QSS = """
* { font-family: __FONT_STACK__; }
QWidget { background-color:#0a0e14; color:#e8eef7; font-size:13px; }
QDialog { background-color:#0a0e14; }
QFrame#card { background-color:#101722; border:1px solid #1c2634; border-radius:14px; }
QFrame#banner { background-color:#132033; border:1px solid #24405f; border-radius:12px; }
QLabel#title { font-size:22px; font-weight:700; color:#f4f8ff; }
QLabel#sub { color:#7d8ea3; font-size:12px; }
QLabel#chip { color:#9fb4cc; background-color:#111a26; border:1px solid #1f2b3a;
              border-radius:12px; padding:5px 12px; font-size:12px; }
QLabel#dim { color:#7d8ea3; }
QLabel#h1 { font-size:17px; font-weight:600; color:#f4f8ff; }
QLabel#section { color:#5f9bff; font-size:11px; font-weight:700; letter-spacing:1px; }
QLabel#rowTitle { font-size:13px; color:#e8eef7; }
QLabel#rowHint { font-size:11px; color:#7d8ea3; }
QFrame#divider { background-color:#16202c; border:none; max-height:1px; }
QScrollArea { background:transparent; border:none; }
QScrollArea > QWidget > QWidget { background:transparent; }
QCheckBox { spacing:0px; }
QCheckBox::indicator { width:38px; height:22px; border:1px solid #2b3a4d; border-radius:11px;
                       background-color:#131c28; }
QCheckBox::indicator:hover { border-color:#3d8bfd; }
QCheckBox::indicator:checked { background-color:#2f7cf6; border-color:#2f7cf6; }
QToolTip { background-color:#101722; color:#dce6f2; border:1px solid #223041; padding:6px 8px; }
QTableWidget::item:hover { background-color:#101a26; }
QLineEdit, QComboBox { background-color:#0d1420; border:1px solid #223041; border-radius:10px;
                       padding:9px 12px; selection-background-color:#2b6cb0; }
QLineEdit:focus, QComboBox:focus { border-color:#3d8bfd; }
QComboBox::drop-down { border:none; width:18px; }
QComboBox QAbstractItemView { background-color:#101722; border:1px solid #223041;
                              selection-background-color:#1d3a5c; outline:none; }
QPushButton { background-color:#16202e; border:1px solid #26333f; border-radius:10px;
              padding:8px 16px; color:#dce6f2; }
QPushButton:hover { background-color:#1d2a3a; border-color:#3d8bfd; color:#ffffff; }
QPushButton:pressed { background-color:#132033; }
QPushButton#primary { border:none; color:#ffffff; font-weight:600;
                      background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #2f7cf6, stop:1 #7b5cff); }
QPushButton#primary:hover { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,
                      stop:0 #4790ff, stop:1 #8f72ff); }
QPushButton#ghost { background-color:transparent; border:1px solid #26333f; }
QPushButton#ghost:hover { border-color:#3d8bfd; }
QPushButton:disabled { color:#4d5a6b; border-color:#1a2230; background-color:#0e141d; }
QTableWidget { background-color:transparent; border:none; gridline-color:transparent;
               selection-background-color:transparent; }
QTableWidget::item { padding:6px 4px; border-bottom:1px solid #141d29; }
QTableWidget::item:selected { background-color:#152238; }
QHeaderView::section { background-color:#0d1621; color:#8b9db3; border:none; padding:9px 6px;
                       font-size:12px; }
QScrollBar:vertical { background-color:transparent; width:10px; margin:2px; }
QScrollBar::handle:vertical { background-color:#22303f; border-radius:5px; min-height:30px; }
QScrollBar::handle:vertical:hover { background-color:#2f4358; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
QScrollBar:horizontal { background-color:transparent; height:10px; }
QScrollBar::handle:horizontal { background-color:#22303f; border-radius:5px; min-width:30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width:0; }
QSlider::groove:horizontal { height:4px; background-color:#243040; border-radius:2px; }
QSlider::sub-page:horizontal { border-radius:2px;
        background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #2f7cf6, stop:1 #7b5cff); }
QSlider::handle:horizontal { width:13px; margin:-5px 0; border-radius:7px; background-color:#ffffff; }
QTabWidget::pane { border:1px solid #1c2634; border-radius:12px; top:-1px; }
QTabBar::tab { background-color:transparent; color:#8b9db3; padding:8px 18px; margin-right:6px;
               border-radius:9px; }
QTabBar::tab:selected { background-color:#152238; color:#8fc0ff; font-weight:600; }
QMenu { background-color:#101722; border:1px solid #223041; padding:6px; }
QMenu::item { padding:7px 20px; border-radius:8px; }
QMenu::item:selected { background-color:#1d3a5c; }
QStatusBar { color:#7d8ea3; }
"""

# macOS 没有微软雅黑，优先用苹方；Windows 仍保持原来的字体顺序
FONT_STACK = ('"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", '
              '"Microsoft YaHei", "Segoe UI"') if sys.platform == "darwin" else (
              '"Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Segoe UI"')
QSS = QSS.replace("__FONT_STACK__", FONT_STACK)


MAGNET_RE = re.compile(r"magnet:\?[^\s\"'<>]+", re.I)


def bind_subtitles(video: Path, paths) -> list:
    """把字幕复制成与影片同名，放在影片同目录 —— mpv 会自动认出来"""
    out = []
    video = Path(video)
    for p in paths:
        src = Path(p)
        if not src.exists() or not src.is_file():
            continue
        target = video.parent / (video.stem + src.suffix.lower())
        try:
            if src.resolve() != target.resolve():
                shutil.copyfile(src, target)
            out.append(target)
        except Exception:
            continue
    return out


class Chip(QLabel):
    """顶栏小胶囊；样式写在控件自己身上，不受全局样式表匹配影响"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setStyleSheet(
            "background-color:#111a26;color:#9fb4cc;border:1px solid #1f2b3a;"
            "border-radius:12px;padding:5px 12px;font-size:12px;")


class ProgressDelegate(QStyledItemDelegate):
    """进度列画成圆角进度条，比纯数字好看"""

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = option.rect.adjusted(8, 12, -8, -12)
        txt = str(index.data(Qt.DisplayRole) or "")
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor("#152238"))
        try:
            pct = max(0.0, min(100.0, float(txt.replace("%", ""))))
        except Exception:
            pct = 0.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#182231"))
        painter.drawRoundedRect(rect, 5, 5)
        w = int(rect.width() * pct / 100.0)
        if pct >= 100:
            painter.setBrush(QColor("#2ecc8f"))
            painter.drawRoundedRect(rect, 5, 5)
        elif w > 3:
            grad = QLinearGradient(rect.left(), 0, rect.left() + w, 0)
            grad.setColorAt(0.0, QColor("#2f7cf6"))
            grad.setColorAt(1.0, QColor("#7b5cff"))
            painter.setBrush(grad)
            painter.drawRoundedRect(QRect(rect.left(), rect.top(), w, rect.height()), 5, 5)
        painter.setPen(QColor("#e4eefb"))
        f = painter.font()
        f.setPointSizeF(8.5)
        painter.setFont(f)
        painter.drawText(rect, Qt.AlignCenter, txt)
        painter.restore()


class SitePanel(QWidget):
    def __init__(self, store: SiteStore, kind: str, parent=None):
        super().__init__(parent)
        self.store = store
        self.kind = kind
        self.setAcceptDrops(True)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["名称", "网址", "搜索模板（{q} 代表关键字）"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)

        self.kw = QLineEdit()
        self.kw.setPlaceholderText("片名关键字（自动带出选中任务的名字，可改）")
        b_open = QPushButton("打开网站")
        b_open.setObjectName("primary")
        b_open.clicked.connect(self.open_site)
        b_search = QPushButton("搜索这个关键字")
        b_search.clicked.connect(self.search)
        b_add = QPushButton("添加")
        b_add.setObjectName("ghost")
        b_add.clicked.connect(lambda: self.edit(None))
        b_edit = QPushButton("编辑")
        b_edit.setObjectName("ghost")
        b_edit.clicked.connect(lambda: self.edit(self.current_index()))
        b_del = QPushButton("删除")
        b_del.setObjectName("ghost")
        b_del.clicked.connect(self.remove)
        b_up = QPushButton("上移")
        b_up.setObjectName("ghost")
        b_up.clicked.connect(lambda: self.move(-1))
        b_down = QPushButton("下移")
        b_down.setObjectName("ghost")
        b_down.clicked.connect(lambda: self.move(1))

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(self.kw, 1)
        row1.addWidget(b_search)
        row1.addWidget(b_open)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(b_add)
        row2.addWidget(b_edit)
        row2.addWidget(b_del)
        row2.addStretch(1)
        row2.addWidget(b_up)
        row2.addWidget(b_down)

        tip = QLabel("双击站点直接打开；搜到磁力链接后复制，切回主窗口会自动弹「一键添加」。"
                     "字幕站可以直接拿片子名去搜。")
        tip.setObjectName("dim")
        tip.setWordWrap(True)
        legal = QLabel("以上站点由第三方运营，本软件只提供索引/打开入口，不托管、不存储任何影片；"
                       "请自行确认内容合法性并遵守当地法律。默认站点可自行删除或替换。")
        legal.setObjectName("dim")
        legal.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)
        lay.addWidget(tip)
        lay.addWidget(legal)
        lay.addLayout(row1)
        lay.addWidget(self.table, 1)
        lay.addLayout(row2)

        self.table.doubleClicked.connect(lambda *_: self.open_site())
        self.reload()

    def set_keyword(self, kw: str):
        if kw:
            self.kw.setText(kw)

    def items(self):
        return self.store.get(self.kind)

    def current_index(self):
        r = self.table.currentRow()
        return r if 0 <= r < len(self.items()) else -1

    def current(self):
        i = self.current_index()
        return self.items()[i] if i >= 0 else None

    def reload(self):
        arr = self.items()
        self.table.setRowCount(len(arr))
        for r, s in enumerate(arr):
            self.table.setItem(r, 0, QTableWidgetItem(s.get("name") or ""))
            self.table.setItem(r, 1, QTableWidgetItem(s.get("url") or ""))
            self.table.setItem(r, 2, QTableWidgetItem(s.get("search") or ""))
        if arr and self.table.currentRow() < 0:
            self.table.selectRow(0)

    def open_site(self):
        s = self.current()
        if not s:
            return
        open_in_browser(s.get("url"))

    def search(self):
        s = self.current()
        if not s:
            return
        kw = self.kw.text().strip()
        url = search_url(s, kw)
        if kw and not (s.get("search") or "").strip():
            QMessageBox.information(self, "这个站点没有搜索模板",
                                    "可以点「编辑」，在搜索模板里填形如\n"
                                    "https://示例站/search?q={q}\n"
                                    "的地址，{q} 会被替换成关键字。")
        open_in_browser(url)

    def remove(self):
        i = self.current_index()
        if i < 0:
            return
        s = self.items()[i]
        if QMessageBox.question(self, "删除站点", f"删掉「{s.get('name') or s.get('url')}」？") \
                != QMessageBox.Yes:
            return
        self.store.remove(self.kind, i)
        self.reload()

    def move(self, delta):
        i = self.current_index()
        if i < 0:
            return
        self.store.move(self.kind, i, delta)
        self.reload()
        self.table.selectRow(max(0, min(len(self.items()) - 1, i + delta)))

    def edit(self, idx):
        old = self.items()[idx] if idx is not None and 0 <= idx < len(self.items()) else None
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑站点" if old else "添加站点")
        dlg.resize(560, 300)
        n = QLineEdit(old.get("name") if old else "")
        n.setPlaceholderText("名称，例如：某某影视 / 字幕库")
        u = QLineEdit(old.get("url") if old else "")
        u.setPlaceholderText("网址，例如 https://example.com")
        s = QLineEdit((old.get("search") if old else "") or "")
        s.setPlaceholderText("搜索模板，例如 https://example.com/search?q={q}")
        form = QVBoxLayout(dlg)
        form.setContentsMargins(16, 16, 16, 12)
        form.setSpacing(6)
        for lbl, w in (("名称", n), ("网址", u), ("搜索模板（可空）", s)):
            form.addWidget(QLabel(lbl))
            form.addWidget(w)
        ok = QPushButton("保存")
        ok.setObjectName("primary")
        cancel = QPushButton("取消")
        cancel.setObjectName("ghost")
        bar = QHBoxLayout()
        bar.addStretch(1)
        bar.addWidget(ok)
        bar.addWidget(cancel)
        form.addStretch(1)
        form.addLayout(bar)
        ok.clicked.connect(dlg.accept)
        cancel.clicked.connect(dlg.reject)
        if dlg.exec() != QDialog.Accepted:
            return
        url = (u.text() or "").strip()
        if not url:
            return
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        item = {"name": (n.text() or url).strip()[:60], "url": url,
                "search": (s.text() or "").strip()}
        if old is not None:
            self.store.get(self.kind)[idx] = item
            self.store.save()
        else:
            self.store.add(self.kind, item, 0)
        self.reload()

    # 直接把网址拖进来就是新增
    def dragEnterEvent(self, e):
        if e.mimeData().hasText() or e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        text = e.mimeData().text() if e.mimeData().hasText() else ""
        if not text and e.mimeData().hasUrls():
            text = e.mimeData().urls()[0].toString()
        text = (text or "").strip()
        if not text.lower().startswith(("http://", "https://")):
            return
        self.store.add(self.kind, {"name": text.split("//")[-1][:40], "url": text,
                                   "search": ""}, 0)
        self.reload()


class ResourceDialog(QDialog):
    """资源库：影视站 + 字幕站，可增删改，可带关键字直接搜"""

    def __init__(self, parent, engine, task=None, tab=None):
        super().__init__(parent)
        self.setWindowTitle("资源库 · 影视站 / 字幕站")
        self.resize(940, 620)
        store = SiteStore(DATA_DIR / "sites.json")
        self.tabs = QTabWidget()
        self.panel_movie = SitePanel(store, "movies")
        self.panel_sub = SitePanel(store, "subs")
        self.tabs.addTab(self.panel_movie, "🎬 影视站点")
        self.tabs.addTab(self.panel_sub, "💬 字幕站点")
        if tab == "subs":
            self.tabs.setCurrentWidget(self.panel_sub)

        kw = ""
        if task:
            kw = clean_keyword(task.get("name") or "")
            if not kw:
                kw = task.get("name") or ""
        self.panel_movie.set_keyword(kw)
        self.panel_sub.set_keyword(kw)

        hint = QLabel("把网址拖进下面的列表也能收藏。影视站里找到磁力后复制，主窗口会自动提示一键添加；"
                      "字幕站里下载的 .srt 直接拖到主窗口或播放窗口，就挂到片子上。")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        btn_close = QPushButton("关闭")
        btn_close.setObjectName("ghost")
        btn_close.clicked.connect(self.accept)
        bar = QHBoxLayout()
        bar.addWidget(hint, 1)
        bar.addWidget(btn_close)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 12)
        lay.addWidget(self.tabs, 1)
        lay.addLayout(bar)


def open_in_browser(url: str):
    url = (url or "").strip()
    if not url:
        return
    try:
        webbrowser.open(url, new=2)
    except Exception:
        try:
            os.startfile(url)  # type: ignore[attr-defined]
        except Exception:
            pass


class MainWindow(QWidget):
    def __init__(self, engine: Engine, history: History, streamer: StreamServer):
        super().__init__()
        self.engine = engine
        self.history = history
        self.streamer = streamer
        self.players: list[PlayerDialog] = []
        self.movie_lib = Library(DATA_DIR, engine, str(MPV_EXE))
        self.site_store = SiteStore(DATA_DIR / "sites.json")
        self.setWindowTitle(f"{APP_TITLE} {VERSION}")
        self.resize(1060, 700)
        icon = res("icon.ico")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))

# ---------------- 顶栏
        self.logo = QLabel()
        _ic = res("icon.ico")
        if _ic.exists():
            self.logo.setPixmap(QIcon(str(_ic)).pixmap(42, 42))
        self.logo.setFixedSize(44, 44)
        head_txt = QVBoxLayout()
        head_txt.setSpacing(2)
        t1 = QLabel(f"{APP_TITLE} · 桌面独立版")
        t1.setObjectName("title")
        t2 = QLabel("本地 BT 下载 · 边下边播 · 字幕可调 · 不依赖浏览器")
        t2.setObjectName("sub")
        head_txt.addWidget(t1)
        head_txt.addWidget(t2)
        self.chip_down = Chip("↓ 0 B/s")
        self.chip_up = Chip("↑ 0 B/s")
        self.chip_dht = Chip("DHT 0")
        self.chip_mpv = None
        if not MPV_EXE.exists():
            self.chip_mpv = Chip("⚠ 没找到 mpv")
            self.chip_mpv.setToolTip(mpv_missing_text())
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(self.logo)
        head.addLayout(head_txt)
        head.addStretch(1)
        head.addWidget(self.chip_down)
        head.addWidget(self.chip_up)
        head.addWidget(self.chip_dht)
        if self.chip_mpv is not None:
            head.addWidget(self.chip_mpv)

        # ---------------- 输入区
        self.input = QLineEdit()
        self.input.setPlaceholderText(
            "粘贴 magnet:?xt=urn:btih:... 磁力链接，回车即添加；种子/字幕文件也可以直接拖进窗口")
        self.input.returnPressed.connect(self.add_magnet)
        btn_add = QPushButton("添加磁力")
        btn_add.setObjectName("primary")
        btn_add.setDefault(True)
        btn_add.clicked.connect(self.add_magnet)
        btn_paste = QPushButton("从剪贴板")
        btn_paste.setObjectName("ghost")
        btn_paste.clicked.connect(self.add_from_clipboard)
        btn_torrent = QPushButton("打开种子")
        btn_torrent.setObjectName("ghost")
        btn_torrent.clicked.connect(self.open_torrent)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.input, 1)
        top.addWidget(btn_add)
        top.addWidget(btn_paste)
        top.addWidget(btn_torrent)

        # ---------------- 剪贴板磁力提示条
        self.banner = QFrame()
        self.banner.setObjectName("banner")
        self.banner.setVisible(False)
        self.banner_lbl = QLabel("")
        self.banner_lbl.setObjectName("dim")
        b_yes = QPushButton("一键添加")
        b_yes.setObjectName("primary")
        b_yes.clicked.connect(self.banner_add)
        b_no = QPushButton("忽略")
        b_no.setObjectName("ghost")
        b_no.clicked.connect(self.banner_ignore)
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(12, 7, 8, 7)
        bl.setSpacing(8)
        bl.addWidget(QLabel("⚡ 检测到新磁力链接"))
        bl.addWidget(self.banner_lbl, 1)
        bl.addWidget(b_yes)
        bl.addWidget(b_no)
        self._clip_pending = ""
        self._clip_ignored = ""

        # ---------------- 功能条
        self.sort_box = QComboBox()
        self.sort_box.addItems(["按添加时间", "按名称", "按进度"])
        self.sort_box.setFixedWidth(118)
        self.sort_box.currentIndexChanged.connect(lambda *_: self.refresh())
        btn_pause_all = QPushButton("全部暂停")
        btn_pause_all.clicked.connect(self.pause_all)
        btn_movie = QPushButton("🎬 电影库")
        btn_movie.setObjectName("primary")
        btn_movie.clicked.connect(self.open_movies)
        btn_lib = QPushButton("资源库")
        btn_lib.clicked.connect(self.open_library)
        btn_hist = QPushButton("播放记录")
        btn_hist.clicked.connect(self.open_history)
        btn_set = QPushButton("设置")
        btn_set.clicked.connect(self.open_settings)
        btn_help = QPushButton("使用教程")
        btn_help.clicked.connect(self.show_tutorial)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        tools.addWidget(QLabel("排序"))
        tools.addWidget(self.sort_box)
        tools.addWidget(btn_pause_all)
        tools.addStretch(1)
        tools.addWidget(btn_movie)
        tools.addWidget(btn_lib)
        tools.addWidget(btn_hist)
        tools.addWidget(btn_set)
        tools.addWidget(btn_help)

        # ---------------- 任务表
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["名称", "状态", "进度", "速度", "大小", "连接"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setItemDelegateForColumn(2, ProgressDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 6):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.doubleClicked.connect(lambda *_: self.open_files())

        # 空任务时的引导区（有任务就隐藏，同时隐藏表头，避免出现一条孤立提示）
        self.empty = QWidget()
        self.empty.setMinimumHeight(220)
        ev = QVBoxLayout(self.empty)
        ev.setContentsMargins(0, 40, 0, 40)
        ev.setSpacing(10)
        ev.addStretch(1)
        e1 = QLabel("还没有任务")
        e1.setObjectName("h1")
        e1.setAlignment(Qt.AlignCenter)
        e2 = QLabel("粘贴 magnet 磁力链接，或把 .torrent / 字幕文件直接拖进窗口")
        e2.setObjectName("dim")
        e2.setAlignment(Qt.AlignCenter)
        e3 = QLabel("断点续传 · 边下边播 · 自动匹配字幕 · 多设备同步进度")
        e3.setObjectName("dim")
        e3.setStyleSheet("font-size:11px; color:#5d6f84;")
        e3.setAlignment(Qt.AlignCenter)
        ev.addWidget(e1)
        ev.addWidget(e2)
        ev.addWidget(e3)
        ev.addStretch(1)

        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.addWidget(self.empty)
        cl.addWidget(self.table)

        # ---------------- 底部操作
        self.btn_play = QPushButton("播放 / 文件")
        self.btn_play.setObjectName("primary")
        self.btn_play.clicked.connect(self.open_files)
        self.btn_toggle = QPushButton("暂停")
        self.btn_toggle.clicked.connect(self.toggle_selected)
        self.btn_del = QPushButton("删除")
        self.btn_del.clicked.connect(self.delete_selected)
        self.btn_sub = QPushButton("给它配字幕")
        self.btn_sub.setObjectName("ghost")
        self.btn_sub.clicked.connect(self.attach_subtitle_to_selected)
        self.btn_dir = QPushButton("打开下载目录")
        self.btn_dir.setObjectName("ghost")
        self.btn_dir.clicked.connect(self.open_dir)
        self.status = QLabel("就绪")
        self.status.setObjectName("dim")
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.btn_play)
        bottom.addWidget(self.btn_toggle)
        bottom.addWidget(self.btn_sub)
        bottom.addWidget(self.btn_del)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.btn_dir)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)
        root.addLayout(head)
        root.addLayout(top)
        root.addWidget(self.banner)
        root.addLayout(tools)
        root.addWidget(card, 1)
        root.addLayout(bottom)

        self.setAcceptDrops(True)
        self._clip_timer = QTimer(self)
        self._clip_timer.timeout.connect(self._watch_clipboard)
        self._clip_timer.start(2500)

        self.rows: list[dict] = []
        self._selected_key = ""
        self._filling = False
        self.table.itemSelectionChanged.connect(self._remember_selection)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self._sync_busy = False
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self._periodic_sync)
        self.sync_timer.start(10 * 60 * 1000)
        self.refresh()
        threading.Thread(target=self._auto_sync, daemon=True).start()
        QTimer.singleShot(500, self._maybe_first_run)
        QTimer.singleShot(3000, lambda: check_update(self))

    # ---------------- 教程
    def _maybe_first_run(self):
        flag = DATA_DIR / "first_run_done"
        if flag.exists():
            return
        try:
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("1", encoding="utf-8")
        except Exception:
            pass
        self.show_tutorial()

    def show_tutorial(self):
        box = QMessageBox(self)
        box.setWindowTitle("三步看片 · 使用教程")
        box.setTextFormat(Qt.RichText)
        box.setText(
            "<b>1. 加任务</b><br>"
            "把 magnet:?xt=urn:btih:... 粘到顶部输入框点「添加磁力」，"
            "或用「打开种子文件」选 .torrent。<br><br>"
            "<b>2. 看片</b><br>"
            "双击任务行 → 打开文件列表 → 双击视频文件就开始播放（边下边播，"
            "不用等下完）。蓝色进度条走完前也能拖进度。<br><br>"
            "<b>3. 字幕</b><br>"
            "播放窗口右下「字幕/设置」：选字幕 / 自动匹配同名字幕 / 字号 A± / 上移下移 / 换色 / "
            "早0.5s·晚0.5s / 对齐当前句 / 翻译成中文。<br>"
            "快捷键：空格 暂停，← → 快退快进 10 秒，Esc 退出全屏。<br><br>"
            "<b>4. 记录与同步</b><br>"
            "每 10 秒自动记一次进度，「播放记录」里可接着看；"
            "在「设置」里填 WebDAV 地址和账号，就能和安卓版同步观看进度。"
        )
        box.setStandardButtons(QMessageBox.Ok)
        box.button(QMessageBox.Ok).setText("知道了")
        box.exec()

# ---------------- 剪贴板 / 拖拽 / 资源库
    def add_from_clipboard(self):
        app_clip = QApplication.clipboard()
        txt = (app_clip.text() or "").strip()
        if not MAGNET_RE.search(txt):
            self.status.setText("剪贴板里没有磁力链接")
            return
        self._clip_ignored = txt
        self.banner.setVisible(False)
        self._add_magnet_text(txt)

    def _watch_clipboard(self):
        # 窗口不在前台时不读剪贴板：既省事，也避免打扰用户在别处复制的内容
        try:
            if QApplication.activeWindow() is not self:
                return
        except Exception:
            pass
        try:
            txt = (QApplication.clipboard().text() or "").strip()
        except Exception:
            return
        if not txt or len(txt) > 4000 or not MAGNET_RE.search(txt):
            return
        if txt == self._clip_pending or txt == self._clip_ignored:
            return
        self._clip_pending = txt
        short = txt if len(txt) <= 76 else txt[:76] + "…"
        self.banner_lbl.setText(short)
        self.banner.setVisible(True)

    def banner_add(self):
        txt = self._clip_pending
        self.banner.setVisible(False)
        self._clip_ignored = txt
        if txt:
            self._add_magnet_text(txt)

    def banner_ignore(self):
        self._clip_ignored = self._clip_pending
        self.banner.setVisible(False)

    def _add_magnet_text(self, txt: str):
        try:
            self.engine.add_magnet(txt)
        except Exception as e:
            QMessageBox.warning(self, "添加失败", str(e))
            return
        self.status.setText("已添加，正在获取资源信息…")
        self.refresh()

    # 拖进来：磁力文本 / .torrent / 字幕
    def dragEnterEvent(self, e):
        md = e.mimeData()
        if md.hasUrls() or (md.hasText() and ("magnet:" in md.text() or "btih:" in md.text())):
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        e.acceptProposedAction()

    def dropEvent(self, e):
        md = e.mimeData()
        added = 0
        subs = []
        if md.hasUrls():
            for u in md.urls():
                p = u.toLocalFile()
                if not p:
                    continue
                low = p.lower()
                if low.endswith(".torrent"):
                    try:
                        self.engine.add_torrent_file(p)
                        added += 1
                    except Exception as ex:
                        self.status.setText(f"种子打不开：{ex}")
                elif low.endswith((".srt", ".vtt", ".ass", ".ssa")):
                    subs.append(p)
        if md.hasText() and MAGNET_RE.search(md.text()):
            for m in MAGNET_RE.findall(md.text()):
                try:
                    self.engine.add_magnet(m)
                    added += 1
                except Exception:
                    pass
        if added:
            self.status.setText(f"已拖入 {added} 个任务")
            self.refresh()
        if subs:
            self.attach_subtitle_files(subs)

    def open_movies(self):
        dlg = getattr(self, "_movie_dlg", None)
        if dlg is not None and dlg.isVisible():
            dlg.raise_()
            dlg.activateWindow()
            dlg.refresh()
            return
        dlg = MovieLibraryDialog(self, self.engine, self.streamer, self.history,
                                 self.movie_lib, str(MPV_EXE))
        self._movie_dlg = dlg
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.show()

    def open_library(self):
        dlg = ResourceDialog(self, self.engine, self.selected())
        dlg.exec()
        self.refresh()

    def attach_subtitle_to_selected(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选字幕文件（会复制成和影片同名，之后自动挂载）", "",
            "字幕 (*.srt *.vtt *.ass *.ssa)")
        if paths:
            self.attach_subtitle_files(paths)

    def _task_video(self, it):
        """任务里第一个视频文件（已拿到元数据才有）"""
        files = (it or {}).get("files") or []
        for f in files:
            if f.get("video"):
                return it["key"], f["index"], f["name"]
        return None, None, None

    def attach_subtitle_files(self, paths):
        it = self.selected()
        key, idx, vname = self._task_video(it)
        if key is None:
            QMessageBox.information(
                self, "先选一个任务",
                "先在列表里选中要配字幕的任务，再把字幕拖进来。")
            return
        try:
            task, handle, ti, fs, video_path = self.engine.file_abs(key, idx)
        except Exception as e:
            QMessageBox.warning(self, "还拿不到视频路径", str(e))
            return
        done = bind_subtitles(Path(video_path), paths)
        if not done:
            self.status.setText("字幕绑定失败")
            return
        # 已经开着的播放窗口，直接换上新字幕
        for p in list(getattr(self, "players", [])):
            try:
                if os.path.basename(video_path) in (p.windowTitle() or "") or \
                        (p.sub_candidates and os.path.dirname(p.sub_candidates[0]) ==
                         str(Path(video_path).parent)):
                    p.load_subtitle(str(done[0]))
            except Exception:
                pass
        self.status.setText(f"已把 {len(done)} 个字幕挂到「{os.path.basename(video_path)}」，"
                            f"下次打开自动匹配")

    # ---------------- 数据刷新
    def refresh(self):
        try:
            data = self.engine.last_snapshot()
        except Exception as e:
            self.status.setText(f"内核异常：{e}")
            return
        idx = self.sort_box.currentIndex()
        if idx == 1:
            data.sort(key=lambda x: (x.get("name") or "").lower())
        elif idx == 2:
            data.sort(key=lambda x: -(x.get("progress") or 0))
        self.rows = data
        self.empty.setVisible(not data)
        self.table.setVisible(bool(data))
        self._fill_table(data)
        down, up, dht = self.engine.totals()
        self.chip_down.setText("↓ " + human_rate(down))
        self.chip_up.setText("↑ " + human_rate(up))
        self.chip_dht.setText(f"DHT {dht}")
        self.status.setText(f"任务 {len(data)} · 下载目录 {self.engine.dl_dir}")

    def _remember_selection(self):
        if self._filling:
            return
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            self._selected_key = str(self.rows[r].get("key") or "")

    def _fill_table(self, data):
        keep = self._selected_key
        self._filling = True
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(data))
            for r, it in enumerate(data):
                name = it.get("name") or it.get("key", "")
                self._set(r, 0, name).setToolTip(str(name))
                st = it.get("state") or ""
                self._set(r, 1, ("已暂停 · " if it.get("paused") else "") + str(st))
                self._color_status(r, 1, str(st), bool(it.get("paused")))
                self._set(r, 2, f"{it.get('progress', 0):.1f}%")
                self._set(r, 3, human_rate(it.get("rate", 0)) if it.get("rate") else "-")
                self._set(r, 4, human_size(it.get("size", 0)))
                self._set(r, 5, f"{it.get('peers', 0)} / {it.get('seeds', 0)} 种")
            row = next((i for i, x in enumerate(data) if str(x.get("key") or "") == keep), -1)
            if row < 0 and data:
                row = 0
            if row >= 0:
                self.table.selectRow(row)
        finally:
            self.table.blockSignals(False)
            self._filling = False

    def _set(self, r, c, text) -> QTableWidgetItem:
        item = QTableWidgetItem(str(text))
        if c in (2, 3, 4, 5):
            item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.setItem(r, c, item)
        return item

    def _color_status(self, r, c, state: str, paused: bool):
        """状态列上色：完成绿、下载/做种蓝、校验/等待黄、出错红、暂停灰。"""
        if paused:
            c1 = "#7d8ea3"
        elif "完成" in state or "做种" in state:
            c1 = "#2ecc8f"
        elif "下载" in state:
            c1 = "#5f9bff"
        elif "错误" in state or "失败" in state:
            c1 = "#ef6b6b"
        elif state:
            c1 = "#e0b341"
        else:
            c1 = "#7d8ea3"
        item = self.table.item(r, c)
        if item is not None:
            item.setForeground(QColor(c1))

    def selected(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows):
            return self.rows[r]
        return None

    # ---------------- 操作
    def add_magnet(self):
        txt = self.input.text().strip()
        try:
            key = self.engine.add_magnet(txt)
        except Exception as e:
            QMessageBox.warning(self, "添加失败", str(e))
            return
        self.input.clear()
        self.status.setText("已添加，正在获取资源信息…")
        self.refresh()

    def open_torrent(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 .torrent 文件", "", "种子文件 (*.torrent)")
        if not path:
            return
        try:
            self.engine.add_torrent_file(path)
        except Exception as e:
            QMessageBox.warning(self, "添加失败", str(e))
        self.refresh()

    def toggle_selected(self):
        it = self.selected()
        if not it:
            return
        paused = self.engine.toggle(it["key"])
        self.btn_toggle.setText("继续" if paused else "暂停")
        self.refresh()

    def delete_selected(self):
        it = self.selected()
        if not it:
            return
        box = QMessageBox(self)
        box.setWindowTitle("删除任务")
        box.setText(f"要删除「{it['name'][:40]}」吗？")
        b1 = box.addButton("只删任务", QMessageBox.AcceptRole)
        b2 = box.addButton("连文件一起删", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is b1:
            self.engine.remove(it["key"], False)
        elif box.clickedButton() is b2:
            self.engine.remove(it["key"], True)
        self.refresh()

    def pause_all(self):
        self.engine.pause_all()
        self.refresh()

    def open_dir(self):
        d = str(self.engine.dl_dir)
        try:
            if os.name == "nt":
                os.startfile(d)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            QMessageBox.warning(self, "打不开目录", f"{d}\n{e}")

    def open_files(self):
        it = self.selected()
        if not it:
            QMessageBox.information(self, "提示", "先在列表里选一个任务")
            return
        dlg = FilesDialog(self, self.engine, self.streamer, self.history, it["key"])
        dlg.exec()

    def open_history(self):
        HistoryDialog(self, self.engine, self.history).exec()

    def open_settings(self):
        if SettingsDialog(self, self.engine).exec():
            self.refresh()

    # ---------------- 同步
    def _periodic_sync(self):
        if self._sync_busy:
            return
        cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        if not (cfg.get("enabled") and cfg.get("user")):
            return
        self._sync_busy = True

        def work():
            try:
                ok, msg = syncmod.sync_all(self.engine, self.history,
                                           self.movie_lib, self.site_store)
            except Exception as e:
                msg = f"后台同步失败：{e}"
            self._sync_busy = False
            QTimer.singleShot(0, lambda: self.status.setText(msg))

        threading.Thread(target=work, daemon=True).start()

    def _auto_sync(self):
        cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        try:
            if cfg.get("enabled") and cfg.get("user"):
                ok, msg = syncmod.sync_all(self.engine, self.history,
                                           self.movie_lib, self.site_store)
                QTimer.singleShot(0, lambda: self.status.setText(msg))
            elif (cfg.get("url") or "").endswith(".json") and cfg.get("user"):
                # 旧版单文件配置：只同步播放记录，保持兼容
                ok, msg = sync_now(self.history, cfg)
                QTimer.singleShot(0, lambda: self.status.setText(msg))
        except Exception:
            pass

    def closeEvent(self, e):
        for p in list(self.players):
            try:
                p.close()
            except Exception:
                pass
        # 退出时不再同步：网络差时 3 个文件 × 25s 会把窗口卡死。
        # 同步改在启动时 + 每 10 分钟后台做一次；退出只保存本地数据。
        try:
            self.movie_lib.shutdown()
        except Exception:
            pass
        self.engine.shutdown()
        self.streamer.stop()
        super().closeEvent(e)


class FilesDialog(QDialog):
    def __init__(self, parent, engine: Engine, streamer: StreamServer, history: History,
                 key: str, autoplay_idx=None):
        super().__init__(parent)
        self.autoplay_idx = autoplay_idx
        self._autoplayed = False
        self.engine, self.streamer, self.history, self.key = engine, streamer, history, key
        self.setWindowTitle("文件列表")
        self.resize(880, 560)
        task = engine.cached(key) or {}
        self.task_name = task.get("name") or ""
        self.magnet = task.get("uri") or ""

        self.lbl = QLabel("拿到资源信息后这里会列出文件；点视频文件直接播放，正在下载也能边下边播。")
        self.lbl.setObjectName("dim")
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["文件", "大小", "已下载"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.files: list[dict] = []

        btn_play = QPushButton("播放")
        btn_play.setObjectName("primary")
        btn_play.clicked.connect(self.play_selected)
        btn_play.setDefault(True)
        btn_sub = QPushButton("配字幕 / 拖入 .srt")
        btn_sub.setObjectName("ghost")
        btn_sub.clicked.connect(self.bind_sub)
        btn_search_sub = QPushButton("去字幕站搜")
        btn_search_sub.setObjectName("ghost")
        btn_search_sub.clicked.connect(self.search_subtitle_site)
        btn_close = QPushButton("关闭")
        btn_close.setObjectName("ghost")
        btn_close.clicked.connect(self.accept)
        btn_restore = QPushButton("恢复整包下载")
        btn_restore.setObjectName("ghost")
        btn_restore.setToolTip("播放时只下载当前这一集；点这里把整包其它文件也恢复下载")
        btn_restore.clicked.connect(self.restore_all_files)
        bar = QHBoxLayout()
        bar.addStretch(1)
        bar.addWidget(btn_sub)
        bar.addWidget(btn_search_sub)
        bar.addWidget(btn_restore)
        bar.addWidget(btn_play)
        bar.addWidget(btn_close)

        root = QVBoxLayout(self)
        root.addWidget(self.lbl)
        root.addWidget(self.table, 1)
        root.addLayout(bar)

        self.table.doubleClicked.connect(lambda *_: self.play_selected())
        self.setAcceptDrops(True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.reload)
        self.timer.start(2000)
        self.reload()

    def reload(self):
        it = self.engine.cached(self.key) or {}
        files = it.get("files") or []
        if not files:
            return
        self.files = files
        sel = self.table.currentRow()
        self.table.setRowCount(len(files))
        for r, f in enumerate(files):
            name = f["name"] + ("　▶ 视频" if f["video"] else "")
            self.table.setItem(r, 0, QTableWidgetItem(name))
            s = QTableWidgetItem(human_size(f["size"]))
            s.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, 1, s)
            pct = 100.0 if f.get("complete") else (f["done"] * 100.0 / f["size"] if f["size"] else 0)
            d = QTableWidgetItem(f"{pct:.0f}%")
            d.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, 2, d)
        if sel >= 0:
            self.table.selectRow(sel)
        elif files:
            self.table.selectRow(0)
        if self.autoplay_idx is not None and not self._autoplayed:
            for r, f in enumerate(files):
                if f["index"] == self.autoplay_idx:
                    self._autoplayed = True
                    self.table.selectRow(r)
                    QTimer.singleShot(120, self.play_selected)
                    break
        self.lbl.setText(f"{it.get('name', '')}　·　{it.get('state', '')}　·　"
                         f"{it.get('progress', 0):.1f}%　·　{human_rate(it.get('rate', 0))}")

    def restore_all_files(self):
        """撤销「只下当前集」：把整包所有文件恢复下载"""
        if self.engine.restore_files(self.key):
            self.lbl.setText("已恢复整包下载：所有文件都开始下载了")
        else:
            self.lbl.setText("恢复失败：任务还没拿到资源信息，等一会儿再点")
        QTimer.singleShot(1500, self.reload)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        subs = [u.toLocalFile() for u in e.mimeData().urls()
                if u.toLocalFile().lower().endswith((".srt", ".vtt", ".ass", ".ssa"))]
        if not subs:
            return
        r = self.table.currentRow()
        if r < 0 or r >= len(self.files):
            return
        f = self.files[r]
        if not f["video"]:
            QMessageBox.information(self, "提示", "先把字幕挂到视频文件上")
            return
        try:
            it, h, ti, fs, path = self.engine.file_abs(self.key, f["index"])
        except Exception as ex:
            QMessageBox.warning(self, "还拿不到视频路径", str(ex))
            return
        done = bind_subtitles(Path(path), subs)
        self.lbl.setText(f"已挂上 {len(done)} 个字幕：" +
                         "、".join(p.name for p in done) + "（下次自动匹配）")

    def search_subtitle_site(self):
        r = self.table.currentRow()
        kw = ""
        if 0 <= r < len(self.files):
            kw = self.files[r]["name"]
        if not kw:
            kw = self.task_name
        ResourceDialog(self, self.engine, {"name": kw}, tab="subs").exec()

    def bind_sub(self):
        r = self.table.currentRow()
        if r < 0 or r >= len(self.files):
            return
        f = self.files[r]
        if not f["video"]:
            QMessageBox.information(self, "提示", "选一个视频文件再配字幕")
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选字幕文件", "",
                                                subtitle_filter())
        if not paths:
            return
        try:
            it, h, ti, fs, path = self.engine.file_abs(self.key, f["index"])
        except Exception as ex:
            QMessageBox.warning(self, "还拿不到视频路径", str(ex))
            return
        done = bind_subtitles(Path(path), paths)
        self.lbl.setText(f"已挂上 {len(done)} 个字幕（复制成同名文件，播放时自动加载）")

    def play_selected(self):
        if not ensure_mpv(self):
            return
        r = self.table.currentRow()
        if r < 0 or r >= len(self.files):
            return
        f = self.files[r]
        if not f["video"]:
            QMessageBox.information(self, "提示", "这个不是视频文件")
            return
        idx = f["index"]
        try:
            it, h, ti, fs, path = self.engine.file_abs(self.key, idx)
        except Exception as e:
            QMessageBox.warning(self, "还不能播放", str(e))
            return
        self.engine.boost_file(self.key, idx)
        multi_video = sum(1 for x in self.files if x.get("video")) > 1
        if self.engine.file_complete(self.key, idx):
            url = str(path)
        else:
            url = self.streamer.url(self.key, idx)
        subs = self._find_subs(path)
        dlg = PlayerDialog(str(MPV_EXE), f["name"], url, sub_candidates=subs,
                           on_report=self._report(idx, f), parent=None,
                           settings=self.engine.cfg)
        if not url.startswith("http"):
            dlg.lbl_tip.setText("本地文件直接播放")
        else:
            try:
                info = self.engine.cached(self.key) or {}
                if int(info.get("peers") or 0) <= 0:
                    dlg.lbl_tip.setText("正在边下边播：这个种子暂时没连上 peer，"
                                        "会先转圈等数据；换个种子或者等一下再来")
                else:
                    dlg.lbl_tip.setText("正在边下边播（已连 %d 个 peer），前几秒缓冲会慢一点"
                                        % int(info.get("peers") or 0))
            except Exception:
                pass
        if multi_video:
            extra = "只下载当前这一集；其它文件已暂停，要整包就点「恢复整包下载」"
            cur = dlg.lbl_tip.text().strip()
            dlg.lbl_tip.setText((cur + "\n" if cur else "") + extra)
        dlg.ended.connect(lambda: self._on_playback_ended(dlg, idx))
        dlg.failed.connect(lambda msg: self._on_playback_failed(dlg, msg))
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.show()
        parent = self.parent()
        if parent is not None and hasattr(parent, "players"):
            parent.players.append(dlg)
            dlg.destroyed.connect(lambda *_: parent.players.remove(dlg)
                                  if dlg in parent.players else None)

    def _on_playback_ended(self, dlg, idx):
        try:
            dlg.close()
        except Exception:
            pass
        nxt = next((x for x in self.files
                    if x.get("video") and int(x.get("index", -1)) > idx), None)
        if nxt is not None:
            for row, f in enumerate(self.files):
                if f is nxt:
                    self.table.selectRow(row)
                    break
            QTimer.singleShot(150, self.play_selected)

    def _on_playback_failed(self, dlg, msg):
        try:
            dlg.close()
        except Exception:
            pass
        QMessageBox.warning(self, "播放失败", msg + "\n\n可以稍后再试，或换一个文件。")

    def _report(self, idx, f):
        key, task_name, magnet = self.key, self.task_name, self.magnet

        def cb(pos, dur, sub_path):
            self.history.upsert(key, idx, f["name"], task_name, f["size"], pos, dur,
                                os.path.basename(sub_path) if sub_path else "", magnet)
        return cb

    def _find_subs(self, video: Path):
        base = video.stem.lower()
        out = []
        for d in {video.parent, self.engine.dl_dir}:
            try:
                for p in Path(d).rglob("*"):
                    if is_subtitle(p) and p.is_file():
                        n = p.stem.lower()
                        if n.startswith(base) or (len(base) > 8 and base[:14] in n):
                            out.append(str(p))
            except Exception:
                continue
        out.sort(key=lambda p: 0 if Path(p).stem.lower().startswith(base) else 1)
        return out


class HistoryDialog(QDialog):
    def __init__(self, parent, engine: Engine, history: History):
        super().__init__(parent)
        self.engine, self.history = engine, history
        self.setWindowTitle("播放记录")
        self.resize(900, 600)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["名称", "进度", "看到", "时间"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)

        self.info = QLabel("")
        self.info.setObjectName("dim")
        btn_sync = QPushButton("立即同步")
        btn_sync.clicked.connect(self.do_sync)
        btn_clear = QPushButton("清空本机记录")
        btn_clear.clicked.connect(self.do_clear)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        bar = QHBoxLayout()
        bar.addWidget(self.info, 1)
        bar.addWidget(btn_sync)
        bar.addWidget(btn_clear)
        bar.addWidget(btn_close)

        root = QVBoxLayout(self)
        root.addWidget(self.table, 1)
        root.addLayout(bar)
        self.table.doubleClicked.connect(lambda *_: self.resume())
        self.reload()

    def reload(self):
        items = self.history.items
        self.table.setRowCount(len(items))
        for r, it in enumerate(items):
            dur = float(it.get("dur") or 0)
            self.table.setItem(r, 0, QTableWidgetItem(it.get("name") or it.get("task") or ""))
            pct = int(round(float(it.get("pos") or 0) * 100 / dur)) if dur > 0 else 0
            self.table.setItem(r, 1, QTableWidgetItem(f"{pct}%"))
            self.table.setItem(r, 2, QTableWidgetItem(
                f"{fmt_sec(float(it.get('pos') or 0))} / {fmt_sec(dur)}"))
            ts = float(it.get("updated") or 0)
            self.table.setItem(r, 3, QTableWidgetItem(
                time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else ""))
        cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        if cfg.get("enabled") or cfg.get("user"):
            self.info.setText(f"共 {len(items)} 条 · 已配置同步：{cfg.get('url') or ''}")
        else:
            self.info.setText(f"共 {len(items)} 条 · 未配置同步（设置 → 多设备同步）")

    def do_sync(self):
        p = self.parent()
        if p is not None and hasattr(p, "movie_lib"):
            SyncDialog(p, self.engine, self.history, p.movie_lib, p.site_store).exec()
            self.reload()
            return
        cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        self.info.setText("正在同步…")
        QApplication.processEvents()

        def work():
            try:
                if cfg.get("user"):
                    ok, msg = syncmod.sync_all(self.engine, self.history, None, None,
                                               only="history")
                else:
                    ok, msg = sync_now(self.history, cfg)
            except Exception as e:
                ok, msg = False, f"同步失败：{e}"
            QTimer.singleShot(0, lambda: (self.info.setText(msg), self.reload()))

        threading.Thread(target=work, daemon=True).start()

    def do_clear(self):
        if QMessageBox.question(self, "确认", "清空本机播放记录？云端不受影响。") == QMessageBox.Yes:
            self.history.clear()
            self.reload()

    def resume(self):
        r = self.table.currentRow()
        if r < 0 or r >= len(self.history.items):
            return
        it = self.history.items[r]
        key = it.get("key")
        if not self.engine.get(key):
            QMessageBox.information(self, "本机没有这个任务",
                                    "这条记录来自其他设备。把磁力链接重新加到本机就能继续看：\n\n"
                                    + (it.get("magnet") or "（记录里没带链接）"))
            return
        parent = self.parent()
        if parent and hasattr(parent, "players"):
            dlg = FilesDialog(parent, self.engine, parent.streamer, self.history, key,
                              autoplay_idx=int(it.get("idx") or 0))
            dlg.exec()


class SettingsDialog(QDialog):
    """设置：按「网络与下载 → 播放 → TRACKER → 多设备同步 → 其它」分区，与安卓端一致。"""

    def __init__(self, parent, engine: Engine):
        super().__init__(parent)
        self.engine = engine
        self.setObjectName("settings")
        self.setWindowTitle("设置")
        self.resize(740, 720)
        cfg = engine.cfg

        # ---------- 控件（逻辑与旧版一致，只换布局） ----------
        self.dir_edit = QLineEdit(str(engine.dl_dir))
        self.dir_edit.setCursorPosition(0)
        btn_dir = QPushButton("更改")
        btn_dir.setObjectName("ghost")
        btn_dir.clicked.connect(self.pick_dir)
        dir_box = QWidget()
        db = QHBoxLayout(dir_box)
        db.setContentsMargins(0, 0, 0, 0)
        db.setSpacing(8)
        db.addWidget(self.dir_edit, 1)
        db.addWidget(btn_dir)

        self.down_limit = QLineEdit(str(cfg.get("max_download_rate", 0)))
        self.down_limit.setFixedWidth(120)
        self.up_limit = QLineEdit(str(cfg.get("max_upload_rate", 0)))
        self.up_limit.setFixedWidth(120)

        def _chk(key: str, default=False) -> QCheckBox:
            c = QCheckBox()
            c.setChecked(bool(cfg.get(key, default)))
            return c

        self.chk_hdr = _chk("hdr_tone_mapping", True)
        self.chk_10bit = _chk("tenbit_output")
        # 10bit surface 是 macOS 单窗口 libmpv 的实现；Windows 的 --wid 路径由 mpv 自己建窗口，
        # 这个开关在 Windows 上不生效，直接隐藏避免误导。
        if sys.platform != "darwin":
            self.chk_10bit.setVisible(False)
        self.chk_spdif = _chk("audio_passthrough")
        self.chk_exclusive = _chk("audio_exclusive")
        self.chk_translate = _chk("allow_online_translate")

        self.net_mode = QComboBox()
        self.net_mode.addItem("公网（做种，自动端口映射）", "public")
        self.net_mode.addItem("仅本机 / 局域网", "local")
        self.net_mode.addItem("离线（只连手动 peer）", "off")
        self.net_mode.setFixedWidth(230)
        _mode = str(cfg.get("network_mode") or "public")
        for i in range(self.net_mode.count()):
            if self.net_mode.itemData(i) == _mode:
                self.net_mode.setCurrentIndex(i)
                break
        self.net_mode.setToolTip("公网模式会向路由器请求端口映射，并在 DHT 上公开你的 IP；\n"
                                 "不想做种/被连接时选「仅本机」或「离线」。")

        self.trk_edit = QTextEdit()
        self.trk_edit.setFixedHeight(96)
        self.trk_edit.setPlainText(str(cfg.get("trackers") or ""))
        self.trk_edit.setPlaceholderText("udp://tracker.example.com:1337/announce（每行一个）")

        self.sub_edit = QLineEdit(str(cfg.get("tracker_subs") or ""))
        self.sub_edit.setPlaceholderText("https://cf.trackerslist.com/all.txt（每行一个，可留空）")
        btn_trk_sub = QPushButton("更新")
        btn_trk_sub.setObjectName("ghost")
        btn_trk_sub.setToolTip("从上面的订阅地址拉取 tracker 列表，补到已有任务")
        btn_trk_sub.clicked.connect(self.pull_tracker_subs)
        sub_box = QWidget()
        sb = QHBoxLayout(sub_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(8)
        sb.addWidget(self.sub_edit, 1)
        sb.addWidget(btn_trk_sub)

        # 多设备同步
        self.sync_info = QLabel("")
        self.sync_info.setObjectName("rowHint")
        self.sync_info.setWordWrap(True)
        btn_sync = QPushButton("多设备同步…")
        btn_sync.setObjectName("ghost")
        btn_sync.clicked.connect(self.open_sync)
        sync_box = QWidget()
        yb = QVBoxLayout(sync_box)
        yb.setContentsMargins(0, 0, 0, 0)
        yb.setSpacing(8)
        yb.addWidget(self.sync_info)
        yb.addWidget(btn_sync, 0, Qt.AlignLeft)
        self.refresh_sync_info()

        # 其它
        btn_update = QPushButton("检查更新")
        btn_update.setObjectName("ghost")
        btn_update.clicked.connect(lambda: check_update(self.parent(), manual=True))
        btn_data = QPushButton("打开")
        btn_data.setObjectName("ghost")
        btn_data.clicked.connect(self.open_data_dir)

        # ---------- 布局 ----------
        head = QVBoxLayout()
        head.setSpacing(2)
        t = QLabel("设置")
        t.setObjectName("h1")
        s = QLabel("改动只影响本机；下载与播放相关设置保存后立即生效")
        s.setObjectName("sub")
        head.addWidget(t)
        head.addWidget(s)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(0, 0, 12, 4)
        bl.setSpacing(6)

        bl.addSpacing(4)
        bl.addWidget(self._section("网络与下载"))
        card, cl = self._card()
        bl.addWidget(card)
        self._row_wide(cl, "下载目录", "影片保存位置；空间紧张可以换到外置硬盘", dir_box)
        self._row(cl, "下载限速", "0 表示不限速，单位 KB/s，只限制 BT 下载", self.down_limit)
        self._row(cl, "上传限速", "0 表示不限速；做种上传会占用上行带宽", self.up_limit)
        self._row(cl, "BT 网络模式", "公开＝公网做种，peer 更多更快；仅本机/离线更隐蔽",
                  self.net_mode, last=True)

        bl.addSpacing(14)
        bl.addWidget(self._section("播放"))
        card, cl = self._card()
        bl.addWidget(card)
        self._row(cl, "HDR 自动色调映射", "把 HDR10/HLG 片源映射到当前显示器；SDR 片源不受影响",
                  self.chk_hdr)
        self._row(cl, "10bit 输出（实验）", "需要显示器和显卡支持；失败会自动回退 8bit", self.chk_10bit)
        self._row(cl, "音频直通 DTS/TrueHD/AC3", "需要功放/接收机支持；开错可能没声音", self.chk_spdif)
        self._row(cl, "音频独占", "避免被其它程序抢占，独占声卡", self.chk_exclusive)
        self._row(cl, "在线字幕翻译", "文本会发送到 MyMemory 免费接口，敏感内容慎用",
                  self.chk_translate, last=True)

        bl.addSpacing(14)
        bl.addWidget(self._section("TRACKER"))
        card, cl = self._card()
        bl.addWidget(card)
        self._row_wide(cl, "BT tracker", "内置列表之外再补这些，每行一个", self.trk_edit)
        self._row_wide(cl, "订阅地址", "启动时每天自动拉一次；点「更新」可立即拉取并补到已有任务",
                       sub_box, last=True)

        bl.addSpacing(14)
        bl.addWidget(self._section("多设备同步"))
        card, cl = self._card()
        bl.addWidget(card)
        self._row_wide(cl, "WebDAV / 坚果云", "电脑和手机之间同步观看记录、收藏和站点",
                       sync_box, last=True)

        bl.addSpacing(14)
        bl.addWidget(self._section("其它"))
        card, cl = self._card()
        bl.addWidget(card)
        self._row(cl, "版本", f"当前 {VERSION}", btn_update)
        self._row(cl, "数据目录", str(DATA_DIR), btn_data, last=True)
        bl.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)

        tip = QLabel("提示：限速填 0 表示不限；修改下载目录后，已下载的文件不会自动搬家。")
        tip.setObjectName("dim")
        btn_save = QPushButton("保存")
        btn_save.setObjectName("primary")
        btn_save.setDefault(True)
        btn_save.clicked.connect(self.save)
        btn_cancel = QPushButton("取消")
        btn_cancel.setObjectName("ghost")
        btn_cancel.clicked.connect(self.reject)
        bar = QHBoxLayout()
        bar.addWidget(tip, 1)
        bar.addWidget(btn_cancel)
        bar.addWidget(btn_save)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.addLayout(head)
        root.addSpacing(10)
        root.addWidget(scroll, 1)
        root.addSpacing(8)
        root.addLayout(bar)

    # ---------- 分区/卡片/行 的小工具 ----------
    def _section(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("section")
        return lab

    def _card(self):
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 4, 16, 4)
        lay.setSpacing(0)
        return card, lay

    def _divider(self) -> QFrame:
        line = QFrame()
        line.setObjectName("divider")
        line.setFixedHeight(1)
        return line

    def _row(self, lay, title: str, hint: str, ctrl: QWidget, last: bool = False):
        """一行：左边标题+说明，右边控件（复选框/下拉/输入框右对齐）。"""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 12, 0, 12)
        h.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(3)
        t = QLabel(title)
        t.setObjectName("rowTitle")
        left.addWidget(t)
        if hint:
            d = QLabel(hint)
            d.setObjectName("rowHint")
            d.setWordWrap(True)
            left.addWidget(d)
        h.addLayout(left, 1)
        h.addWidget(ctrl, 0, Qt.AlignVCenter)
        lay.addWidget(row)
        if not last:
            lay.addWidget(self._divider())

    def _row_wide(self, lay, title: str, hint: str, ctrl: QWidget, last: bool = False):
        """整行控件：标题/说明在上，长控件（文本框/多按钮）在下占满宽度。"""
        row = QWidget()
        v = QVBoxLayout(row)
        v.setContentsMargins(0, 12, 0, 12)
        v.setSpacing(7)
        t = QLabel(title)
        t.setObjectName("rowTitle")
        v.addWidget(t)
        if hint:
            d = QLabel(hint)
            d.setObjectName("rowHint")
            d.setWordWrap(True)
            v.addWidget(d)
        v.addWidget(ctrl)
        lay.addWidget(row)
        if not last:
            lay.addWidget(self._divider())

    def open_data_dir(self):
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(DATA_DIR)])
            elif os.name == "nt":
                os.startfile(str(DATA_DIR))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(DATA_DIR)])
        except Exception:
            QMessageBox.information(self, "数据目录", str(DATA_DIR))

    def refresh_sync_info(self):
        cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        if cfg.get("user"):
            state = "已启用" if cfg.get("enabled") else "未启用"
            self.sync_info.setText(f"{state} · {cfg.get('url') or ''} · 账号 {cfg.get('user')}")
        else:
            self.sync_info.setText("还没配置：点下面按钮填坚果云账号和应用密码即可启用。")

    def open_sync(self):
        p = self.parent()
        if p is None or not hasattr(p, "movie_lib"):
            QMessageBox.information(self, "提示", "请在主窗口里打开「设置 → 多设备同步」。")
            return
        SyncDialog(p, self.engine, p.history, p.movie_lib, p.site_store).exec()
        self.refresh_sync_info()

    def pull_tracker_subs(self):
        subs = self.sub_edit.text().strip()
        if not subs:
            QMessageBox.information(self, "提示", "先填订阅地址，比如 https://cf.trackerslist.com/all.txt")
            return
        cfg = self.engine.cfg
        cfg["trackers"] = self.trk_edit.toPlainText().strip()
        cfg["tracker_subs"] = subs
        self.engine.save_cfg()
        QMessageBox.information(self, "提示", "正在从订阅地址拉取，完成后会提示…")
        def work():
            added = self.engine.refresh_trackers_from_subs()
            def done():
                self.trk_edit.setPlainText(str(self.engine.cfg.get("trackers") or ""))
                QMessageBox.information(self, "完成",
                                        f"新增 {added} 个 tracker，已保存并补到已有任务。" if added
                                        else "没拉到新 tracker（检查地址或网络）。")
            QTimer.singleShot(0, done)
        threading.Thread(target=work, daemon=True).start()

    def pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择下载目录", self.dir_edit.text())
        if d:
            self.dir_edit.setText(d)

    def save(self):
        cfg = self.engine.cfg
        try:
            down = max(0, int(self.down_limit.text().strip() or 0))
            up = max(0, int(self.up_limit.text().strip() or 0))
        except ValueError:
            QMessageBox.warning(self, "限速无效", "限速请填 0 或正整数（单位 KB/s）。")
            return
        new_dir = Path(self.dir_edit.text().strip() or str(self.engine.dl_dir)).expanduser()
        if not self.engine.set_download_dir(str(new_dir)):
            QMessageBox.warning(self, "下载目录不可用",
                                f"无法创建或写入：{new_dir}\n请换一个目录。")
            return
        self.engine.set_rate_limits(down, up)
        self.engine.set_network_mode(str(self.net_mode.currentData() or "public"))
        cfg["hdr_tone_mapping"] = bool(self.chk_hdr.isChecked())
        cfg["tenbit_output"] = bool(self.chk_10bit.isChecked())
        cfg["audio_passthrough"] = bool(self.chk_spdif.isChecked())
        cfg["audio_exclusive"] = bool(self.chk_exclusive.isChecked())
        cfg["allow_online_translate"] = bool(self.chk_translate.isChecked())
        cfg["trackers"] = self.trk_edit.toPlainText().strip()
        cfg["tracker_subs"] = self.sub_edit.text().strip()
        self.engine.save_cfg()
        self.accept()


def fmt_sec(sec) -> str:
    sec = max(0, int(sec or 0))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def mpv_codec_report(mpv_exe: Path) -> tuple[bool, list[str], list[str]]:
    """读取 mpv 的 --vd=help / --ad=help，返回(命令成功, 缺视频, 缺音频)。

    不依赖 mpv 的具体版本格式，只按 “名称 (别名) - 说明” 的首列取名字；
    像 dca (dts) 这种别名也算 dts 可用。
    """
    want_v = ["h264", "hevc", "av1", "vp9", "mpeg2video", "vc1"]
    want_a = ["aac", "ac3", "eac3", "dts", "truehd", "flac"]

    def names(flag: str) -> set[str]:
        r = subprocess.run([str(mpv_exe), flag], capture_output=True, text=True,
                           timeout=10)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
        out: set[str] = set()
        for line in text.splitlines():
            m = re.match(r"^\s{2,}([A-Za-z0-9_.-]+)(?:\s+\(([^)]*)\))?\s+-\s", line)
            if not m:
                continue
            out.add(m.group(1).lower())
            if m.group(2):
                for alias in m.group(2).lower().split(","):
                    out.add(alias.strip())
        return out

    try:
        have_v, have_a = names("--vd=help"), names("--ad=help")
    except Exception:
        return False, [], []
    return True, [x for x in want_v if x not in have_v], [x for x in want_a if x not in have_a]


def doctor() -> int:
    """--doctor：不打开主界面，逐项检查运行环境。"""
    print(f"{APP_TITLE} {VERSION} 环境自检")
    print("-" * 56)
    ok = True

    macver = platform.mac_ver()[0] if sys.platform == "darwin" else ""
    print(f"系统      {platform.platform()}")
    if macver:
        print(f"macOS     {macver}")
        try:
            if int(macver.split(".")[0]) < 14:
                print("  ! PySide6 6.12 需要 macOS 14+，旧系统请装 6.8.x")
        except Exception:
            pass
    print(f"Python    {sys.version.split()[0]}  {sys.executable}")
    if sys.version_info < (3, 10):
        print("  x 需要 Python 3.10+")
        ok = False

    try:
        from PySide6 import __version__ as pyside_ver
        from PySide6.QtCore import qVersion
        print(f"PySide6   {pyside_ver} (Qt {qVersion()})")
    except Exception as e:
        print(f"PySide6   加载失败: {e}")
        ok = False

    try:
        import libtorrent as lt
        print(f"libtorrent {getattr(lt, '__version__', '?')}")
    except Exception as e:
        print(f"libtorrent 加载失败: {e}")
        ok = False

    try:
        from PySide6.QtWidgets import QApplication
        _app = QApplication.instance() or QApplication([])
        print(f"Qt 平台   {_app.platformName()}")
    except Exception as e:
        print(f"Qt 平台   启动失败: {e}")
        ok = False

    print(f"mpv 路径  {MPV_EXE}")
    if MPV_EXE.is_file():
        try:
            r = subprocess.run([str(MPV_EXE), "--version"], capture_output=True,
                               text=True, timeout=8)
            first = (r.stdout or "").splitlines()
            print(f"mpv 版本  {first[0] if first else '?'}")
        except Exception as e:
            print(f"  x mpv 无法执行: {e}")
            ok = False
        try:
            codec_ok, miss_v, miss_a = mpv_codec_report(MPV_EXE)
            if not codec_ok:
                print("解码器    无法读取 --vd=help/--ad=help（mpv 版本可能过旧）")
                ok = False
            elif miss_v or miss_a:
                print("解码器    缺少：" + "、".join(miss_v + miss_a))
                print("  x 请换完整版 mpv（mpv-lite 可能裁掉了这些解码器）")
                ok = False
            else:
                print("解码器    H.264/HEVC/AV1/VP9/MPEG-2/VC-1 + AAC/AC3/EAC3/DTS/TrueHD/FLAC 完整")
        except Exception as e:
            print(f"解码器    检查失败: {e}")
            ok = False
    else:
        print("  x 没找到 mpv，" + ("请执行 brew install mpv" if sys.platform == "darwin"
                                    else "请安装 mpv 并加入 PATH"))
        ok = False

    if sys.platform == "darwin":
        try:
            from libmpv_player import find_libmpv, MpvCore
            libp = find_libmpv()
            print(f"libmpv    {libp or '没找到'}")
            if not libp:
                print("  x 单窗口播放需要 libmpv（brew install mpv 会一并安装）")
                ok = False
            else:
                lib = MpvCore.library()
                if not hasattr(lib, "mpv_render_context_create"):
                    print("  x 这个 libmpv 不支持 render API，无法单窗口播放")
                    ok = False
        except Exception as e:
            print(f"  x libmpv 检查失败: {e}")
            ok = False

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe = DATA_DIR / ".doctor_write"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        print(f"数据目录  {DATA_DIR}（可写）")
    except Exception as e:
        print(f"数据目录  {DATA_DIR} 不可写: {e}")
        ok = False

    if MPV_EXE.is_file():
        name = f"magplayer-doctor-{os.getpid()}"
        endpoint = None
        if IS_WIN:
            arg = f"\\\\.\\pipe\\{name}"
        else:
            endpoint = str(Path(tempfile.gettempdir()) / f"{name}.sock")
            arg = endpoint
            try:
                os.unlink(endpoint)
            except OSError:
                pass
        proc = None
        ipc = None
        try:
            proc = subprocess.Popen(
                [str(MPV_EXE), "--no-config", "--idle=yes", "--force-window=no",
                 f"--input-ipc-server={arg}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(80):
                if IS_WIN or (endpoint and os.path.exists(endpoint)):
                    break
                time.sleep(0.1)
            ipc = MpvIPC(name) if IS_WIN else MpvIPC("", endpoint)
            ver = ipc.get("mpv-version")
            print(f"IPC       {'正常' if ipc.ok else '失败'}" + (f"（{ver}）" if ver else ""))
            if not ipc.ok:
                ok = False
        except Exception as e:
            print(f"IPC       异常: {e}")
            ok = False
        finally:
            if ipc:
                ipc.close()
            if proc and proc.poll() is None:
                proc.terminate()

    if sys.platform == "darwin":
        print("提示      首次运行若弹「允许 python 接受传入网络连接」，请点允许；"
              "否则 BT 外部 peer 连不进来。")
    print("-" * 56)
    print("自检通过" if ok else "自检失败，请按上面的 x 处理")
    return 0 if ok else 1


def main():
    if "--doctor" in sys.argv:
        sys.exit(doctor())
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    try:
        app.setStyle("Fusion")
    except Exception:
        pass
    app.setStyleSheet(QSS)
    data_dir = DATA_DIR
    engine = Engine(data_dir)
    history = History(data_dir / "history.json")
    streamer = StreamServer(engine)
    w = MainWindow(engine, history, streamer)
    w.show()
    if "--selftest" in sys.argv:
        print("SELFTEST window-ok", flush=True)
        QTimer.singleShot(2500, app.quit)
    if "--shot" in sys.argv:
        from PySide6.QtGui import QGuiApplication
        shot_dir = DATA_DIR if getattr(sys, "frozen", False) else BASE

        def _cap(widget, name):
            widget.raise_()
            widget.activateWindow()
            QGuiApplication.processEvents()
            # macOS 上 QScreen.grabWindow 经常拿不到窗口内容，Qt 自己渲染更可靠
            pm = widget.grab()
            pm.save(str(shot_dir / name))

        def _shot():
            _cap(w, "shot_main.png")
            dlg = ResourceDialog(w, engine, {"name": "阿凡达 2 水之道 4K"})
            dlg.show()

            def _shot2():
                _cap(dlg, "shot_lib.png")
                dlg.close()
                app.quit()

            QTimer.singleShot(1100, _shot2)

        QTimer.singleShot(1500, _shot)
    if "--playtest" in sys.argv:
        url = "av://lavfi:testsrc2=duration=20:size=1280x720:rate=25"
        dlg = PlayerDialog(str(MPV_EXE), "自测播放", url)
        dlg.show()

        def _check():
            ipc = dlg.video_widget.ipc
            w = ipc.get("width", 0)
            pos = ipc.get("time-pos", -1)
            try:
                log_dir = DATA_DIR if getattr(sys, "frozen", False) else BASE
                (log_dir / "playtest.log").write_text(
                    f"mpv_ok={bool(w)} width={w} pos={pos}\n", encoding="utf-8")
            except Exception:
                pass
            dlg.close()
            app.quit()

        QTimer.singleShot(9000, _check)
    code = app.exec()
    sys.exit(code)


if __name__ == "__main__":
    main()

