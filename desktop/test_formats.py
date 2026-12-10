"""P0/P1 跨平台自检：扩展名、MIME、HTTP Range、mpv 解码器。

不依赖 Qt/libtorrent，可在 Windows/macOS/Linux 的 CI 或命令行直接跑：
    python desktop/test_formats.py
"""
from __future__ import annotations

import http.client
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import media_formats as mf  # noqa: E402
from stream import StreamServer  # noqa: E402


class FakeFS:
    def file_size(self, idx):
        return 100


class FakeEngine:
    def file_abs(self, key, idx):
        return None, None, 0, FakeFS(), os.path.join(tempfile.gettempdir(), "x" + ("." + key if key else ".mkv"))

    def read_stream(self, key, idx, start, length):
        return [b"x" * length]


def main() -> int:
    errs = []

    def check(cond, msg):
        print(("PASS " if cond else "FAIL ") + msg)
        if not cond:
            errs.append(msg)

    for ext in (".mkv", ".mp4", ".vob", ".m2ts", ".ogv", ".wtv", ".mxf"):
        check(ext in mf.VIDEO_EXT, f"VIDEO_EXT 包含 {ext}")
    for ext in (".iso", ".img"):
        check(ext in mf.DISC_EXT, f"DISC_EXT 包含 {ext}")
    for ext in (".ass", ".sup", ".idx", ".sub", ".vtt"):
        check(ext in mf.SUB_EXT, f"SUB_EXT 包含 {ext}")
    check(mf.is_video("A.VOB"), "is_video 大小写不敏感")
    check(not mf.is_video("a.iso"), "ISO 不直接当视频")
    check(mf.is_subtitle("a.SUP"), "is_subtitle 大小写不敏感")
    check(mf.mime_for("a.mkv") == "video/x-matroska", "mkv MIME")
    check(mf.mime_for("a.vob") == "video/mpeg", "vob MIME")
    check(mf.mime_for("a.bin") == "application/octet-stream", "未知 MIME 回退")
    check("*.m2ts" in mf.video_filter() and "*.sup" in mf.subtitle_filter(), "文件过滤器包含新格式")
    check("*.iso" in mf.disc_filter(), "光盘镜像过滤器")

    eng = FakeEngine()
    srv = StreamServer(eng)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("HEAD", "/s/mkv/0")
        r = conn.getresponse()
        check(r.status == 200 and r.getheader("Content-Type") == "video/x-matroska",
              "HTTP HEAD MIME")
        r.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/s/mkv/0", headers={"Range": "bytes=0-9"})
        r = conn.getresponse()
        body = r.read()
        check(r.status == 206 and r.getheader("Content-Range") == "bytes 0-9/100" and body == b"x" * 10,
              "HTTP 206 Range")
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/s/mkv/0", headers={"Range": "bytes=1000-"})
        r = conn.getresponse()
        r.read()
        check(r.status == 416 and r.getheader("Content-Range") == "bytes */100",
              "HTTP 416 越界带 Content-Range")
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/s/mkv/0", headers={"Range": "bytes=50-10"})
        r = conn.getresponse()
        r.read()
        check(r.status == 416, "HTTP 416 反向区间")
        conn.close()
    finally:
        srv.stop()

    mpv = shutil.which("mpv")
    if mpv:
        from main import mpv_codec_report
        ok, miss_v, miss_a = mpv_codec_report(mpv)
        check(ok and not miss_v and not miss_a,
              "mpv 解码器完整" + (f"（缺 {miss_v + miss_a}）" if (miss_v or miss_a) else ""))
    else:
        print("SKIP 未找到 mpv，跳过解码器检查")

    print("测试结果：" + ("全部通过" if not errs else f"{len(errs)} 项失败"))
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main())
