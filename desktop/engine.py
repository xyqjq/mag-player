"""
桌面版 BT 引擎：libtorrent 会话 + 任务表 + 边下边播所需的阻塞式读取。
所有对外方法都是线程安全的；界面线程只读快照。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import libtorrent as lt

VIDEO_EXT = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".ts", ".m2ts",
    ".webm", ".mpg", ".mpeg", ".rmvb", ".m4v", ".3gp",
}
SUB_EXT = {".srt", ".vtt", ".ass", ".ssa"}

STATE_NAME = {
    0: "排队校验", 1: "校验文件", 2: "获取元数据", 3: "下载中",
    4: "已完成", 5: "做种中", 6: "分配空间", 7: "校验恢复数据",
}

MAGNET_RE = re.compile(r"urn:btih:([0-9a-fA-F]{40}|[a-zA-Z2-7]{32})")


def human_size(n) -> str:
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%.0f %s" % (n, u)) if u == "B" else ("%.2f %s" % (n, u))
        n /= 1024.0
    return "0 B"


def human_rate(n) -> str:
    return human_size(n) + "/s" if n and n > 0 else "0 KB/s"


class Engine:
    def __init__(self, base_dir: Path):
        self.base = Path(base_dir)
        self.base.mkdir(parents=True, exist_ok=True)
        cfg = self.base / "config.json"
        self.cfg = {}
        if cfg.exists():
            try:
                self.cfg = json.loads(cfg.read_text("utf-8"))
            except Exception:
                self.cfg = {}
        self.dl_dir = Path(self.cfg.get("download_dir") or (self.base / "downloads"))
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_file = self.base / "tasks.json"
        self.lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self.ses = None
        self._snap: dict[str, dict] = {}
        self._build()
        self._load_tasks()
        threading.Thread(target=self._tick, daemon=True).start()

    # ---------------- 会话
    def _build(self):
        s = {
            "listen_interfaces": "0.0.0.0:6881,[::]:6881",
            "enable_dht": True,
            "enable_lsd": True,
            "enable_upnp": True,
            "enable_natpmp": True,
            "announce_to_all_trackers": True,
            "announce_to_all_tiers": True,
            "connections_limit": 400,
            "download_rate_limit": int(self.cfg.get("max_download_rate", 0)) * 1024,
            "upload_rate_limit": int(self.cfg.get("max_upload_rate", 0)) * 1024,
            "alert_mask": (lt.alert.category_t.error_notification
                           | lt.alert.category_t.status_notification),
        }
        self.ses = lt.session(s)
        try:
            self.ses.add_dht_node(("router.bittorrent.com", 6881))
            self.ses.add_dht_node(("dht.transmissionbt.com", 6881))
        except Exception:
            pass

    # ---------------- 工具
    @staticmethod
    def key_of(h) -> str:
        try:
            ih = h.info_hashes()
            v1 = str(ih.v1)
            if v1 != "0" * 40:
                return v1
            return str(ih.v2)
        except Exception:
            try:
                return str(h.info_hash())
            except Exception:
                return "unknown"

    def save_cfg(self):
        try:
            (self.base / "config.json").write_text(
                json.dumps(self.cfg, ensure_ascii=False, indent=2), "utf-8")
        except Exception:
            pass

    def save_tasks(self):
        try:
            data = []
            with self.lock:
                for k, it in self.items.items():
                    data.append({"key": k, "uri": it.get("uri", ""),
                                 "name": it.get("name", ""), "added": it.get("added", 0),
                                 "paused": it.get("paused", False),
                                 "save_path": it.get("save_path", str(self.dl_dir))})
            self.tasks_file.write_text(json.dumps({"items": data}, ensure_ascii=False), "utf-8")
        except Exception:
            pass

    def _load_tasks(self):
        if not self.tasks_file.exists():
            return
        try:
            data = json.loads(self.tasks_file.read_text("utf-8")).get("items", [])
        except Exception:
            return
        for it in data:
            uri = (it.get("uri") or "").strip()
            if not uri.lower().startswith("magnet:"):
                continue
            try:
                p = lt.parse_magnet_uri(uri)
                p.save_path = it.get("save_path") or str(self.dl_dir)
                p.flags |= lt.torrent_flags.sequential_download
                if it.get("paused"):
                    p.flags |= lt.torrent_flags.paused
                h = self.ses.add_torrent(p)
                key = self.key_of(h)
                with self.lock:
                    self.items[key] = {
                        "h": h, "save_path": p.save_path,
                        "added": it.get("added") or time.time(),
                        "uri": uri, "name": it.get("name") or "",
                        "paused": bool(it.get("paused")),
                    }
            except Exception:
                continue

    # ---------------- 添加
    def add_magnet(self, uri: str) -> str:
        uri = (uri or "").strip()
        if not uri.lower().startswith("magnet:"):
            raise ValueError("只支持 magnet: 开头的磁力链接")
        p = lt.parse_magnet_uri(uri)
        p.save_path = str(self.dl_dir)
        p.flags |= lt.torrent_flags.sequential_download
        p.flags &= ~lt.torrent_flags.paused
        h = self.ses.add_torrent(p)
        key = self.key_of(h)
        with self.lock:
            if key in self.items:
                return key
            self.items[key] = {"h": h, "save_path": str(self.dl_dir),
                               "added": time.time(), "uri": uri, "name": "",
                               "paused": False}
        self.save_tasks()
        return key

    def add_torrent_file(self, path: str) -> str:
        ti = lt.torrent_info(path)
        p = lt.add_torrent_params()
        p.ti = ti
        p.save_path = str(self.dl_dir)
        p.flags |= lt.torrent_flags.sequential_download
        p.flags &= ~lt.torrent_flags.paused
        h = self.ses.add_torrent(p)
        key = self.key_of(h)
        with self.lock:
            self.items[key] = {"h": h, "save_path": str(self.dl_dir),
                               "added": time.time(),
                               "uri": "magnet:?xt=urn:btih:" + key,
                               "name": h.status().name or "", "paused": False}
        self.save_tasks()
        return key

    def get(self, key):
        with self.lock:
            return self.items.get(key)

    def remove(self, key, delete_files=False):
        it = self.get(key)
        if not it:
            return
        try:
            if delete_files:
                self.ses.remove_torrent(it["h"], lt.options_t.delete_files)
            else:
                self.ses.remove_torrent(it["h"])
        except Exception:
            pass
        with self.lock:
            self.items.pop(key, None)
        self.save_tasks()

    def toggle(self, key) -> bool:
        it = self.get(key)
        if not it:
            return False
        h = it["h"]
        paused = not bool(it.get("paused"))
        it["paused"] = paused
        try:
            if paused:
                h.pause()
            else:
                h.resume()
        except Exception:
            pass
        self.save_tasks()
        return paused

    def pause_all(self):
        with self.lock:
            items = list(self.items.items())
        for k, it in items:
            it["paused"] = True
            try:
                it["h"].pause()
            except Exception:
                pass
        self.save_tasks()

    # ---------------- 状态
    def _snapshot_one(self, key, it) -> dict:
        h = it["h"]
        s = h.status()
        ti = h.torrent_file()
        name = (s.name or it.get("name") or "获取元数据中…")
        if s.name and s.name != it.get("name"):
            it["name"] = s.name
        files = []
        if ti is not None:
            fs = ti.files()
            try:
                prog = list(h.file_progress())
            except Exception:
                prog = []
            for i in range(fs.num_files()):
                rel = fs.file_path(i)
                if "\\.pad\\" in rel or "/.pad/" in rel or rel.endswith(".pad"):
                    continue
                ext = os.path.splitext(rel)[1].lower()
                size = fs.file_size(i)
                done = int(prog[i]) if i < len(prog) else 0
                files.append({"index": i, "path": rel,
                              "name": os.path.basename(rel), "size": size,
                              "done": done, "video": ext in VIDEO_EXT,
                              "sub": ext in SUB_EXT,
                              "complete": done >= size > 0})
        return {
            "key": key,
            "name": name,
            "state": STATE_NAME.get(int(s.state), str(s.state)),
            "paused": bool(it.get("paused")),
            "progress": round(float(s.progress) * 100, 2),
            "rate": int(s.download_rate or 0),
            "up_rate": int(s.upload_rate or 0),
            "peers": int(s.num_peers or 0),
            "seeds": int(s.num_seeds or 0),
            "size": int(s.total_wanted or 0),
            "done": int(s.total_wanted_done or s.total_done or 0),
            "has_meta": bool(s.has_metadata),
            "added": it.get("added", 0),
            "uri": it.get("uri", ""),
            "save_path": it.get("save_path", str(self.dl_dir)),
            "files": files,
        }

    def snapshot(self) -> list[dict]:
        """后台刷新一次并返回列表（界面线程调用也很快，但尽量由定时器触发）"""
        out = []
        with self.lock:
            items = list(self.items.items())
        for key, it in items:
            try:
                out.append(self._snapshot_one(key, it))
            except Exception:
                out.append({"key": key, "name": it.get("name") or key,
                            "state": "异常", "progress": 0, "rate": 0, "up_rate": 0,
                            "peers": 0, "seeds": 0, "size": 0, "done": 0,
                            "has_meta": False, "added": it.get("added", 0),
                            "uri": it.get("uri", ""), "paused": it.get("paused", False),
                            "save_path": it.get("save_path", ""), "files": []})
        out.sort(key=lambda x: -(x.get("added") or 0))
        self._snap = {x["key"]: x for x in out}
        self._last_list = out
        return out

    def last_snapshot(self) -> list[dict]:
        """直接取后台线程最近一次算好的快照，不再重复计算（界面定时器用这个）"""
        lst = getattr(self, "_last_list", None)
        return lst if lst is not None else self.snapshot()

    def cached(self, key) -> dict:
        return self._snap.get(key, {})

    def totals(self):
        down = up = 0
        for it in self._snap.values():
            down += it.get("rate", 0)
            up += it.get("up_rate", 0)
        try:
            dht = self.ses.status().dht_nodes
        except Exception:
            dht = 0
        return down, up, dht

    def _tick(self):
        while True:
            time.sleep(1.0)
            try:
                self.snapshot()
            except Exception:
                pass

    # ---------------- 文件 / 流
    def file_abs(self, key, idx):
        it = self.get(key)
        if not it:
            raise ValueError("任务不存在")
        h = it["h"]
        ti = h.torrent_file()
        if ti is None:
            raise ValueError("元数据还没拿到")
        fs = ti.files()
        if idx < 0 or idx >= fs.num_files():
            raise ValueError("文件不存在")
        return it, h, ti, fs, Path(it["save_path"]) / fs.file_path(idx)

    def file_complete(self, key, idx) -> bool:
        try:
            _, h, ti, fs, path = self.file_abs(key, idx)
            prog = list(h.file_progress())
            return idx < len(prog) and int(prog[idx]) >= fs.file_size(idx) > 0
        except Exception:
            return False

    def boost_file(self, key, idx):
        """播放时优先下载这个文件"""
        try:
            it = self.get(key)
            if not it:
                return
            h = it["h"]
            ti = h.torrent_file()
            if ti is None:
                return
            fs = ti.files()
            n = fs.num_files()
            if sys.platform != "darwin":
                # Windows/Linux 保持 2.4/2.5 原有逻辑，不改旧版行为
                prios = [0] * n
                if 0 <= idx < n:
                    prios[idx] = 7
                h.prioritize_files(prios)
                h.set_sequential_download(True)
                return
            # macOS：不能把播放文件设成 7（最高优先级）。libtorrent 在 piece
            # priority 7 下会打乱顺序抢块，实测首片要等到快下完才来；单文件
            # 直接保持默认优先级 + sequential 即可，多文件把别的文件设为 0、
            # 播放文件保持默认 4，仍然按顺序下。
            if n > 1:
                prios = [0] * n
                if 0 <= idx < n:
                    prios[idx] = 4
                h.prioritize_files(prios)
            h.set_sequential_download(True)
            # 播放起点附近的分片给 deadline，保证第一个数据包尽快到
            piece_len = ti.piece_length()
            first = fs.file_offset(idx) // piece_len if 0 <= idx < n else 0
            for k in range(first, min(first + 8, ti.num_pieces())):
                try:
                    h.set_piece_deadline(k, 800 + (k - first) * 200)
                except Exception:
                    break
        except Exception:
            pass

    def restore_files(self, key) -> bool:
        """撤销「只下当前集」：把任务里所有文件恢复成默认下载优先级（4 = libtorrent 默认）"""
        try:
            it = self.get(key)
            if not it:
                return False
            h = it["h"]
            ti = h.torrent_file()
            if ti is None:
                return False
            n = ti.files().num_files()
            if n <= 0:
                return False
            h.prioritize_files([4] * n)
            return True
        except Exception:
            return False

    def wait_piece(self, h, ti, piece, idle_timeout=45.0, hard_timeout=600.0):
        piece_len = ti.piece_length()
        t0 = time.time()
        last_done = -1
        last_move = time.time()
        while True:
            try:
                if h.have_piece(piece):
                    return True
            except Exception:
                return False
            try:
                st = h.status()
                done = st.total_done
            except Exception:
                return False
            if done != last_done:
                last_done = done
                last_move = time.time()
            if time.time() - last_move > idle_timeout:
                return False
            if time.time() - t0 > hard_timeout:
                return False
            for k in range(piece, piece + 8):
                try:
                    h.set_piece_deadline(k, 1200 + (k - piece) * 400)
                except Exception:
                    break
            time.sleep(0.12)

    def read_stream(self, key, idx, start, length):
        """从文件 start 处读 length 字节，未下载的部分阻塞等待 —— 边下边播的关键"""
        it, h, ti, fs, path = self.file_abs(key, idx)
        foff = fs.file_offset(idx)
        piece_len = ti.piece_length()

        def gen():
            pos = start
            end = start + length
            if sys.platform == "darwin":
                # macOS：刚开始播放时文件可能还没被 libtorrent 创建，等一会儿再打开，
                # 否则 HTTP 会立刻返回空 body，mpv 收到 0 字节就直接放弃。
                f = None
                t_open = time.time()
                while f is None:
                    try:
                        f = open(path, "rb")
                    except OSError:
                        if time.time() - t_open > 60:
                            return
                        time.sleep(0.15)
            else:
                try:
                    f = open(path, "rb")
                except Exception:
                    return
            with f:
                idle = 0.0
                while pos < end:
                    p = (foff + pos) // piece_len
                    if not self.wait_piece(h, ti, p):
                        return
                    n = int(min(piece_len - ((foff + pos) % piece_len),
                                end - pos, 4 * 1024 * 1024))
                    if n <= 0:
                        return
                    f.seek(pos)
                    data = f.read(n)
                    if data:
                        pos += len(data)
                        idle = 0.0
                        yield data
                    else:
                        idle += 0.15
                        if idle > 45:
                            return
                        time.sleep(0.15)

        return gen()

    def shutdown(self):
        self.save_tasks()
        try:
            self.ses.pause()
        except Exception:
            pass