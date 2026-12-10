"""站点收藏：影视站 / 字幕站，支持 {q} 关键字搜索模板"""
from __future__ import annotations

import json
from pathlib import Path

DEFAULTS = {
    "movies": [
        {"name": "BTDigg（DHT 磁力索引）", "url": "https://btdig.com",
         "search": "https://btdig.com/search?q={q}"},
        {"name": "磁力搜（示例，可改成你常用的）", "url": "https://cilisousuo.cc",
         "search": "https://cilisousuo.cc/search?word={q}"},
        {"name": "BT4G", "url": "https://bt4gprx.com",
         "search": "https://bt4gprx.com/search?q={q}"},
    ],
    "subs": [
        {"name": "OpenSubtitles", "url": "https://www.opensubtitles.org",
         "search": "https://www.opensubtitles.org/zh/search/sublanguageid-all/moviename-{q}"},
        {"name": "SUBHD", "url": "https://subhd.tv",
         "search": "https://subhd.tv/search/{q}"},
        {"name": "字幕库", "url": "https://www.zimuku.org",
         "search": "https://www.zimuku.org/search?q={q}"},
        {"name": "Assrt 字幕组", "url": "https://assrt.net",
         "search": "https://assrt.net/sub/?searchword={q}"},
    ],
}

KIND_TITLE = {"movies": "影视站点", "subs": "字幕站点"}


class SiteStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = {"movies": [], "subs": []}
        self.load()

    def load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            raw = json.loads(json.dumps(DEFAULTS))
        for k in ("movies", "subs"):
            items = raw.get(k)
            if not isinstance(items, list):
                items = json.loads(json.dumps(DEFAULTS[k]))
            clean = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                url = str(it.get("url") or "").strip()
                if not url:
                    continue
                clean.append({"name": str(it.get("name") or url)[:60],
                              "url": url,
                              "search": str(it.get("search") or "")})
            self.data[k] = clean
        self.save()

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        except Exception:
            pass

    def get(self, kind: str):
        return self.data.setdefault(kind, [])

    def add(self, kind: str, item: dict, pos: int = 0):
        self.get(kind).insert(pos, item)
        self.save()

    def remove(self, kind: str, idx: int):
        try:
            self.get(kind).pop(idx)
            self.save()
        except Exception:
            pass

    def move(self, kind: str, idx: int, delta: int):
        arr = self.get(kind)
        j = idx + delta
        if 0 <= idx < len(arr) and 0 <= j < len(arr):
            arr[idx], arr[j] = arr[j], arr[idx]
            self.save()

    # ---------------- 多设备同步（站点按 url 合并，两边都保留）
    def merge_remote(self, remote: dict) -> int:
        for kind in ("movies", "subs"):
            arr = self.get(kind)
            urls = {str(x.get("url") or "") for x in arr}
            for it in (remote or {}).get(kind) or []:
                if not isinstance(it, dict):
                    continue
                url = str(it.get("url") or "").strip()
                if not url or url in urls:
                    continue
                arr.append({"name": str(it.get("name") or url)[:60], "url": url,
                            "search": str(it.get("search") or "")})
                urls.add(url)
        self.save()
        return sum(len(self.get(k)) for k in ("movies", "subs"))


def search_url(site: dict, keyword: str) -> str:
    """把关键字套进站点模板；模板没有 {q} 就用 url 本身"""
    kw = (keyword or "").strip()
    tpl = (site.get("search") or "").strip()
    base = (site.get("url") or "").strip()
    if kw and tpl:
        from urllib.parse import quote
        return tpl.replace("{q}", quote(kw, safe=""))
    return base


def clean_keyword(name: str) -> str:
    """从文件名/任务名里抠出片名关键字"""
    import re
    s = str(name or "")
    s = re.sub(r"\.(mp4|mkv|avi|rmvb|wmv|flv|ts|mov|m2ts|srt|ass|vtt)$", "", s, flags=re.I)
    s = re.sub(r"[\[\(【（].*?[\]\)】）]", " ", s)
    s = re.sub(r"(?i)\b(1080p|2160p|720p|4k|uhd|bluray|blu-ray|web-?dl|webrip|hdtv|"
               r"x264|x265|h264|h265|hevc|aac|dts|ac3|remux|hdr|10bit|proper|repack|"
               r"chs|cht|eng|中字|国语|粤语|双语)\b", " ", s)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" -")
    return s[:80]