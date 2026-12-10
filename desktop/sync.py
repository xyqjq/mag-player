"""多设备同步：坚果云 / Nextcloud / 自建 WebDAV。

云端布局（目录默认 https://dav.jianguoyun.com/dav/MagPlayer/；
沿用旧目录名是为了不打断已有多端同步）：
    history.json    播放记录 {"items":[...]}
    favorites.json  收藏     {"updated": ts, "items": {key: {...}}}
    sites.json      站点收藏 {"movies":[...], "subs":[...]}

合并规则：
    - 播放记录：同 id 取 updated 更新的那条（与旧版单文件同步完全兼容）
    - 收藏：按 key 合并，本机删除的条目用 fav_removed 里的时间戳做墓碑
    - 站点：按 url 合并，云端和本机都保留
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import secrets_store

DEFAULT_URL = "https://dav.jianguoyun.com/dav/"
DEFAULT_FOLDER = "MagPlayer"  # 兼容旧目录，不要改
UA = "MagnetCinema-Desktop/2.4"

PRESETS = [
    ("坚果云（https://dav.jianguoyun.com/dav/）", "https://dav.jianguoyun.com/dav/", "jianguoyun"),
    ("Nextcloud / 自建（自定义）", "", "custom"),
]


def default_cfg() -> dict:
    """新配置的默认值"""
    return {"server": "jianguoyun", "enabled": False, "url": DEFAULT_URL,
            "folder": DEFAULT_FOLDER, "user": "", "pass": "",
            "items": {"history": True, "favorites": True, "sites": True},
            "last_sync": 0}


def password_for(cfg: dict) -> str:
    """取 WebDAV 密码：优先系统钥匙串；旧版明文 pass 自动迁移并清掉。"""
    user = (cfg or {}).get("user") or ""
    if not user:
        return ""
    pwd = secrets_store.get_password(user)
    if pwd:
        return pwd
    legacy = (cfg or {}).get("pass") or ""
    if legacy:
        secrets_store.set_password(user, legacy)
        return legacy
    return ""


def normalize(cfg: dict) -> dict:
    """把配置补全成新格式；返回新 dict"""
    out = default_cfg()
    out.update({k: v for k, v in (cfg or {}).items() if v is not None})
    items = out.get("items")
    if not isinstance(items, dict):
        items = default_cfg()["items"]
    out["items"] = {"history": bool(items.get("history", True)),
                    "favorites": bool(items.get("favorites", True)),
                    "sites": bool(items.get("sites", True))}
    out["url"] = (out.get("url") or DEFAULT_URL).strip()
    out["folder"] = (out.get("folder") or DEFAULT_FOLDER).strip() or DEFAULT_FOLDER
    return out


def is_new_style(cfg: dict) -> bool:
    """url 以 / 结尾或带 server 字段 = 多设备同步；以 .json 结尾 = 旧版单文件"""
    url = ((cfg or {}).get("url") or "").strip()
    return url.endswith("/") or "server" in (cfg or {})


def _enc_seg(s: str) -> str:
    return urllib.parse.quote(s, safe="")


def file_url(cfg: dict, name: str) -> str:
    base = (cfg.get("url") or DEFAULT_URL).rstrip("/")
    return base + "/" + _enc_seg(cfg.get("folder") or DEFAULT_FOLDER) + "/" + _enc_seg(name)


def _auth_header(user: str, pwd: str) -> dict:
    if not user:
        return {}
    tok = base64.b64encode(f"{user}:{pwd or ''}".encode("utf-8")).decode("ascii")
    return {"Authorization": "Basic " + tok}


def dav(url: str, user: str, pwd: str, method: str = "GET", body=None, timeout: int = 25):
    """发一个 WebDAV 请求。返回 (status, bytes)；404 不抛异常。"""
    data = None
    if body is not None:
        data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", UA)
    for k, v in _auth_header(user, pwd).items():
        req.add_header(k, v)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 404, b""
        raise


def ensure_folder(cfg: dict) -> None:
    """确保云端目录存在（坚果云不会自动建目录，PUT 到不存在的目录会 409）"""
    base = (cfg.get("url") or DEFAULT_URL).rstrip("/")
    folder = cfg.get("folder") or DEFAULT_FOLDER
    target = base + "/" + _enc_seg(folder)
    user, pwd = cfg.get("user") or "", cfg.get("pass") or ""
    for url in (base, target):
        try:
            dav(url, user, pwd, "MKCOL", timeout=20)
        except urllib.error.HTTPError as e:
            # 405 = 已经存在；409 = 父目录还没有（坚果云根目录一定存在，出现就说明地址不对）
            if e.code not in (405, 409):
                raise
        except Exception:
            # 有些服务器不支持 MKCOL，直接让后面的 PUT 去报错
            pass


def _put(cfg: dict, name: str, text: str) -> None:
    user, pwd = cfg.get("user") or "", cfg.get("pass") or ""
    url = file_url(cfg, name)
    try:
        dav(url, user, pwd, "PUT", text)
    except urllib.error.HTTPError as e:
        if e.code in (403, 405, 501):
            dav(url, user, pwd, "POST", text)
        else:
            raise


def _get_json(cfg: dict, name: str):
    user, pwd = cfg.get("user") or "", cfg.get("pass") or ""
    status, raw = dav(file_url(cfg, name), user, pwd, "GET")
    if status == 404 or not raw:
        return None
    txt = raw.decode("utf-8", "ignore").strip()
    if not txt:
        return None
    try:
        return json.loads(txt)
    except Exception:
        return None


# ---------------- 各内容的抓取/合并/回写
def sync_history(history, cfg: dict) -> tuple[bool, str]:
    data = _get_json(cfg, "history.json")
    remote = []
    if isinstance(data, dict):
        remote = [x for x in (data.get("items") or []) if isinstance(x, dict) and x.get("id")]
    elif isinstance(data, list):
        remote = [x for x in data if isinstance(x, dict) and x.get("id")]
    total = history.merge(remote)
    _put(cfg, "history.json", history.export())
    return True, f"观看记录 {total} 条"


def sync_favorites(library, cfg: dict) -> tuple[bool, str]:
    data = _get_json(cfg, "favorites.json")
    remote = data.get("items") if isinstance(data, dict) else None
    if not isinstance(remote, dict):
        remote = {}
    total = library.merge_favorites(remote)
    _put(cfg, "favorites.json",
         json.dumps({"updated": time.time(), "items": library.export_favorites()},
                    ensure_ascii=False))
    return True, f"收藏 {total} 部"


def sync_sites(sites, cfg: dict) -> tuple[bool, str]:
    data = _get_json(cfg, "sites.json")
    total = sites.merge_remote(data if isinstance(data, dict) else {})
    _put(cfg, "sites.json", json.dumps(sites.data, ensure_ascii=False))
    return True, f"站点 {total} 个"


def sync_all(engine, history, library, sites, only: str | None = None) -> tuple[bool, str]:
    """同步所有勾选内容。only 可传 "history"/"favorites"/"sites" 只同步一项。"""
    raw = (engine.cfg.get("sync") or {})
    cfg = normalize(raw)
    cfg["pass"] = password_for(cfg)
    if not cfg.get("url"):
        return False, "先在「多设备同步」里填服务器地址"
    if not cfg.get("user"):
        return False, "先填坚果云账号和应用密码"
    if not cfg.get("pass"):
        return False, "没有取到应用密码：请重新填写（会保存到系统钥匙串）"
    try:
        ensure_folder(cfg)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "认证失败（HTTP 401）：坚果云要用「应用密码」，不是登录密码"
        return False, f"连接云端失败：HTTP {e.code}"
    except Exception as e:
        return False, f"连接云端失败：{e}"

    parts: list[str] = []
    items = cfg.get("items") or {}
    plan = [(k, fn, obj) for k, fn, obj in (
        ("history", sync_history, history),
        ("favorites", sync_favorites, library),
        ("sites", sync_sites, sites),
    )]
    try:
        for key, fn, obj in plan:
            if only and key != only:
                continue
            if not items.get(key, True):
                continue
            ok, msg = fn(obj, cfg)
            if not ok:
                return False, msg
            parts.append(msg)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return False, "认证失败（HTTP 401）：坚果云要用「应用密码」，不是登录密码"
        if e.code == 409:
            return False, "云端目录不存在且自动创建失败（HTTP 409），检查服务器地址是否以 /dav/ 结尾"
        return False, f"同步失败：HTTP {e.code}"
    except Exception as e:
        return False, f"同步失败：{e}"

    raw["last_sync"] = time.time()
    # 明文密码不落盘：迁移到钥匙串后从 config 删除
    if isinstance(raw, dict):
        raw.pop("pass", None)
        engine.cfg["sync"] = raw
    else:
        engine.cfg["sync"] = cfg
        engine.cfg["sync"].pop("pass", None)
    try:
        engine.save_cfg()
    except Exception:
        pass
    return True, "同步完成：" + " · ".join(parts)


def auto_sync(engine, history, library, sites) -> None:
    """启动时后台自动同步（未启用或没配置就直接返回）"""
    cfg = normalize(engine.cfg.get("sync") or {})
    if not cfg.get("enabled") or not cfg.get("user"):
        return
    try:
        sync_all(engine, history, library, sites)
    except Exception:
        pass
