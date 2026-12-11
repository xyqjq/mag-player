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


# ---------------- 读位置驱动的下载调度（边下边播）
# 全局最近创建的引擎：界面线程拿不到 Engine 引用时（例如播放器只拿到 HTTP 地址），
# 用 active_engine() 读取下载/任务快照，只读、不建会话。
_ACTIVE_ENGINE = None


def active_engine():
    eng = _ACTIVE_ENGINE
    return eng if eng is not None else None


def piece_runs(missing, max_runs: int = 40) -> str:
    """把缺失分片连续段压成 "215-216 222-225 …" 形式，最多列 max_runs 段。"""
    runs = []
    start = prev = None
    for q in missing:
        if start is None:
            start = prev = q
        elif q == prev + 1:
            prev = q
        else:
            runs.append((start, prev))
            start = prev = q
    if start is not None:
        runs.append((start, prev))
    parts = []
    for a, b in runs[:max_runs]:
        parts.append(str(a) if a == b else "%d-%d" % (a, b))
    if len(runs) > max_runs:
        parts.append("…")
    return " ".join(parts)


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
        # 边下边播：读指针窗口状态与节流表（prio 锁只保护这些字段，不与 self.lock 嵌套）
        self._prio_lock = threading.RLock()
        self._read_win: dict[str, dict] = {}  # key -> {idx, p0, p1, cut, win_last, t_apply}
        self._read_call: dict[str, float] = {}  # key -> 上次 prioritize_read 调用时间
        self._read_active: dict[str, int] = {}  # key -> 正在读的 HTTP 连接数
        self._holes_last: dict[tuple, float] = {}  # (key, idx) -> 上次缺片统计时间
        self._read_restore: dict[str, tuple] = {}  # key -> (file_priorities, piece_prios)
        self._build()
        self._load_tasks()
        global _ACTIVE_ENGINE
        _ACTIVE_ENGINE = self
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

    # ---------------- 边下边播：按 HTTP 读位置设分片优先级
    def _set_piece_priorities(self, h, prios) -> bool:
        """整表下发分片优先级；老版本没有 prioritize_pieces 时退化为逐片设置。"""
        try:
            h.prioritize_pieces(prios)
            return True
        except Exception:
            pass
        try:
            for i, p in enumerate(prios):
                h.piece_priority(i, p)
            return True
        except Exception:
            return False

    def _restore_prios_for(self, h, n, key) -> list:
        """按当前「文件优先级」推出分片默认优先级，供退出播放窗口时还原。

        不能一律还原成 4：boost_file 只把播放文件设高、其它文件设 0，
        一律 4 会把整包所有文件重新拉起来（破坏既有行为）。
        """
        try:
            fps = tuple(int(x) for x in h.file_priorities())
        except Exception:
            fps = ()
        k = str(key)
        with self._prio_lock:
            cached = self._read_restore.get(k)
        if cached is not None and cached[0] == fps and len(cached[1]) == n:
            return cached[1]
        prios = [4] * n
        if fps:
            try:
                fs = h.torrent_file().files()
                for q in range(n):
                    try:
                        fi = fs.file_index_at_piece(q)
                    except Exception:
                        break
                    if 0 <= fi < len(fps):
                        prios[q] = max(0, min(7, fps[fi]))
            except Exception:
                pass
        with self._prio_lock:
            self._read_restore[k] = (fps, prios)
        return prios

    def _read_enter(self, key):
        k = str(key)
        with self._prio_lock:
            self._read_active[k] = self._read_active.get(k, 0) + 1

    def _read_exit(self, key):
        k = str(key)
        with self._prio_lock:
            left = max(0, self._read_active.get(k, 0) - 1)
            if left:
                self._read_active[k] = left
            else:
                self._read_active.pop(k, None)
            self._read_call.pop(k, None)
        if not left:
            self.release_read(k)

    def prioritize_read(self, key, idx, pos, ahead=16 * 1024 * 1024,
                        min_interval=1.0, refresh=3.0) -> bool:
        """按当前读指针 pos 调度下载：把播放窗口外的分片优先级清零，窗口内设最高。

        - 窗口 [p0, p1]：p0 覆盖 pos，p1 覆盖 pos+16MB（且不超出该文件末片）；
          cut = max(文件首片, p0-1)，win_last = min(文件末片, p1+8)；
          窗口已全部下完时 win_last 放到文件末片，让顺序下载自然往前跑。
        - 窗口外一律 0（完全不抓），窗口内 7；p0..p0+8 再设 piece_deadline。
        - 1s 节流；同一窗口 3s 内不重复下发；切换窗口时清掉旧窗口的 deadline。
        - 返回是否真的下发了一次优先级。
        """
        try:
            k = str(key)
            now = time.time()
            with self._prio_lock:
                if now - self._read_call.get(k, 0.0) < min_interval:
                    return False
                self._read_call[k] = now
            it, h, ti, fs, _path = self.file_abs(k, idx)
            n = ti.num_pieces()
            piece_len = ti.piece_length()
            if n <= 0 or piece_len <= 0:
                return False
            foff, fsize = fs.file_offset(idx), fs.file_size(idx)
            if fsize <= 0:
                return False
            self._restore_prios_for(h, n, k)
            at = max(0, min(int(pos or 0), fsize - 1))
            p0 = max(0, (foff + at) // piece_len)
            p1 = min(n - 1, (foff + at + ahead) // piece_len)
            p_first = max(0, foff // piece_len)
            p_last = min(n - 1, (foff + fsize - 1) // piece_len)
            p0 = min(max(p0, p_first), p_last)
            p1 = min(max(p1, p0), p_last)
            cut = max(p_first, p0 - 1)
            win_last = min(p_last, p1 + 8)
            applied = False
            with self._prio_lock:
                st = self._read_win.get(k)
                same = (st is not None and st.get("idx") == idx
                        and st.get("p0") == p0 and st.get("p1") == p1
                        and st.get("cut") == cut)
                stale = st is None or now - st.get("t_apply", 0.0) >= refresh
                if not same and st is not None:
                    stale = True
                if not stale:
                    return False
                # 窗口内已全部下完：把下载范围放到文件末尾，避免整个任务停转
                try:
                    win_done = all(h.have_piece(q) for q in range(p0, p1 + 1))
                except Exception:
                    win_done = False
                if win_done:
                    win_last = p_last
                try:
                    if not h.status().sequential_download:
                        h.set_sequential_download(True)
                except Exception:
                    pass
                # 清掉旧窗口（可能是别的文件/别的读位置）遗留的 deadline，否则会一直抢窗口外的块
                old = st
                if old is not None:
                    for q in range(old.get("p0", 0), old.get("p1", -1) + 1):
                        if q < p0 or q > p1:
                            try:
                                h.reset_piece_deadline(q)
                            except Exception:
                                pass
                prios = [0] * n
                for q in range(cut, win_last + 1):
                    prios[q] = 7
                if self._set_piece_priorities(h, prios):
                    applied = True
                for j, q in enumerate(range(p0, min(p0 + 9, p1 + 1))):
                    try:
                        h.set_piece_deadline(q, 1000 + 200 * j)
                    except Exception:
                        break
                self._read_win[k] = {"idx": idx, "p0": p0, "p1": p1,
                                     "cut": cut, "win_last": win_last,
                                     "t_apply": now}
            if applied:
                self._log_read_window(key, h, p0, p1, cut)
            return applied
        except Exception as e:
            log.debug("prioritize_read 失败：%s", e)
            return False

    def release_read(self, key) -> bool:
        """所有 HTTP 读连接都断了：清 deadline，把分片恢复默认优先级（不再卡下载）。"""
        k = str(key)
        try:
            with self._prio_lock:
                st = self._read_win.pop(k, None)
                self._read_call.pop(k, None)
                cached = self._read_restore.pop(k, None)
            if st is None:
                return False
            it = self.get(k)
            if not it:
                return False
            h = it["h"]
            ti = h.torrent_file()
            if ti is None:
                return False
            try:
                h.clear_piece_deadlines()
            except Exception:
                pass
            if cached is not None and len(cached[1]) == ti.num_pieces():
                prios = cached[1]
            else:
                prios = [4] * ti.num_pieces()
            got = self._set_piece_priorities(h, prios)
            if got:
                log.info("读指针优先 释放 %s：恢复分片默认优先级", k[:8])
            return got
        except Exception:
            return False

    def _log_read_window(self, key, h, p0, p1, cut):
        try:
            st = h.status()
            try:
                seq = bool(st.sequential_download)
            except Exception:
                seq = None
            try:
                p0_prio = int(h.piece_priority(p0))
            except Exception:
                p0_prio = -1
            try:
                has = bool(h.have_piece(p0))
            except Exception:
                has = False
            try:
                peers = int(st.num_peers)
            except Exception:
                peers = 0
            log.info("读指针优先 %s 顺序=%s cut=%d p0=%d p1=%d 该片优先级=%s 已下=%s peers=%s dl=%s st=%s",
                     str(key)[:8], seq, cut, p0, p1, p0_prio, has, peers,
                     human_rate(getattr(st, "download_rate", 0)),
                     STATE_NAME.get(getattr(st, "state", -1), "?"))
        except Exception:
            pass

    def log_holes(self, key, idx):
        """把该文件还缺的分片压缩成区间打日志（同一 key+idx 60s 最多一次）。"""
        try:
            k = str(key)
            now = time.time()
            with self._prio_lock:
                last = self._holes_last.get((k, int(idx)))
                if last is not None and now - last < 60.0:
                    return
                self._holes_last[(k, int(idx))] = now
            it, h, ti, fs, _path = self.file_abs(k, idx)
            n = ti.num_pieces()
            piece_len = ti.piece_length()
            fsize = fs.file_size(idx)
            foff = fs.file_offset(idx)
            if n <= 0 or piece_len <= 0 or fsize <= 0:
                return
            first = max(0, foff // piece_len)
            last = min(n - 1, (foff + fsize - 1) // piece_len)
            missing = [q for q in range(first, last + 1) if not h.have_piece(q)]
            total = last - first + 1
            if not missing:
                log.info("缺片 0 片 / %d 共约 0MB：无缺失", total)
                return
            miss_bytes = 0
            for q in missing:
                lo = max(foff, q * piece_len)
                hi = min(foff + fsize, (q + 1) * piece_len)
                miss_bytes += max(0, hi - lo)
            log.info("缺片 %d 片 / %d 共约 %dMB：%s",
                     len(missing), total, miss_bytes // (1024 * 1024),
                     piece_runs(missing))
        except Exception as e:
            log.info("缺片统计失败：%s", e)

    def read_status(self, key) -> dict:
        """给播放器状态条用的只读快照（不建会话、不阻塞等片）。"""
        out = {"rate": 0, "peers": 0, "seeds": 0, "progress": 0.0,
               "state": "", "p0": -1, "window": 0}
        try:
            k = str(key)
            c = self.cached(k) or {}
            if c:
                out["rate"] = int(c.get("rate") or 0)
                out["peers"] = int(c.get("peers") or 0)
                out["seeds"] = int(c.get("seeds") or 0)
                out["progress"] = float(c.get("progress") or 0)
                out["state"] = str(c.get("state") or "")
            with self._prio_lock:
                st = self._read_win.get(k)
            if st:
                out["p0"] = int(st.get("p0", -1))
                out["window"] = int(st.get("win_last", 0)) - int(st.get("cut", 0)) + 1
        except Exception:
            pass
        return out

    def wait_piece(self, h, ti, piece, idle_timeout=45.0, hard_timeout=600.0,
                   should_stop=None, prio_cb=None):
        piece_len = ti.piece_length()
        t0 = time.time()
        last_done = -1
        last_move = time.time()
        last_gone = 0.0
        while True:
            # 播放器已经断开就别再等这块（否则僵尸连接会一直占着下载窗口）
            if should_stop is not None:
                now = time.time()
                if now - last_gone >= 0.7:
                    last_gone = now
                    try:
                        if should_stop():
                            return False
                    except Exception:
                        pass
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
            # 每轮重新确认读位置（节流在 prioritize_read 内部），窗口不会停在旧位置
            if prio_cb is not None:
                try:
                    prio_cb()
                except Exception:
                    pass
            for k in range(piece, piece + 8):
                try:
                    h.set_piece_deadline(k, 1200 + (k - piece) * 400)
                except Exception:
                    break
            time.sleep(0.12)

    def read_stream(self, key, idx, start, length, should_stop=None):
        """从文件 start 处读 length 字节，未下载的部分阻塞等待 —— 边下边播的关键。

        should_stop：可选回调（HTTP 连接断开检测），返回 True 时立刻停止等片，
        避免僵尸连接把下载窗口固定在旧读位置。每次进入生成器都会按读位置
        prioritize_read，并在每个等待轮次里随读指针移动窗口。
        """
        it, h, ti, fs, path = self.file_abs(key, idx)
        foff = fs.file_offset(idx)
        piece_len = ti.piece_length()

        def gen():
            pos = start
            end = start + length
            self._read_enter(key)
            try:
                # 第一块之前先按起点设好下载窗口，并打一次缺片分布（内部 60s 节流）
                try:
                    self.prioritize_read(key, idx, start)
                except Exception:
                    pass
                try:
                    self.log_holes(key, idx)
                except Exception:
                    pass

                def tick_prio():
                    self.prioritize_read(key, idx, pos)

                def wait_one(p):
                    return self.wait_piece(h, ti, p, should_stop=should_stop,
                                           prio_cb=tick_prio)

                f = None
                if sys.platform == "darwin":
                    # macOS：刚开始播放时文件可能还没被 libtorrent 创建，等一会儿再打开，
                    # 否则 HTTP 会立刻返回空 body，mpv 收到 0 字节就直接放弃。
                    t_open = time.time()
                    while f is None:
                        try:
                            f = open(path, "rb")
                        except OSError:
                            if time.time() - t_open > 60:
                                return
                            if should_stop is not None:
                                try:
                                    if should_stop():
                                        return
                                except Exception:
                                    pass
                            time.sleep(0.15)
                else:
                    try:
                        f = open(path, "rb")
                    except Exception:
                        return
                with f:
                    idle = 0.0
                    while pos < end:
                        if should_stop is not None:
                            try:
                                if should_stop():
                                    return
                            except Exception:
                                pass
                        p = (foff + pos) // piece_len
                        if not wait_one(p):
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
            finally:
                # 连接结束/生成器被 close：恢复分片默认优先级，别让下载一直卡在旧窗口
                self._read_exit(key)

        return gen()

    def shutdown(self):
        self.save_resume_all()
        self.save_tasks()
        try:
            self.ses.pause()
        except Exception:
            pass