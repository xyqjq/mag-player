"""字幕翻译：把 srt 逐条丢给 MyMemory 免费接口，生成 <名字>.zh.srt"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")
CJK = re.compile(r"[\u4e00-\u9fff]")
API = "https://api.mymemory.translated.net/get"


def _read(path: str) -> str:
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gbk", "big5"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "ignore")


def _segments(txt: str):
    """返回 [(head, time_line, [text lines])] 便于原样重组"""
    lines = txt.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    i = 0
    while i < len(lines):
        m = TIME_RE.search(lines[i])
        if not m:
            i += 1
            continue
        time_line = lines[i]
        # 回溯找序号行
        head = ""
        if out is not None and i > 0 and lines[i - 1].strip().isdigit():
            head = lines[i - 1].strip()
        i += 1
        body = []
        while i < len(lines) and lines[i].strip():
            body.append(lines[i])
            i += 1
        out.append((head, time_line, body))
    return out


def _translate_one(text: str, cache: dict) -> str:
    text = text.strip()
    if not text:
        return ""
    if text in cache:
        return cache[text]
    if CJK.search(text):
        cache[text] = text
        return text
    q = urllib.parse.urlencode({"q": text, "langpair": "en|zh-CN"})
    try:
        req = urllib.request.Request(API + "?" + q, headers={"User-Agent": "MagnetCinema/1.8"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        out = (data.get("responseData") or {}).get("translatedText") or text
        out = out.replace("&#39;", "'").replace("&quot;", '"').replace("&amp;", "&")
        cache[text] = out
        return out
    except Exception:
        return text


def translate_srt(src: str, dst: str, progress=None):
    txt = _read(src)
    segs = _segments(txt)
    if not segs:
        return False, "这个字幕没能解析出时间轴（.ass 特效字幕建议先转成 srt）"
    if len(segs) > 1200:
        return False, f"字幕有 {len(segs)} 条，太多了，免费翻译接口扛不住"
    cache = {}
    out = []
    for n, (head, tline, body) in enumerate(segs, 1):
        zh = _translate_one(" ".join(body), cache)
        out.append(str(head or n))
        out.append(tline)
        out.append(zh)
        out.append("")
        if progress and n % 10 == 0:
            progress(n, len(segs))
        time.sleep(0.12)
    Path(dst).write_text("\n".join(out), "utf-8")
    return True, f"已翻译 {len(segs)} 条 → {Path(dst).name}"