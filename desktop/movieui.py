"""电影库界面：海报墙（封面 + 片名），支持收藏、添加本地影片、直接播放。"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from engine import human_size
from disc import DiscError, DiscImage
from media_formats import disc_filter, is_subtitle, video_filter

PW, PH = 170, 254
COLS = 5


def _fmt_size(n) -> str:
    try:
        return human_size(int(n or 0))
    except Exception:
        return "-"


def placeholder_poster(title: str, w=PW, h=PH) -> QPixmap:
    pm = QPixmap(w, h)
    pm.fill(QColor("#0d1520"))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0.0, QColor("#16263c"))
    g.setColorAt(1.0, QColor("#1b1430"))
    p.fillRect(0, 0, w, h, QBrush(g))
    p.setPen(QColor(255, 255, 255, 26))
    for i in range(0, h, 6):
        p.drawLine(0, i, w, i)
    p.setPen(QColor("#7fa6d9"))
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(46)
    f.setBold(True)
    p.setFont(f)
    ch = (title or "?").strip()[:1] or "?"
    p.drawText(QRectF(0, h * 0.30, w, 70), Qt.AlignCenter, ch)
    f2 = QFont("Microsoft YaHei UI")
    f2.setPixelSize(12)
    p.setFont(f2)
    p.setPen(QColor("#5d7794"))
    p.drawText(QRectF(0, h * 0.30 + 70, w, 24), Qt.AlignCenter, "MagPlayer")
    p.end()
    return pm


class CoverCard(QFrame):
    play = Signal(dict)
    ctx = Signal(dict, object)

    def __init__(self, item: dict, poster: str, parent=None):
        super().__init__(parent)
        self.item = item
        self.setObjectName("covercard")
        self.setFixedWidth(PW + 12)
        self.setStyleSheet(
            "QFrame#covercard{background-color:#0f1722;border:1px solid #1b2534;border-radius:12px;}"
            "QFrame#covercard:hover{border:1px solid #3d8bfd;background-color:#121d2b;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 8)
        lay.setSpacing(6)

        self.poster = QLabel()
        self.poster.setFixedSize(PW, PH)
        self.poster.setAlignment(Qt.AlignCenter)
        self.poster.setStyleSheet("border-radius:8px;")
        self.set_poster(poster)
        lay.addWidget(self.poster)

        t = QLabel()
        t.setTextFormat(Qt.PlainText)
        t.setWordWrap(True)
        t.setFixedHeight(38)
        t.setStyleSheet("color:#e8eef7;font-size:12px;font-weight:600;")
        t.setText(self._clip(item.get("title") or "未命名", 26))
        t.setToolTip(item.get("title") or "")
        lay.addWidget(t)

        meta = QLabel(self._meta(item))
        meta.setStyleSheet("color:#7d8ea3;font-size:11px;")
        lay.addWidget(meta)
        if item.get("kind") == "fav":
            self.setToolTip("收藏（还没下载）· 右键可以加入下载")

    @staticmethod
    def _clip(s: str, n: int) -> str:
        return s if len(s) <= n else s[:n] + "…"

    def _meta(self, item) -> str:
        if item.get("kind") == "task":
            if item.get("complete"):
                return f"已下载 · {_fmt_size(item.get('size'))}"
            return f"下载中 {item.get('progress', 0):.0f}%"
        if item.get("kind") == "local":
            return f"本地 · {_fmt_size(item.get('size'))}"
        return "收藏 · 未下载"

    def set_poster(self, path: str):
        pm = None
        if path and Path(path).exists():
            raw = QPixmap(str(path))
            if not raw.isNull():
                pm = raw.scaled(PW, PH, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                if pm.width() > PW:
                    pm = pm.copy(int((pm.width() - PW) / 2), 0, PW, min(PH, pm.height()))
        if pm is None:
            pm = placeholder_poster(self.item.get("title") or "")
        self.poster.setPixmap(pm)
        self.poster.setCursor(Qt.PointingHandCursor)

    def mouseDoubleClickEvent(self, e):
        self.play.emit(self.item)
        super().mouseDoubleClickEvent(e)

    def contextMenuEvent(self, e):
        self.ctx.emit(self.item, e.globalPos())


class MovieLibraryDialog(QDialog):
    def __init__(self, parent, engine, streamer, history, lib, mpv_exe: str):
        super().__init__(parent)
        self.engine, self.streamer, self.history = engine, streamer, history
        self.lib, self.mpv_exe = lib, mpv_exe
        self.setWindowTitle("电影库 · 收藏 / 已下载 / 本地影片")
        self.resize(1080, 760)
        self.setStyleSheet("QDialog{background-color:#0a0e14;}")
        self.cards: dict[str, CoverCard] = {}
        self.filter = "all"
        self.items_cache: list[dict] = []

        head = QHBoxLayout()
        title = QLabel("电影库")
        title.setStyleSheet("font-size:18px;font-weight:700;color:#e8eef7;")
        self.sub = QLabel("")
        self.sub.setStyleSheet("color:#7d8ea3;font-size:12px;")
        head.addWidget(title)
        head.addWidget(self.sub)
        head.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜片名（回车刷新）")
        self.search.setFixedWidth(200)
        self.search.returnPressed.connect(self.refresh)
        # 输入防抖：每次按键都重建网格太重，停手 280ms 再刷新
        self._search_t = QTimer(self)
        self._search_t.setSingleShot(True)
        self._search_t.setInterval(280)
        self._search_t.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda *_: self._search_t.start())
        head.addWidget(self.search)

        chips = QHBoxLayout()
        self.chip_btns = {}
        for key, text in [("all", "全部"), ("done", "已下载"), ("doing", "下载中"),
                          ("fav", "收藏"), ("local", "本地")]:
            b = QPushButton(text)
            b.setObjectName("ghost")
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            self.chip_btns[key] = b
            chips.addWidget(b)
        chips.addStretch(1)
        b_local = QPushButton("＋ 添加本地影片")
        b_local.clicked.connect(self.add_local)
        b_disc = QPushButton("＋ 打开光盘镜像")
        b_disc.clicked.connect(self.open_disc)
        b_fav = QPushButton("＋ 收藏磁力")
        b_fav.clicked.connect(self.add_magnet)
        b_ref = QPushButton("刷新")
        b_ref.setObjectName("ghost")
        b_ref.clicked.connect(self.refresh)
        chips.addWidget(b_local)
        chips.addWidget(b_disc)
        chips.addWidget(b_fav)
        chips.addWidget(b_ref)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}")
        self.host = QWidget()
        self.grid = QGridLayout(self.host)
        self.grid.setContentsMargins(6, 6, 6, 6)
        self.grid.setSpacing(12)
        self.scroll.setWidget(self.host)

        self.tip = QLabel("双击卡片播放 · 右键收藏 / 换海报 / 重命名 / 在文件夹中显示")
        self.tip.setStyleSheet("color:#5d7794;font-size:11px;")

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 10)
        root.addLayout(head)
        root.addLayout(chips)
        root.addWidget(self.scroll, 1)
        root.addWidget(self.tip)

        self.refresh()
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._poll_covers)
        self._poll.start(2500)

    # ---------------- 数据
    def set_filter(self, key: str):
        self.filter = key
        for k, b in self.chip_btns.items():
            b.setChecked(k == key)
        self.refresh()

    def refresh(self):
        snap = []
        try:
            # 后台 _tick 已经算好快照；界面线程不要重复遍历整个种子文件列表
            snap = self.engine.last_snapshot()
        except Exception:
            snap = []
        items = self.lib.items(snap)
        q = self.search.text().strip().lower()
        if q:
            items = [x for x in items if q in (x.get("title") or "").lower()
                     or q in (x.get("task_name") or "").lower()]
        if self.filter == "done":
            items = [x for x in items if x.get("complete")]
        elif self.filter == "doing":
            items = [x for x in items if x.get("kind") == "task" and not x.get("complete")]
        elif self.filter == "fav":
            items = [x for x in items if x.get("kind") == "fav" or x.get("fav")]
        elif self.filter == "local":
            items = [x for x in items if x.get("kind") == "local"]
        self.items_cache = items
        done = sum(1 for x in items if x.get("complete"))
        self.sub.setText(f"共 {len(items)} 部 · 已下载 {done} 部")
        self._render()

    def _render(self):
        ids = [x["id"] for x in self.items_cache]
        if ids == getattr(self, "_shown_ids", None) and self.cards:
            for item in self.items_cache:
                card = self.cards.get(item["id"])
                if card is not None:
                    card.item = item
            return
        self._shown_ids = ids
        for iid, card in list(self.cards.items()):
            if iid not in ids:
                self.grid.removeWidget(card)
                card.deleteLater()
                self.cards.pop(iid, None)
        if not self.items_cache:
            if getattr(self, "_empty_shown", False):
                return
            self._empty_shown = True
            lbl = QLabel("这里还没有片子。\n把磁力加进去下载完会自动出现；也可以点「＋ 添加本地影片」把手上的片子收进来。")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet("color:#7d8ea3;font-size:13px;")
            self.grid.addWidget(lbl, 0, 0, 1, COLS)
            return
        self._empty_shown = False
        for i, item in enumerate(self.items_cache):
            poster = self.lib.poster_of(item["id"])
            card = self.cards.get(item["id"])
            if card is None:
                card = CoverCard(item, poster, self.host)
                card.play.connect(self.play_item)
                card.ctx.connect(self.open_menu)
                self.cards[item["id"]] = card
            else:
                card.item = item
                if poster and poster != getattr(card, "_shown", ""):
                    card.set_poster(poster)
            self.grid.addWidget(card, i // COLS, i % COLS)
            card._shown = poster
            if not poster:
                vp = self._video_path(item)
                if vp:
                    self.lib.request_cover(item["id"], vp)
        row = len(self.items_cache) // COLS + 1
        self.grid.setRowStretch(row, 1)
        for c in range(COLS):
            self.grid.setColumnStretch(c, 1)

    def _poll_covers(self):
        for iid, card in list(self.cards.items()):
            p = self.lib.poster_of(iid)
            if p and getattr(card, "_shown", "") != p:
                card.set_poster(p)
                card._shown = p

    # ---------------- 播放
    def _video_path(self, item) -> str:
        if item.get("path"):
            return item["path"]
        if item.get("kind") == "task" and item.get("key"):
            try:
                _it, _h, _ti, _fs, p = self.engine.file_abs(item["key"], item["index"])
                return str(p)
            except Exception:
                return ""
        return ""

    def _wire_player(self, dlg):
        dlg.ended.connect(dlg.close)
        dlg.failed.connect(lambda msg: (QMessageBox.warning(self, "播放失败", msg), dlg.close()))

    def play_item(self, item: dict):
        from player import PlayerDialog, mpv_missing_text

        if not Path(self.mpv_exe).exists():
            QMessageBox.warning(self, "缺少 mpv 播放内核", mpv_missing_text(self.mpv_exe))
            return
        if item.get("kind") == "fav":
            if item.get("magnet"):
                try:
                    self.engine.add_magnet(item["magnet"])
                    self.tip.setText("这部是收藏，已直接加入下载列表，下一点就能边下边播")
                except Exception as e:
                    self.tip.setText("加入下载失败：" + str(e))
            else:
                self.tip.setText("这部还没有磁力链接，右键可以删掉")
            return
        if item.get("kind") == "task":
            if not item.get("complete"):
                self.tip.setText(f"还没下完（{item.get('progress', 0):.0f}%），用边下边播打开中…")
            self.engine.boost_file(item["key"], item["index"])
            if self.engine.file_complete(item["key"], item["index"]):
                try:
                    _it, _h, _ti, _fs, p = self.engine.file_abs(item["key"], item["index"])
                    url = str(p)
                except Exception:
                    url = self.streamer.url(item["key"], item["index"])
            else:
                url = self.streamer.url(item["key"], item["index"])
            title = item.get("title") or "播放"
            subs = []
            try:
                vp = self._video_path(item)
                base = Path(vp).stem.lower()
                for d in {Path(vp).parent, self.engine.dl_dir}:
                    for p in Path(d).glob("*"):
                        if is_subtitle(p) and p.stem.lower().startswith(base):
                            subs.append(str(p))
            except Exception:
                pass
            dlg = PlayerDialog(self.mpv_exe, title, url, sub_candidates=subs,
                               parent=None, settings=self.engine.cfg)
            self._wire_player(dlg)
            dlg.setAttribute(Qt.WA_DeleteOnClose, True)
            owner = self.parent()
            if owner is not None and hasattr(owner, "players"):
                owner.players.append(dlg)
            dlg.show()
            return
        # 本地文件
        path = item.get("path") or ""
        if not path or not Path(path).exists():
            QMessageBox.warning(self, "找不到文件", "这个文件已经不在原来的位置了。")
            return
        dlg = PlayerDialog(self.mpv_exe, item.get("title") or Path(path).name, path,
                           parent=None, settings=self.engine.cfg)
        self._wire_player(dlg)
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        owner = self.parent()
        if owner is not None and hasattr(owner, "players"):
            owner.players.append(dlg)
        dlg.show()

    # ---------------- 右键菜单
    def open_menu(self, item: dict, pos):
        m = QMenu(self)
        a_play = m.addAction("▶ 播放")
        m.addSeparator()
        mag = item.get("magnet") or ""
        if item.get("kind") == "fav" or (mag and self.lib.is_fav(mag)):
            a_fav = m.addAction("★ 取消收藏")
        else:
            a_fav = m.addAction("☆ 收藏到电影库")
        a_poster = m.addAction("🖼 换一张海报…")
        a_rename = m.addAction("✎ 改片名…")
        if item.get("kind") == "task" and not item.get("complete"):
            a_dl = m.addAction("⬇ 只下这一部（优先下载）")
        else:
            a_dl = None
        if item.get("kind") == "local":
            a_dir = m.addAction("📁 在文件夹中显示")
            a_del = m.addAction("从电影库移除")
        else:
            a_dir = m.addAction("📁 在文件夹中显示") if self._video_path(item) else None
            a_del = None
        if mag:
            a_copy = m.addAction("复制磁力链接")
        else:
            a_copy = None
        act = m.exec(pos)
        if act is None:
            return
        if act == a_play:
            self.play_item(item)
        elif act == a_fav:
            if item.get("kind") == "fav" or (mag and self.lib.is_fav(mag)):
                self.lib.del_fav(mag)
                self.tip.setText("已取消收藏")
            else:
                self.lib.add_fav(item.get("title") or "", mag)
                self.tip.setText("已收藏进电影库")
            self.refresh()
        elif act == a_poster:
            f, _ = QFileDialog.getOpenFileName(self, "选一张海报图片", "",
                                               "图片 (*.jpg *.jpeg *.png *.webp *.bmp)")
            if f:
                self.lib.set_poster(item["id"], f)
                if item["id"] in self.cards:
                    self.cards[item["id"]].set_poster(f)
                    self.cards[item["id"]]._shown = f
                self.tip.setText("海报已更新")
        elif act == a_rename:
            new, ok = QInputDialog.getText(self, "改片名", "片名：", text=item.get("title") or "")
            if ok and new.strip():
                self.lib.set_title(item["id"], new.strip())
                self.refresh()
        elif a_dl is not None and act == a_dl:
            self.engine.boost_file(item["key"], item["index"])
            self.tip.setText("已把这个文件设为最高优先级")
        elif a_dir is not None and act == a_dir:
            p = self._video_path(item) or item.get("path") or ""
            if p:
                try:
                    subprocess_open_folder(p)
                except Exception:
                    pass
        elif act == a_del:
            self.lib.hide(item["id"])
            if item.get("path"):
                self.lib.del_local(item["path"])
            self.refresh()
        elif a_copy is not None and act == a_copy and mag:
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(mag)
            self.tip.setText("磁力已复制")

    # ---------------- 添加
    def add_local(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "添加本地影片（可多选）", str(self.engine.dl_dir),
            video_filter())
        n = 0
        for f in files or []:
            if self.lib.add_local(f):
                n += 1
        if n:
            self.tip.setText(f"已添加 {n} 部本地影片")
            self.refresh()

    def open_disc(self):
        """挂载 ISO/IMG，列出 BDMV/VIDEO_TS 标题，选一个播放；窗口关闭时卸载。"""
        from player import PlayerDialog, mpv_missing_text

        if not Path(self.mpv_exe).exists():
            QMessageBox.warning(self, "缺少 mpv 播放内核", mpv_missing_text(self.mpv_exe))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "打开光盘镜像（ISO/IMG）", str(self.engine.dl_dir), disc_filter())
        if not path:
            return
        img = DiscImage(path)
        try:
            img.mount()
            titles = img.titles()
        except (DiscError, OSError, RuntimeError) as e:
            img.unmount()
            QMessageBox.warning(self, "无法打开光盘镜像", str(e))
            return
        if not titles:
            img.unmount()
            QMessageBox.information(self, "没有找到视频",
                                    "镜像里没有 BDMV/STREAM/*.m2ts 或 VIDEO_TS/*.VOB。")
            return
        labels = [f"{t['name']}    {_fmt_size(t['size'])}" for t in titles]
        label, ok = QInputDialog.getItem(self, "选择光盘标题", "这个镜像里有多个视频，选一个播放：",
                                         labels, 0, False)
        if not ok:
            img.unmount()
            return
        t = titles[labels.index(label)]
        try:
            dlg = PlayerDialog(self.mpv_exe, t["name"], t["path"], parent=None,
                               settings=self.engine.cfg, on_closed=img.unmount)
        except Exception:
            img.unmount()
            raise
        self._wire_player(dlg)
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        owner = self.parent()
        if owner is not None and hasattr(owner, "players"):
            owner.players.append(dlg)
        else:
            dlg._disc_keep = img

    def add_magnet(self):
        text, ok = QInputDialog.getText(self, "收藏磁力", "粘贴磁力链接（也可以先写片名）：")
        if not ok or not text.strip():
            return
        mag = text.strip()
        if "magnet:" not in mag.lower():
            QMessageBox.information(self, "提示", "这里要填 magnet: 开头的链接。")
            return
        title, ok2 = QInputDialog.getText(self, "片名", "给这部片子起个名字：",
                                          text=self.lib.clean_name(mag))
        self.lib.add_fav((title or "").strip() or "未命名", mag)
        self.refresh()


def subprocess_open_folder(path: str):
    import subprocess, sys
    f = str(Path(path))
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", f],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", f])
    else:
        subprocess.Popen(["xdg-open", str(Path(f).parent)])