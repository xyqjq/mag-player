"""电影库：把任务里的视频、下载目录里的本地视频、手动收藏的片子统一成"海报墙"数据。

封面策略：
1) 用户自己指定过海报 → 用用户的
2) 已有抽帧封面 → 用抽帧封面
3) 都没有 → 后台用 mpv 从视频里抽一帧存成 jpg（data/covers/<id>.jpg），界面先显示占位卡
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from media_formats import VIDEO_EXT
from storage import atomic_write_json, load_json_with_backup

_JUNK = re.compile(
    r"\b(2160p|1080p|1080i|720p|576p|480p|4k|8k|uhd|bluray|blu-ray|bdrip|brrip|webrip|web-dl|webdl|"
    r"hdrip|dvdrip|hdtv|remux|proper|repack|extended|uncut|imax|x264|x265|h264|h265|hevc|avc|"
    r"aac|ac3|dts|ddp?5[\.\s]?1|truehd|atmos|10bit|8bit|hdr10?|dv|hq|hd|fhd|"
    r"ch[s]?|eng|chi|chs|cht|gb|big5|中字|国语|粤语|双语|字幕|高清|超清|蓝光|完整版)\b",
    re.I,
)


def clean_title(name: str) -> str:
    """把 4K.HDR.2160p.WEB-DL.x265-XXX.mkv 这种名字收拾成人看的片名"""
    s = os.path.basename(str(name or ""))
    s = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", s)
    s = re.sub(r"[\[\{][^\]\}]*[\]\}]", " ", s)
    s = re.sub(r"[\._]+", " ", s)
    s = re.sub(r"\s*-\s*[A-Za-z0-9]{2,12}$", "", s)
    s = _JUNK.sub(" ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" -_.·")
    s = re.sub(r"\(\s*\)", "", s).strip()
    return s or os.path.basename(str(name or "未知影片"))


def _hid(x: str) -> str:
    return hashlib.sha1(x.encode("utf-8", "ignore")).hexdigest()[:16]


class Library:
    def __init__(self, data_dir: Path, engine=None, mpv_exe: str = ""):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cover_dir = self.dir / "covers"
        self.cover_dir.mkdir(exist_ok=True)
        self.file = self.dir / "library.json"
        self.engine = engine
        self.mpv_exe = mpv_exe
        self.data = {"favorites": {}, "posters": {}, "titles": {}, "hidden": [], "locals": [],
                     "fav_removed": {}}
        self._busy: set[str] = set()
        self._lock = threading.RLock()
        self._scan_cache: list[Path] = []
        self._scan_ts = 0.0
        self._scan_dir = ""
        self._cover_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cover")
        self.load()

    # ---------------- 存取
    def load(self):
        raw, recovered = load_json_with_backup(self.file, {})
        if isinstance(raw, dict):
            for k in ("favorites", "posters", "titles"):
                if isinstance(raw.get(k), dict):
                    self.data[k] = raw[k]
            if isinstance(raw.get("hidden"), list):
                self.data["hidden"] = raw["hidden"]
            if isinstance(raw.get("locals"), list):
                self.data["locals"] = raw["locals"]
            if isinstance(raw.get("fav_removed"), dict):
                self.data["fav_removed"] = raw["fav_removed"]
        if recovered:
            self._recovered = True

    def save(self):
        try:
            with self._lock:
                atomic_write_json(self.file, self.data)
        except Exception:
            pass

    # ---------------- 收藏
    def is_fav(self, magnet: str) -> bool:
        return bool(magnet) and magnet in self.data["favorites"]

    def add_fav(self, title: str, magnet: str = "", poster: str = "") -> str:
        fid = _hid(magnet or (title + str(time.time())))
        now = time.time()
        self.data["favorites"][magnet or fid] = {
            "title": title, "magnet": magnet, "poster": poster,
            "added": now, "updated": now,
        }
        self.data.get("fav_removed", {}).pop(magnet or fid, None)
        self.save()
        return fid

    def del_fav(self, magnet: str):
        self.data["favorites"].pop(magnet, None)
        # 墓碑：告诉其它设备「这部是主动删的」，合并时不要从云端捡回来
        if magnet:
            self.data.setdefault("fav_removed", {})[magnet] = time.time()
        self.save()

    def fav_list(self) -> list[dict]:
        out = list(self.data["favorites"].values())
        out.sort(key=lambda x: -(x.get("added") or 0))
        return out

    # ---------------- 多设备同步（收藏）
    def export_favorites(self) -> dict:
        return dict(self.data.get("favorites") or {})

    def merge_favorites(self, remote: dict) -> int:
        """按 key 合并：本地更新的覆盖云端；本地删除的（墓碑）不复活。
        注意安卓端时间戳是毫秒、PC 端是秒，这里统一换算成秒再比较。"""
        favs = self.data.setdefault("favorites", {})
        removed = self.data.setdefault("fav_removed", {})
        changed = False

        def ts(v) -> float:
            try:
                x = float(v or 0)
            except Exception:
                return 0.0
            return x / 1000.0 if x > 1e11 else x

        for key, rv in (remote or {}).items():
            if not isinstance(rv, dict):
                continue
            rts = ts(rv.get("updated") or rv.get("added"))
            tomb = ts(removed.get(key))
            if tomb and tomb >= rts:
                continue
            cur = favs.get(key)
            if cur is None or rts >= ts(cur.get("updated") or cur.get("added")):
                item = dict(rv)
                item["updated"] = rts
                item["added"] = ts(item.get("added"))
                favs[key] = item
                removed.pop(key, None)
                changed = True
        if changed:
            self.save()
        return len(favs)

# ---------------- 手动添加的本地影片
    def add_local(self, path: str) -> bool:
        p = str(Path(path).resolve())
        if not Path(p).exists():
            return False
        if p not in self.data["locals"]:
            self.data["locals"].append(p)
            self.save()
        return True

    def del_local(self, path: str):
        try:
            self.data["locals"].remove(str(Path(path).resolve()))
        except Exception:
            pass
        self.save()

    @staticmethod
    def clean_name(magnet: str) -> str:
        import urllib.parse
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(magnet).query)
            dn = (q.get("dn") or [""])[0]
            return clean_title(dn) if dn else ""
        except Exception:
            return ""

    # ---------------- 海报
    def set_poster(self, item_id: str, image_path: str):
        self.data["posters"][item_id] = str(image_path)
        self.save()

    def set_title(self, item_id: str, title: str):
        t = (title or "").strip()
        if t:
            self.data["titles"][item_id] = t
        else:
            self.data["titles"].pop(item_id, None)
        self.save()

    def poster_of(self, item_id: str) -> str:
        p = self.data["posters"].get(item_id)
        if p and Path(p).exists():
            return p
        c = self.cover_dir / f"{_hid(item_id)}.jpg"
        return str(c) if c.exists() else ""

    def title_of(self, item_id: str, fallback: str) -> str:
        return self.data["titles"].get(item_id) or fallback

    def hide(self, item_id: str):
        if item_id not in self.data["hidden"]:
            self.data["hidden"].append(item_id)
            self.save()

    # ---------------- 抽帧做封面
    def make_cover(self, video: str, item_id: str) -> str:
        if not self.mpv_exe or not Path(self.mpv_exe).exists():
            return ""
        out = self.cover_dir / f"{_hid(item_id)}.jpg"
        if out.exists():
            return str(out)
        for start in (45, 12, 2):
            tmpdir = self.cover_dir / f"_tmp_{_hid(item_id)}"
            tmpdir.mkdir(exist_ok=True)
            for f in tmpdir.glob("*"):
                try:
                    f.unlink()
                except Exception:
                    pass
            args = [self.mpv_exe, str(video), "--no-config", "--no-audio", "--no-osc",
                    "--really-quiet", f"--vo=image", f"--vo-image-outdir={tmpdir}",
                    "--vo-image-format=jpg", "--vo-image-jpeg-quality=88",
                    "--frames=1", f"--start={start}", "--length=1"]
            try:
                subprocess.run(args, timeout=25, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
            got = sorted(tmpdir.glob("*.jpg"))
            if got:
                try:
                    os.replace(str(got[0]), str(out))
                    return str(out)
                except Exception:
                    return ""
            try:
                for f in got:
                    f.unlink()
                tmpdir.rmdir()
            except Exception:
                pass
        return ""

    def request_cover(self, item_id: str, video: str) -> bool:
        """后台抽帧，返回是否已经派出去（同一张只派一次）"""
        if not video or self.poster_of(item_id):
            return False
        with self._lock:
            if item_id in self._busy:
                return False
            self._busy.add(item_id)

        def run():
            try:
                self.make_cover(video, item_id)
            finally:
                with self._lock:
                    self._busy.discard(item_id)

        try:
            self._cover_pool.submit(run)
        except RuntimeError:
            with self._lock:
                self._busy.discard(item_id)
            return False
        return True

    def shutdown(self):
        try:
            self._cover_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    # ---------------- 汇总
    def items(self, snapshot: list[dict] | None = None) -> list[dict]:
        """所有能进电影库的条目：任务里的视频 + 下载目录里的本地视频 + 手动收藏"""
        out: list[dict] = []
        seen_paths: set[str] = set()
        dl_dir = None
        if self.engine is not None:
            try:
                dl_dir = Path(self.engine.dl_dir)
            except Exception:
                dl_dir = None

        for t in snapshot or []:
            for f in t.get("files") or []:
                if not f.get("video"):
                    continue
                iid = f"t:{t['key']}:{f['index']}"
                if iid in self.data["hidden"]:
                    continue
                title = self.title_of(iid, clean_title(f["name"]))
                size = int(f.get("size") or 0)
                done = int(f.get("done") or 0)
                out.append({
                    "id": iid, "kind": "task", "title": title,
                    "key": t["key"], "index": f["index"], "path": "",
                    "size": size, "done": done,
                    "progress": (done / size * 100.0) if size else 0.0,
                    "complete": bool(f.get("complete")),
                    "task_name": t.get("name") or "",
                    "magnet": t.get("uri") or "",
                    "state": t.get("state") or "",
                    "added": t.get("added") or 0,
                    "fav": self.is_fav(t.get("uri") or ""),
                })
                try:
                    if self.engine is not None:
                        _, _h, _ti, _fs, p = self.engine.file_abs(t["key"], f["index"])
                        seen_paths.add(str(Path(p)).lower())
                        out[-1]["path"] = str(p)
                except Exception:
                    pass

        # 本地视频（下载目录里，且不属于某个任务文件的）
        if dl_dir and dl_dir.exists():
            now = time.time()
            scan: list[Path]
            with self._lock:
                if self._scan_dir == str(dl_dir) and now - self._scan_ts < 4.0:
                    scan = list(self._scan_cache)
                else:
                    scan = []
                    try:
                        for p in dl_dir.rglob("*"):
                            try:
                                if p.is_file() and p.suffix.lower() in VIDEO_EXT:
                                    scan.append(p)
                            except OSError:
                                continue
                    except OSError:
                        scan = []
                    self._scan_cache = list(scan)
                    self._scan_ts = now
                    self._scan_dir = str(dl_dir)
            for p in sorted(scan):
                try:
                    if str(p).lower() in seen_paths:
                        continue
                    iid = f"f:{p.as_posix()}"
                    if iid in self.data["hidden"]:
                        continue
                    st = p.stat()
                    out.append({
                        "id": iid, "kind": "local", "title": self.title_of(iid, clean_title(p.name)),
                        "key": "", "index": -1, "path": str(p),
                        "size": st.st_size, "done": st.st_size, "progress": 100.0,
                        "complete": True, "task_name": "", "magnet": "",
                        "state": "本地文件", "added": st.st_mtime, "fav": False,
                    })
                except Exception:
                    continue

        # 手动添加的本地影片（在下载目录之外的）
        for raw in list(self.data["locals"]):
            try:
                p = Path(raw)
                if not p.is_file() or str(p).lower() in seen_paths:
                    continue
                iid = f"f:{p.as_posix()}"
                if iid in self.data["hidden"]:
                    continue
                st = p.stat()
                out.append({
                    "id": iid, "kind": "local", "title": self.title_of(iid, clean_title(p.name)),
                    "key": "", "index": -1, "path": str(p),
                    "size": st.st_size, "done": st.st_size, "progress": 100.0,
                    "complete": True, "task_name": "", "magnet": "",
                    "state": "本地文件", "added": st.st_mtime, "fav": False,
                })
            except Exception:
                continue

        # 收藏但没在任务里 / 没有本地文件的（纯收藏）
        task_magnets = {t.get("uri") for t in (snapshot or []) if t.get("uri")}
        for mag, fav in self.data["favorites"].items():
            if mag in task_magnets:
                continue
            iid = f"v:{_hid(mag)}"
            if iid in self.data["hidden"]:
                continue
            out.append({
                "id": iid, "kind": "fav", "title": fav.get("title") or "未命名",
                "key": "", "index": -1, "path": fav.get("poster") or "",
                "size": 0, "done": 0, "progress": 0.0, "complete": False,
                "task_name": "", "magnet": mag, "state": "收藏", "added": fav.get("added") or 0,
                "fav": True,
            })

        out.sort(key=lambda x: (-(1 if x["complete"] else 0), -(x.get("added") or 0)))
        return out