"""播放记录 + WebDAV 多端同步（字段与安卓版、旧网页版完全一致）"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from secrets_store import get_password, set_password
from storage import atomic_write_json, load_json_with_backup

MAX_ITEMS = 800


class History:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.items: list[dict] = []
        self.load()

    def load(self):
        data, recovered = load_json_with_backup(self.path, {})
        items = data.get("items") if isinstance(data, dict) else data
        try:
            self.items = [x for x in (items or []) if isinstance(x, dict) and x.get("id")]
        except Exception:
            self.items = []
        self._recovered = recovered
        self._sort()

    def _sort(self):
        self.items.sort(key=lambda x: -(float(x.get("updated") or 0)))
        if len(self.items) > MAX_ITEMS:
            self.items = self.items[:MAX_ITEMS]

    def save(self):
        try:
            with self.lock:
                atomic_write_json(self.path, {"items": self.items})
        except Exception:
            pass

    def upsert(self, key, idx, name, task, size, pos, dur, sub="", magnet=""):
        if not key or pos < 3:
            return
        rid = f"{key}:{int(idx)}"
        rec = {
            "id": rid, "key": key, "idx": int(idx), "name": (name or "")[:200],
            "task": (task or "")[:200], "size": int(size or 0),
            "pos": round(float(pos), 1), "dur": round(float(dur), 1),
            "sub": (sub or "")[:200], "magnet": (magnet or "")[:2000],
            "updated": time.time(),
        }
        with self.lock:
            self.items = [x for x in self.items if x.get("id") != rid]
            self.items.append(rec)
            self._sort()
            self.save()

    def merge(self, remote: list[dict]) -> int:
        best = {x["id"]: x for x in self.items}
        for it in remote:
            if not isinstance(it, dict) or not it.get("id"):
                continue
            cur = best.get(it["id"])
            if cur is None or float(it.get("updated") or 0) >= float(cur.get("updated") or 0):
                best[it["id"]] = it
        with self.lock:
            self.items = list(best.values())
            self._sort()
            self.save()
        return len(self.items)

    def clear(self):
        with self.lock:
            self.items = []
            self.save()

    def export(self) -> str:
        return json.dumps({"items": self.items}, ensure_ascii=False)


# ---------------- WebDAV
def _dav(url, user, pwd, method="GET", body=None, timeout=25):
    data = body.encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", "MagnetCinema-Desktop/1.8")
    if body is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    if user:
        tok = base64.b64encode(f"{user}:{pwd or ''}".encode()).decode()
        req.add_header("Authorization", "Basic " + tok)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def sync_now(history: History, cfg: dict):
    """拉云端 → 按 updated 新者胜合并 → 回写。返回 (ok, 提示)"""
    url = (cfg.get("url") or "").strip()
    if not url:
        return False, "先在设置里填一个 WebDAV 地址"
    user = cfg.get("user") or ""
    pwd = cfg.get("pass") or get_password(user)
    if cfg.get("pass") and not get_password(user):
        set_password(user, cfg.get("pass") or "")
    remote = []
    try:
        raw = _dav(url, user, pwd, "GET")
        txt = raw.decode("utf-8", "ignore").strip()
        if txt:
            data = json.loads(txt)
            items = data.get("items") if isinstance(data, dict) else data
            remote = [x for x in (items or []) if isinstance(x, dict) and x.get("id")]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return False, f"读取云端失败：HTTP {e.code}"
    except Exception as e:
        return False, f"读取云端失败：{e}"
    total = history.merge(remote)
    try:
        _dav(url, user, pwd, "PUT", history.export())
    except urllib.error.HTTPError as e:
        if e.code in (403, 405, 501):
            try:
                _dav(url, user, pwd, "POST", history.export())
            except Exception as e2:
                return False, f"写入云端失败：{e2}"
        else:
            return False, f"写入云端失败：HTTP {e.code}"
    except Exception as e:
        return False, f"写入云端失败：{e}"
    return True, f"同步完成：云端 {len(remote)} 条，本机合计 {total} 条"