"""媒体类型表：视频 / 字幕 / 光盘镜像的扩展名，以及本地流服务的 MIME。

这里不依赖 Qt 或 libtorrent，桌面端所有模块共用同一份名单，避免
engine.py、library.py、movieui.py 各写一份后慢慢漂移。
"""
from __future__ import annotations

import os

# 能被 mpv 直接播放、并且应该出现在电影库/种子文件列表里的视频扩展名。
# 这里只放“单个文件可直接打开”的类型；.iso 是光盘镜像，需要先挂载，
# 单独放在 DISC_EXT 里，不要混进 VIDEO_EXT。
VIDEO_EXT = {
    ".3gp", ".amv", ".asf", ".avi", ".divx", ".dvr-ms", ".f4v", ".flv",
    ".m2t", ".m2ts", ".m2v", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg",
    ".mpg", ".mts", ".mxf", ".ogv", ".rm", ".rmvb", ".ts", ".vob",
    ".webm", ".wmv", ".wtv",
}

# mpv 能通过 sub-add 加载的字幕。.idx/.sub 是 VobSub 的一对文件；.sup 是
# PGS 位图字幕；文本类字幕可以额外解析出“N 条”提示。
SUB_EXT = {
    ".ass", ".dfxp", ".idx", ".sami", ".sbv", ".smi", ".srt", ".ssa",
    ".sub", ".sup", ".ttml", ".vtt",
}
TEXT_SUB_EXT = {".ass", ".dfxp", ".sami", ".sbv", ".smi", ".srt", ".ssa",
                ".ttml", ".vtt"}

# 光盘镜像：P2 的挂载/标题选择功能使用，不参与 VIDEO_EXT 的库扫描。
DISC_EXT = {".iso", ".img"}

MIME = {
    ".3gp": "video/3gpp",
    ".amv": "video/x-amv",
    ".asf": "video/x-ms-asf",
    ".avi": "video/x-msvideo",
    ".divx": "video/divx",
    ".dvr-ms": "video/x-ms-dvr",
    ".f4v": "video/mp4",
    ".flv": "video/x-flv",
    ".m2t": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".m2v": "video/mpeg",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".mov": "video/quicktime",
    ".mp4": "video/mp4",
    ".mpeg": "video/mpeg",
    ".mpg": "video/mpeg",
    ".mts": "video/mp2t",
    ".mxf": "application/mxf",
    ".ogv": "video/ogg",
    ".rm": "application/vnd.rn-realmedia",
    ".rmvb": "application/vnd.rn-realmedia-vbr",
    ".ts": "video/mp2t",
    ".vob": "video/mpeg",
    ".webm": "video/webm",
    ".wmv": "video/x-ms-wmv",
    ".wtv": "video/x-ms-wtv",
}

DEFAULT_MIME = "application/octet-stream"


def is_video(path: str) -> bool:
    return os.path.splitext(str(path))[1].lower() in VIDEO_EXT


def is_subtitle(path: str) -> bool:
    return os.path.splitext(str(path))[1].lower() in SUB_EXT


def is_disc_image(path: str) -> bool:
    return os.path.splitext(str(path))[1].lower() in DISC_EXT


def mime_for(path: str) -> str:
    return MIME.get(os.path.splitext(str(path))[1].lower(), DEFAULT_MIME)


def _qt_filter(label: str, exts) -> str:
    # Qt 的过滤器格式："视频 (*.mp4 *.mkv);;所有文件 (*.*)"
    pattern = " ".join("*" + e for e in sorted(exts))
    return f"{label} ({pattern});;所有文件 (*.*)"


def video_filter() -> str:
    return _qt_filter("视频", VIDEO_EXT)


def subtitle_filter() -> str:
    return _qt_filter("字幕", SUB_EXT)


def disc_filter() -> str:
    return _qt_filter("光盘镜像", DISC_EXT)
