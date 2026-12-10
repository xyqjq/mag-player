"""「多设备同步」设置页：坚果云 / 自定义 WebDAV，同步观看记录、收藏、站点。"""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QVBoxLayout)

import secrets_store
import sync as syncmod


class SyncDialog(QDialog):
    def __init__(self, parent, engine, history, library, sites):
        super().__init__(parent)
        self.engine = engine
        self.history = history
        self.library = library
        self.sites = sites
        self._busy = False
        self.setWindowTitle("多设备同步")
        self.resize(760, 660)
        cfg = syncmod.normalize(engine.cfg.get("sync") or {})
        self._cfg = cfg

        # ---------------- 头部
        title = QLabel("多设备同步")
        title.setObjectName("title")
        sub = QLabel("用坚果云 WebDAV 在电脑和手机之间同步观看记录、收藏和站点。")
        sub.setObjectName("sub")
        sub.setWordWrap(True)

        # ---------------- WebDAV 卡片
        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(22, 20, 22, 20)
        cl.setSpacing(12)

        head = QHBoxLayout()
        icon = QLabel("☁")
        icon.setStyleSheet("font-size:30px;")
        icon.setFixedWidth(48)
        icon.setAlignment(Qt.AlignCenter)
        head.addWidget(icon)
        htxt = QVBoxLayout()
        htxt.setSpacing(2)
        h1 = QLabel("WebDAV")
        h1.setObjectName("h1")
        hd = QLabel("连接自己的网盘，几台设备共用同一份数据。")
        hd.setObjectName("dim")
        hd.setWordWrap(True)
        htxt.addWidget(h1)
        htxt.addWidget(hd)
        head.addLayout(htxt, 1)
        cl.addLayout(head)

        self.server = QComboBox()
        labels = [p[0] for p in syncmod.PRESETS] + ["自定义"]
        self.server.addItems(labels)
        server_idx = {"jianguoyun": 0, "custom": 2}.get(cfg.get("server") or "jianguoyun", 0)
        if cfg.get("server") == "custom":
            server_idx = 2
        self.server.setCurrentIndex(server_idx)
        self.server.currentIndexChanged.connect(self._server_changed)

        row1 = QHBoxLayout()
        lab1 = QLabel("同步服务器")
        lab1.setMinimumWidth(90)
        row1.addWidget(lab1)
        row1.addWidget(self.server, 1)
        cl.addLayout(row1)

        self.url = QLineEdit(cfg.get("url") or syncmod.DEFAULT_URL)
        self.url.setPlaceholderText("https://dav.jianguoyun.com/dav/")
        row2 = QHBoxLayout()
        lab2 = QLabel("服务器地址")
        lab2.setMinimumWidth(90)
        row2.addWidget(lab2)
        row2.addWidget(self.url, 1)
        cl.addLayout(row2)

        self.user = QLineEdit(cfg.get("user") or "")
        self.user.setPlaceholderText("坚果云账号（邮箱）")
        legacy_pass = cfg.get("pass") or ""
        saved_pass = secrets_store.get_password(cfg.get("user") or "") or legacy_pass
        if legacy_pass and not secrets_store.get_password(cfg.get("user") or ""):
            secrets_store.set_password(cfg.get("user") or "", legacy_pass)
        self.pass_ = QLineEdit(saved_pass)
        self.pass_.setEchoMode(QLineEdit.Password)
        self.pass_.setPlaceholderText("应用密码（不是登录密码）")
        row3 = QHBoxLayout()
        lab3 = QLabel("账号")
        lab3.setMinimumWidth(90)
        row3.addWidget(lab3)
        row3.addWidget(self.user, 1)
        cl.addLayout(row3)
        row4 = QHBoxLayout()
        lab4 = QLabel("应用密码")
        lab4.setMinimumWidth(90)
        row4.addWidget(lab4)
        row4.addWidget(self.pass_, 1)
        btn_pwd = QPushButton("怎么获取？")
        btn_pwd.setObjectName("ghost")
        btn_pwd.clicked.connect(self._pwd_help)
        row4.addWidget(btn_pwd)
        cl.addLayout(row4)

        self.enable = QCheckBox("启用 WebDAV 同步（启动时 + 每 10 分钟后台同步）")
        self.enable.setChecked(bool(cfg.get("enabled")))
        cl.addWidget(self.enable)
        cl.addWidget(self._hint("坚果云：右上角头像 → 账户信息 → 安全选项 → 第三方应用管理 → 添加应用，"
                                "生成的密码填在上面。地址里别再带具体文件名，程序会自己建子目录。"))

        # ---------------- 同步内容
        c2 = QLabel("同步内容")
        c2.setObjectName("h1")
        items = cfg.get("items") or {}
        self.chk_hist = QCheckBox("观看记录")
        self.chk_hist.setToolTip("自动同步播放进度与历史记录")
        self.chk_hist.setChecked(bool(items.get("history", True)))
        self.chk_fav = QCheckBox("收藏")
        self.chk_fav.setToolTip("电影库里的收藏（按磁力链接合并）")
        self.chk_fav.setChecked(bool(items.get("favorites", True)))
        self.chk_sites = QCheckBox("站点")
        self.chk_sites.setToolTip("影视站 / 字幕站收藏（按网址合并）")
        self.chk_sites.setChecked(bool(items.get("sites", True)))

        # ---------------- 按钮
        self.status = QLabel(self._last_text())
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)
        self.btn_sync = QPushButton("立即同步")
        self.btn_sync.setObjectName("primary")
        self.btn_sync.clicked.connect(lambda: self.do_sync(None))
        self.btn_sync_hist = QPushButton("立即同步观看记录")
        self.btn_sync_hist.setObjectName("ghost")
        self.btn_sync_hist.clicked.connect(lambda: self.do_sync("history"))
        btn_save = QPushButton("保存")
        btn_save.clicked.connect(self.save)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.close)

        bar = QHBoxLayout()
        bar.addWidget(self.btn_sync_hist)
        bar.addStretch(1)
        bar.addWidget(btn_save)
        bar.addWidget(btn_close)

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 24, 26, 22)
        root.setSpacing(14)
        root.addWidget(title)
        root.addWidget(sub)
        root.addWidget(card)
        root.addWidget(c2)
        content = QHBoxLayout()
        content.setSpacing(26)
        for w, tip in ((self.chk_hist, "每 10 秒记一次，换设备接着看"),
                       (self.chk_fav, "电影库收藏，按磁力链接对齐"),
                       (self.chk_sites, "影视/字幕站，按网址对齐")):
            box = QVBoxLayout()
            box.setSpacing(2)
            box.addWidget(w)
            d = QLabel(tip)
            d.setObjectName("dim")
            box.addWidget(d)
            content.addLayout(box)
        root.addLayout(content)
        root.addSpacing(6)
        root.addWidget(self.btn_sync)
        root.addWidget(self.status)
        root.addStretch(1)
        root.addLayout(bar)
        self._server_changed()

    # ---------------- 小工具
    def _hint(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setObjectName("dim")
        lab.setWordWrap(True)
        return lab

    def _last_text(self) -> str:
        ts = float(self._cfg.get("last_sync") or 0)
        if ts:
            import time
            return "上次同步：" + time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
        return "还没同步过。填好账号和应用密码后点「立即同步」。"

    def _server_changed(self):
        idx = self.server.currentIndex()
        if idx == 0:  # 坚果云
            self.url.setText(syncmod.DEFAULT_URL)
            self.url.setEnabled(False)
        elif idx == 2:  # 自定义
            self.url.setEnabled(True)
            if self.url.text().strip() in ("", syncmod.DEFAULT_URL):
                self.url.setText("")
                self.url.setPlaceholderText("https://你的服务器/dav/目录/")
        else:
            self.url.setEnabled(True)

    def _pwd_help(self):
        QMessageBox.information(
            self, "坚果云应用密码",
            "1. 登录坚果云网页版，点右上角头像 →「账户信息」\n"
            "2. 左侧「安全选项」→ 页面下方「第三方应用管理」\n"
            "3. 点「添加应用」，名称随便填（比如 MagPlayer），生成一串密码\n"
            "4. 把生成的密码填到上面的「应用密码」里（不是你的登录密码）\n\n"
            "注意：应用密码只显示一次，忘了就删掉重新生成一个。")

    def collect(self) -> dict:
        cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        cfg["server"] = "jianguoyun" if self.server.currentIndex() == 0 else "custom"
        cfg["url"] = self.url.text().strip() or syncmod.DEFAULT_URL
        cfg["user"] = self.user.text().strip()
        if cfg["user"]:
            secrets_store.set_password(cfg["user"], self.pass_.text())
        cfg.pop("pass", None)
        cfg["enabled"] = self.enable.isChecked()
        cfg["items"] = {"history": self.chk_hist.isChecked(),
                        "favorites": self.chk_fav.isChecked(),
                        "sites": self.chk_sites.isChecked()}
        return cfg

    def save(self) -> bool:
        cfg = self.collect()
        if cfg["enabled"] and not cfg["user"]:
            QMessageBox.warning(self, "还没填账号", "启用同步前要先填坚果云账号和应用密码。")
            return False
        cfg.pop("pass", None)
        self.engine.cfg["sync"] = cfg
        try:
            self.engine.save_cfg()
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))
            return False
        self._cfg = cfg
        self.status.setText(self._last_text())
        return True

    # ---------------- 同步
    def do_sync(self, only):
        if self._busy:
            return
        if not self.save():
            return
        if not self._cfg.get("user"):
            QMessageBox.warning(self, "还没填账号", "先在「账号」里填坚果云邮箱，再填应用密码。")
            return
        self._busy = True
        self.btn_sync.setEnabled(False)
        self.btn_sync_hist.setEnabled(False)
        self.status.setText("正在同步…（坚果云高峰期可能要几秒）")

        def work():
            try:
                ok, msg = syncmod.sync_all(self.engine, self.history, self.library,
                                           self.sites, only=only)
            except Exception as e:
                ok, msg = False, f"同步失败：{e}"
            QTimer.singleShot(0, lambda: self._done(ok, msg))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, ok: bool, msg: str):
        self._busy = False
        self.btn_sync.setEnabled(True)
        self.btn_sync_hist.setEnabled(True)
        self.status.setText(msg)
        self._cfg = syncmod.normalize(self.engine.cfg.get("sync") or {})
        p = self.parent()
        if p is not None and hasattr(p, "refresh"):
            try:
                p.refresh()
            except Exception:
                pass
