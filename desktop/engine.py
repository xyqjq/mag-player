"""
桌面版 BT 引擎：libtorrent 会话 + 任务表 + 边下边播所需的阻塞式读取。
所有对外方法都是线程安全的；界面线程只读快照。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from pathlib import Path

import libtorrent as lt

log = logging.getLogger("engine")

from media_formats import DISC_EXT, SUB_EXT, VIDEO_EXT
from storage import atomic_write_bytes, atomic_write_json, load_json_with_backup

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
        self.cfg_lock = threading.RLock()
        raw, recovered = load_json_with_backup(cfg, {})
        self.cfg = raw if isinstance(raw, dict) else {}
        if recovered:
            self.cfg_recovered = True
        self.dl_dir = Path(self.cfg.get("download_dir") or (self.base / "downloads"))
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_file = self.base / "tasks.json"
        self.torrent_dir = self.base / "torrents"
        self.resume_dir = self.base / "resume"
        self.torrent_dir.mkdir(exist_ok=True)
        self.resume_dir.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.items: dict[str, dict] = {}
        self.ses = None
        self._snap: dict[str, dict] = {}
        self._build()
        self._load_tasks()
        threading.Thread(target=self._tick, daemon=True).start()
        # tracker 订阅：启动时若离上次更新超过 20 小时，后台静默拉一次
        try:
            if (str(self.cfg.get("tracker_subs") or "").strip()
                    and time.time() - float(self.cfg.get("tracker_sub_last") or 0) > 20 * 3600):
                threading.Thread(target=self.refresh_trackers_from_subs, daemon=True).start()
        except Exception:
            pass

    # ---------------- 会话
    def network_mode(self) -> str:
        mode = str(self.cfg.get("network_mode") or "public").lower()
        return mode if mode in ("public", "local", "off") else "public"

    def _build(self):
        mode = self.network_mode()
        if mode == "off":
            listen, dht, lsd, upnp = "127.0.0.1:0", False, False, False
        elif mode == "local":
            # 只接受本机/局域网友；不主动打洞、不上公网 DHT
            listen, dht, lsd, upnp = "127.0.0.1:6881,[::1]:6881", False, True, False
        else:
            listen, dht, lsd, upnp = "0.0.0.0:6881,[::]:6881", True, True, True
        s = {
            "listen_interfaces": listen,
            "enable_dht": dht,
            "enable_lsd": lsd,
            "enable_upnp": upnp,
            "enable_natpmp": upnp,
            "announce_to_all_trackers": True,
            "announce_to_all_tiers": True,
            "connections_limit": 400,
            "download_rate_limit": max(0, int(self.cfg.get("max_download_rate", 0))) * 1024,
            "upload_rate_limit": max(0, int(self.cfg.get("max_upload_rate", 0))) * 1024,
            "alert_mask": (lt.alert.category_t.error_notification
                           | lt.alert.category_t.status_notification
                           | lt.alert.category_t.storage_notification),
        }
        self.ses = lt.session(s)
        try:
            self.ses.add_dht_node(("router.bittorrent.com", 6881))
            self.ses.add_dht_node(("dht.transmissionbt.com", 6881))
        except Exception:
            pass

    # ---------------- tracker
    DEFAULT_TRACKERS = (
        "udp://tracker.opentrackr.org:1337/announce",
        "udp://open.tracker.cl:1337/announce",
        "udp://tracker.openbittorrent.com:6969/announce",
        "udp://opentracker.i2p.rocks:6969/announce",
        "https://tracker.gbitt.info:443/announce",
        "udp://tracker.torrent.eu.org:451/announce",
    )
    TRACKER_RE = re.compile(r"""(?i)(udp|https?|wss)://[^\s"'<>,]+""")

    def custom_trackers(self):
        """用户自己填的 tracker（设置里每行一个），规范化后去重"""
        raw = str(self.cfg.get("trackers") or "")
        out = []
        for line in re.split(r"[\n,，\s]+", raw):
            u = line.strip()
            if not u or not re.match(r"(?i)(udp|https?|wss)://", u):
                continue
            if u.find("/", u.find("://") + 3) < 0:
                u += "/announce"
            if u not in out:
                out.append(u)
        return out

    def all_trackers(self):
        out = list(self.DEFAULT_TRACKERS)
        for t in self.custom_trackers():
            if t not in out:
                out.append(t)
        return out

    @classmethod
    def parse_trackers(cls, text):
        """从订阅文本里挑 tracker（每行一个或 JSON/带引号都行，支持 IPv6 方括号）"""
        found = []
        for m in cls.TRACKER_RE.finditer(text or ""):
            u = m.group().strip()
            if len(u) > 12 and ("/announce" in u or re.search(r":\d{2,5}", u)):
                if u not in found:
                    found.append(u)
        return found

    def apply_trackers_to_all(self):
        """把内置+自定义 tracker 补到所有已有任务"""
        n = 0
        for it in list(self.items.values()):
            h = it.get("h")
            if h is None:
                continue
            for t in self.all_trackers():
                try:
                    h.add_tracker(t)
                    n += 1
                except Exception:
                    pass
        return n

    def refresh_trackers_from_subs(self):
        """拉订阅地址里的 tracker，合并进自定义列表并补到已有任务，返回新增数"""
        subs = str(self.cfg.get("tracker_subs") or "").strip()
        if not subs:
            return 0
        fresh = []
        for url in re.split(r"[\n,，\s]+", subs):
            url = url.strip()
            if not url:
                continue
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "MagPlayer tracker-sub"})
                with urllib.request.urlopen(req, timeout=12) as r:
                    data = r.read(2_000_000).decode("utf-8", "ignore")
                for t in self.parse_trackers(data):
                    if t not in fresh:
                        fresh.append(t)
            except Exception as e:
                log.warning("订阅地址拉取失败 %s -> %s", url, e)
        cur = self.custom_trackers()
        added = [t for t in fresh if t not in cur]
        if added:
            self.cfg["trackers"] = "\n".join(cur + added)
            self.cfg["tracker_sub_last"] = time.time()
            self.save_cfg()
            self.apply_trackers_to_all()
            log.info("订阅更新 tracker：新增 %d 个，共 %d 个", len(added), len(cur) + len(added))
        return len(added)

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
            with self.cfg_lock:
                snapshot = dict(self.cfg)
                atomic_write_json(self.base / "config.json", snapshot)
        except Exception:
            pass

    def save_tasks(self):
        try:
            data = []
            with self.lock:
                for k, it in self.items.items():
                    prios = []
                    try:
                        prios = list(it["h"].file_priorities())
                    except Exception:
                        pass
                    data.append({"key": k, "uri": it.get("uri", ""),
                                 "name": it.get("name", ""), "added": it.get("added", 0),
                                 "paused": it.get("paused", False),
                                 "save_path": it.get("save_path", str(self.dl_dir)),
                                 "torrent_path": it.get("torrent_path", ""),
                                 "resume_path": str(self.resume_dir / f"{k}.fastresume"),
                                 "priorities": prios})
            atomic_write_json(self.tasks_file, {"items": data})
        except Exception:
            pass

    # ---------------- 设置即时生效
    def set_download_dir(self, path: str) -> bool:
        try:
            p = Path(path).expanduser().resolve()
            p.mkdir(parents=True, exist_ok=True)
            if not os.access(p, os.W_OK):
                return False
            with self.cfg_lock:
                self.cfg["download_dir"] = str(p)
                self.dl_dir = p
            self.save_cfg()
            return True
        except Exception:
            return False

    def set_rate_limits(self, down_kb: int, up_kb: int) -> None:
        down_kb, up_kb = max(0, int(down_kb)), max(0, int(up_kb))
        with self.cfg_lock:
            self.cfg["max_download_rate"] = down_kb
            self.cfg["max_upload_rate"] = up_kb
        try:
            self.ses.apply_settings({"download_rate_limit": down_kb * 1024,
                                     "upload_rate_limit": up_kb * 1024})
        except Exception:
            pass
        self.save_cfg()

    def set_network_mode(self, mode: str) -> None:
        mode = mode if mode in ("public", "local", "off") else "public"
        with self.cfg_lock:
            self.cfg["network_mode"] = mode
        self.save_cfg()
        if mode == "off":
            listen, dht, lsd, upnp = "127.0.0.1:0", False, False, False
        elif mode == "local":
            listen, dht, lsd, upnp = "127.0.0.1:6881,[::1]:6881", False, True, False
        else:
            listen, dht, lsd, upnp = "0.0.0.0:6881,[::]:6881", True, True, True
        try:
            self.ses.apply_settings({"listen_interfaces": listen, "enable_dht": dht,
                                     "enable_lsd": lsd, "enable_upnp": upnp,
                                     "enable_natpmp": upnp})
        except Exception:
            pass

    # ---------------- 元数据 / resume 持久化
    def _persist_torrent(self, key: str, it: dict) -> None:
        if not key:
            return
        tp = self.torrent_dir / f"{key}.torrent"
        if tp.exists():
            it["torrent_path"] = str(tp)
            return
        try:
            ti = it["h"].torrent_file()
            if ti is None:
                return
            data = lt.create_torrent(ti).generate()
            atomic_write_bytes(tp, data)
            it["torrent_path"] = str(tp)
        except Exception:
            pass

    def save_resume_all(self, timeout: float = 1.5) -> None:
        """退出/暂停时尽力保存 fastresume；失败不影响正常退出。"""
        with self.lock:
            items = list(self.items.items())
        if not items:
            return
        handles = {}
        for key, it in items:
            try:
                it["h"].save_resume_data()
                handles[str(it["h"].info_hashes().v1)] = (key, it)
            except Exception:
                pass
        deadline = time.time() + timeout
        done: set[str] = set()
        while time.time() < deadline and len(done) < len(handles):
            try:
                alerts = self.ses.pop_alerts()
            except Exception:
                break
            for a in alerts:
                if not isinstance(a, lt.save_resume_data_alert):
                    continue
                try:
                    h = a.handle
                    ih = str(h.info_hashes().v1)
                    key, it = handles.get(ih, (None, None))
                    if not key:
                        key = self.key_of(h)
                    data = a.resume_data
                    if key and data:
                        atomic_write_bytes(self.resume_dir / f"{key}.fastresume", data)
                        done.add(ih)
                        self._persist_torrent(key, it or {})
                except Exception:
                    continue
            time.sleep(0.05)
        for key, it in items:
            self._persist_torrent(key, it)

    def _load_tasks(self):
        raw, _ = load_json_with_backup(self.tasks_file, {"items": []})
        data = raw.get("items", []) if isinstance(raw, dict) else []
        for it in data:
            if not isinstance(it, dict):
                continue
            uri = (it.get("uri") or "").strip()
            key = str(it.get("key") or "")
            save_path = it.get("save_path") or str(self.dl_dir)
            h = None
            p = None
            # 1) 优先用 fastresume：保留已下载进度和文件优先级
            rp = Path(it.get("resume_path") or (self.resume_dir / f"{key}.fastresume"))
            if key and rp.exists():
                try:
                    p = lt.read_resume_data(rp.read_bytes())
                    p.save_path = save_path
                    p.flags |= lt.torrent_flags.sequential_download
                    if it.get("paused"):
                        p.flags |= lt.torrent_flags.paused
                    h = self.ses.add_torrent(p)
                except Exception:
                    h = None
            # 2) 没有 resume 就用保存的 .torrent
            tp = Path(it.get("torrent_path") or (self.torrent_dir / f"{key}.torrent"))
            if h is None and key and tp.exists():
                try:
                    p = lt.add_torrent_params()
                    p.ti = lt.torrent_info(str(tp))
                    p.save_path = save_path
                    p.flags |= lt.torrent_flags.sequential_download
                    if it.get("paused"):
                        p.flags |= lt.torrent_flags.paused
                    h = self.ses.add_torrent(p)
                except Exception:
                    h = None
            # 3) 最后退回磁力链接
            if h is None and uri.lower().startswith("magnet:"):
                try:
                    p = lt.parse_magnet_uri(uri)
                    p.save_path = save_path
                    p.flags |= lt.torrent_flags.sequential_download
                    if it.get("paused"):
                        p.flags |= lt.torrent_flags.paused
                    h = self.ses.add_torrent(p)
                except Exception:
                    h = None
            if h is None:
                continue
            try:
                k = self.key_of(h)
                with self.lock:
                    self.items[k] = {
                        "h": h, "save_path": save_path,
                        "added": it.get("added") or time.time(),
                        "uri": uri or ("magnet:?xt=urn:btih:" + k),
                        "name": it.get("name") or "",
                        "paused": bool(it.get("paused")),
                        "torrent_path": str(tp) if tp.exists() else "",
                    }
                prios = it.get("priorities") or []
                if prios:
                    try:
                        h.prioritize_files([int(x) for x in prios])
                    except Exception:
                        pass
            except Exception:
                continue

    # ---------------- 添加
    def add_magnet(self, uri: str) -> str:
        uri = (uri or "").strip()
        if not uri.lower().startswith("magnet:"):
            raise ValueError("只支持 magnet: 开头的磁力链接")
        p = lt.parse_magnet_uri(uri)
        for _t in self.all_trackers():
            try:
                p.trackers.append(_t)
            except Exception:
                pass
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
        for _t in self.all_trackers():
            try:
                ti.add_tracker(_t)
            except Exception:
                pass
        p = lt.add_torrent_params()
        p.ti = ti
        p.save_path = str(self.dl_dir)
        p.flags |= lt.torrent_flags.sequential_download
        p.flags &= ~lt.torrent_flags.paused
        h = self.ses.add_torrent(p)
        key = self.key_of(h)
        tp = self.torrent_dir / f"{key}.torrent"
        try:
            shutil.copy2(path, tp)
        except Exception:
            tp = None
        with self.lock:
            self.items[key] = {"h": h, "save_path": str(self.dl_dir),
                               "added": time.time(),
                               "uri": "magnet:?xt=urn:btih:" + key,
                               "name": h.status().name or "", "paused": False,
                               "torrent_path": str(tp) if tp else ""}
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
        if s.has_metadata and not it.get("torrent_path"):
            self._persist_torrent(key, it)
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
                              "sub": ext in SUB_EXT, "disc": ext in DISC_EXT,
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
        self.save_resume_all()
        self.save_tasks()
        try:
            self.ses.pause()
        except Exception:
            pass