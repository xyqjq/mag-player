import sys, time, tempfile, urllib.request
from pathlib import Path
sys.path.insert(0, r"C:\Users\Admin\Doubao\chats\2026-12-10\new-chat-1\magnet-player\desktop")
from engine import Engine, human_size
from stream import StreamServer

TOR = Path(tempfile.mkdtemp()) / "u.torrent"
urllib.request.urlretrieve(
    "https://releases.ubuntu.com/24.04/ubuntu-24.04.4-desktop-amd64.iso.torrent", TOR)
print("种子大小", TOR.stat().st_size, "字节", flush=True)

tmp = Path(tempfile.mkdtemp())
eng = Engine(tmp)
srv = StreamServer(eng)
key = eng.add_torrent_file(str(TOR))
print("key:", key, flush=True)

t0 = time.time()
rec = None
while time.time() - t0 < 150:
    snap = eng.snapshot()
    rec = next((x for x in snap if x["key"] == key), None)
    if rec:
        print("  %.0fs 状态=%s 进度=%.2f%% 速度=%s 连接=%d 已完成=%s"
              % (time.time() - t0, rec["state"], rec["progress"],
                 human_size(rec["rate"]) + "/s", rec["peers"], human_size(rec["done"])),
              flush=True)
    if rec and rec["has_meta"] and rec["done"] > 3_000_000:
        print("已下到", human_size(rec["done"]), "文件数", len(rec["files"]), flush=True)
        break
    time.sleep(5)

if not rec or not rec["has_meta"]:
    print("没拿到元数据", flush=True)
    sys.exit(0)

vid = rec["files"][0]
url = srv.url(key, vid["index"])
print("流地址", url, "目标文件", vid["name"], human_size(vid["size"]), flush=True)

t1 = time.time()
try:
    req = urllib.request.Request(url, headers={"Range": "bytes=0-1048575"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    print("HTTP", r.status, "读到", human_size(len(data)), "用时 %.1fs" % (time.time() - t1), flush=True)
    print("头字节:", data[:8].hex(), "(iso9660 魔数 33 43 44 30 30 31 01 00 即 CD001)", flush=True)
except Exception as e:
    print("流式读取失败:", type(e).__name__, e, flush=True)

# 再测一次任意偏移 seek（模拟拖动）
try:
    req = urllib.request.Request(url, headers={"Range": "bytes=200000000-200065535"})
    with urllib.request.urlopen(req, timeout=60) as r:
        d2 = r.read()
    print("拖动到 200MB 处读到", len(d2), "字节", flush=True)
except Exception as e:
    print("拖动读取失败:", type(e).__name__, str(e)[:80], flush=True)

srv.stop()
eng.shutdown()
print("DONE", flush=True)