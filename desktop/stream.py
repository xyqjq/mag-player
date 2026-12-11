"""本地流媒体服务：给内嵌播放器一个 http 地址，支持 Range 拖动，未下载的数据会等待补齐。"""
from __future__ import annotations

import inspect
import re
import select
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from media_formats import mime_for

RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


class StreamServer:
    def __init__(self, engine, host="127.0.0.1", port=0):
        self.engine = engine
        # 新版引擎的 read_stream 支持 should_stop（HTTP 断开检测）；老引擎/FakeEngine 不传
        try:
            self._rs_has_stop = "should_stop" in inspect.signature(engine.read_stream).parameters
        except Exception:
            self._rs_has_stop = False
        self.server = ThreadingHTTPServer((host, port), self._handler())
        self.server.daemon_threads = True
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.server._slots = threading.BoundedSemaphore(8)
        self.t = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.t.start()

    def url(self, key: str, idx: int) -> str:
        return f"http://{self.host}:{self.port}/s/{key}/{idx}"

    def _handler(self):
        engine = self.engine
        has_stop = self._rs_has_stop

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _client_gone(self) -> bool:
                """不动缓冲区探一下客户端是否已断开：断开就停止等片，别占着下载窗口。"""
                sock = getattr(self, "connection", None)
                if sock is None:
                    return True
                try:
                    r, _, _ = select.select([sock], [], [], 0)
                    if not r:
                        return False
                    return sock.recv(1, socket.MSG_PEEK) == b""
                except (BlockingIOError, InterruptedError, socket.timeout):
                    return False
                except OSError:
                    return True

            def _resolve(self):
                path = unquote(urlparse(self.path).path)
                m = re.match(r"^/s/([0-9a-zA-Z]+)/(\d+)$", path)
                if not m:
                    return None
                key, idx = m.group(1), int(m.group(2))
                try:
                    _, h, ti, fs, p = engine.file_abs(key, idx)
                    return key, idx, ti, fs, p
                except Exception:
                    return None

            def do_HEAD(self):
                r = self._resolve()
                if not r:
                    self.send_error(404)
                    return
                key, idx, ti, fs, p = r
                size = fs.file_size(idx)
                self.send_response(200)
                self.send_header("Content-Type", mime_for(p))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(size))
                self.end_headers()

            def do_GET(self):
                r = self._resolve()
                if not r:
                    self.send_error(404)
                    return
                key, idx, ti, fs, p = r
                size = fs.file_size(idx)
                start, end = 0, size - 1
                rng = self.headers.get("Range")
                partial = False
                if rng:
                    m = RANGE_RE.fullmatch(rng.strip())
                    if m and (m.group(1) or m.group(2)):
                        partial = True
                        if m.group(1):
                            start = int(m.group(1))
                            if m.group(2):
                                end = min(int(m.group(2)), size - 1)
                        else:
                            start = max(0, size - int(m.group(2)))
                            end = size - 1
                    elif m:
                        partial = True  # bytes=- 没有区间，按非法处理
                if size <= 0 or start >= size or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{max(size, 0)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not self.server._slots.acquire(blocking=False):
                    self.send_response(503)
                    self.send_header("Retry-After", "2")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                length = end - start + 1
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", mime_for(p))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                gen = None
                try:
                    if has_stop:
                        gen = engine.read_stream(key, idx, start, length,
                                                 should_stop=self._client_gone)
                    else:
                        gen = engine.read_stream(key, idx, start, length)
                    for chunk in gen:
                        self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, socket.error):
                    pass
                except Exception:
                    pass
                finally:
                    if gen is not None:
                        try:
                            gen.close()
                        except Exception:
                            pass
                    self.server._slots.release()

        return H

    def stop(self):
        try:
            self.server.shutdown()
        except Exception:
            pass