package com.magnet.cinema.standalone;

import android.content.Context;
import android.util.Log;

import java.io.File;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.Locale;

/**
 * 本机流媒体服务：给安卓播放器一个 http://127.0.0.1:port 地址，
 * 支持 Range 拖动；还没下载到的位置会边等边读，实现真正的"边下边播"。
 */
public final class StreamServer {

    private static final String TAG = "StreamServer";
    /** 读指针往后多少字节算「最急」：约 16MB，够 ExoPlayer 缓冲 60 秒以上 */
    private static final long PRIORITY_AHEAD = 16L << 20;
    /** 等一个缺失分片的最长时间：超时就断开/返回 503，让播放器带着位置重新请求，而不是无限挂着 */
    private static final long HOLE_WAIT_MS = 8000;
    private static StreamServer inst;

    private final Engine engine;
    private static volatile long lastWaitLog;
    private ServerSocket server;
    private int port;

    public static synchronized StreamServer get(Context c) {
        if (inst == null) inst = new StreamServer(c.getApplicationContext());
        return inst;
    }

    private StreamServer(Context c) {
        engine = Engine.get(c);
        try {
            server = new ServerSocket(0, 20, InetAddress.getByName("127.0.0.1"));
            port = server.getLocalPort();
            Thread t = new Thread(this::loop, "stream-accept");
            t.setDaemon(true);
            t.start();
        } catch (Throwable e) {
            Log.w(TAG, "start fail " + e);
            server = null;
            port = 0;
        }
    }

    public boolean ok() {
        return server != null && port > 0;
    }

    public String url(Task t, int idx) {
        return "http://127.0.0.1:" + port + "/s/" + t.hash + "/" + idx;
    }

    private void loop() {
        while (server != null && !server.isClosed()) {
            try {
                Socket s = server.accept();
                Thread t = new Thread(() -> handle(s), "stream-conn");
                t.setDaemon(true);
                t.start();
            } catch (Throwable e) {
                if (server == null || server.isClosed()) return;
            }
        }
    }

    private void handle(Socket s) {
        try {
            s.setSoTimeout(30000);
            java.io.InputStream in = s.getInputStream();
            StringBuilder head = new StringBuilder();
            int b;
            while ((b = in.read()) != -1) {
                head.append((char) b);
                if (head.length() > 4 && head.substring(head.length() - 4).equals("\r\n\r\n")) break;
            }
            String reqHead = head.toString();
            String first = reqHead.split("\r\n")[0];
            String[] parts = first.split(" ");
            if (parts.length < 2) {
                s.close();
                return;
            }
            String method = parts[0];
            String path = parts[1];
            String range = null;
            for (String line : reqHead.split("\r\n")) {
                if (line.toLowerCase(Locale.ROOT).startsWith("range:")) {
                    range = line.substring(6).trim();
                }
            }
            String[] seg = path.split("/");
            if (seg.length < 4 || !"s".equals(seg[1])) {
                writeSimple(s, "404 Not Found");
                return;
            }
            String hash = seg[2];
            int idx;
            try {
                idx = Integer.parseInt(seg[3]);
            } catch (Throwable e) {
                writeSimple(s, "404 Not Found");
                return;
            }
            Task t = engine.find(hash);
            if (t == null) {
                writeSimple(s, "404 Not Found");
                return;
            }
            long[] geom = engine.fileGeom(t, idx);
            if (geom == null) {
                writeSimple(s, "404 Not Found");
                return;
            }
            long size = geom[1];
            File f = engine.localFile(t, idx);
            if (f == null) {
                writeSimple(s, "404 Not Found");
                return;
            }
            long start = 0, end = Math.max(0, size - 1);
            boolean partial = false;
            if (range != null && range.startsWith("bytes=")) {
                String r = range.substring(6);
                int dash = r.indexOf('-');
                if (dash >= 0) {
                    try {
                        String a = r.substring(0, dash).trim();
                        String c = r.substring(dash + 1).trim();
                        if (!a.isEmpty()) {
                            start = Long.parseLong(a);
                            if (!c.isEmpty()) end = Math.min(Long.parseLong(c), size - 1);
                            partial = true;
                        } else if (!c.isEmpty()) {
                            start = Math.max(0, size - Long.parseLong(c));
                            partial = true;
                        }
                    } catch (Throwable ignored) {
                    }
                }
            }
            if (start >= size) {
                writeSimple(s, "416 Range Not Satisfiable");
                return;
            }
            // 请求的第一片还没下到：先等一小会儿，等不到就回 503，别把连接挂成黑屏干等
            if (!"HEAD".equals(method) && !engine.haveAt(t, idx, start)) {
                long waitStart = System.currentTimeMillis();
                while (!engine.haveAt(t, idx, start)) {
                    engine.prioritizeRead(t, idx, start, PRIORITY_AHEAD);
                    if (System.currentTimeMillis() - waitStart > HOLE_WAIT_MS) {
                        Diag.i(TAG, "起始位置仍缺片，回 503 让播放器重试 pos=" + start);
                        writeStatus(s, "503 Service Unavailable", "Retry-After: 3\r\n");
                        return;
                    }
                    if (peerGone(s)) return;
                    Thread.sleep(120);
                }
            }
            OutputStream out = s.getOutputStream();
            StringBuilder resp = new StringBuilder();
            resp.append(partial ? "HTTP/1.1 206 Partial Content\r\n" : "HTTP/1.1 200 OK\r\n");
            resp.append("Content-Type: video/mp4\r\n");
            resp.append("Accept-Ranges: bytes\r\n");
            resp.append("Content-Length: ").append(end - start + 1).append("\r\n");
            if (partial) resp.append("Content-Range: bytes ").append(start).append("-").append(end)
                    .append("/").append(size).append("\r\n");
            resp.append("Connection: close\r\n\r\n");
            out.write(resp.toString().getBytes("UTF-8"));
            out.flush();
            if ("HEAD".equals(method)) {
                s.close();
                return;
            }
            Diag.i(TAG, "播放器请求 idx=" + idx + " range=" + range + " start=" + start + " end=" + end);
            serve(s, t, idx, f, start, end, out);
        } catch (Throwable e) {
            Log.d(TAG, "conn end " + e);
        } finally {
            try {
                s.close();
            } catch (Throwable ignored) {
            }
        }
    }

    private void serve(Socket s, Task t, int idx, File f, long start, long end, OutputStream out) {
        byte[] buf = new byte[256 * 1024];
        long pos = start;
        long lastMove = System.currentTimeMillis();
        long lastGoneCheck = 0;
        long firstBlockMs = 0;
        long openedMs = System.currentTimeMillis();
        try (RandomAccessFile raf = new RandomAccessFile(f, "r")) {
            while (pos <= end) {
                // 读指针就是播放器最急的位置：让下载器跟着它走，起播（时长还没解析出来）和拖进度条都靠这个
                engine.prioritizeRead(t, idx, pos, PRIORITY_AHEAD);
                if (!engine.haveAt(t, idx, pos)) {
                    // 播放器拖进度条/退出时会直接丢掉这条连接。不察觉的话这个线程会一直停在旧位置，
                    // 把「旧读指针」当播放位置继续上报，刚拖过去的新位置又被打回低优先级。
                    long nowGone = System.currentTimeMillis();
                    if (nowGone - lastGoneCheck > 700) {
                        lastGoneCheck = nowGone;
                        if (peerGone(s)) {
                            Diag.i(TAG, "播放器已断开，停止等片 pos=" + pos);
                            return;
                        }
                    }
                    // 还没下载到这一片：等它一会儿
                    long waited = System.currentTimeMillis() - lastMove;
                    if (waited > 5000 && System.currentTimeMillis() - lastWaitLog > 5000) {
                        lastWaitLog = System.currentTimeMillis();
                        Diag.i(TAG, "等待分片 pos=" + pos + " 已等 " + (waited / 1000) + "s "
                                + engine.pieceState(t, idx, pos));
                    }
                    if (System.currentTimeMillis() - lastMove > HOLE_WAIT_MS) {
                        Diag.i(TAG, "中途缺片超过 " + HOLE_WAIT_MS / 1000 + "s，断开让播放器续播 pos=" + pos);
                        return;
                    }
                    try {
                        Thread.sleep(120);
                    } catch (InterruptedException ie) {
                        return;
                    }
                    continue;
                }
                int n = (int) Math.min(buf.length, end - pos + 1);
                raf.seek(pos);
                int read = raf.read(buf, 0, n);
                if (read <= 0) {
                    if (System.currentTimeMillis() - lastMove > 180000) return;
                    try {
                        Thread.sleep(120);
                    } catch (InterruptedException ie) {
                        return;
                    }
                    continue;
                }
                if (firstBlockMs == 0) {
                    firstBlockMs = System.currentTimeMillis() - openedMs;
                    Diag.i(TAG, "首块送出 等了 " + firstBlockMs + "ms pos=" + pos);
                }
                out.write(buf, 0, read);
                out.flush();
                pos += read;
                lastMove = System.currentTimeMillis();
            }
        } catch (Throwable e) {
            Log.d(TAG, "serve end " + e);
        }
    }

    /** 客户端是否已经把连接关掉了：用 1ms 超时探一次，读到 EOF 就是断了。 */
    private static boolean peerGone(Socket s) {
        if (s == null || s.isClosed()) return true;
        try {
            s.setSoTimeout(1);
            int r = s.getInputStream().read();
            s.setSoTimeout(30000);
            return r < 0;
        } catch (java.net.SocketTimeoutException te) {
            return false;
        } catch (Throwable e) {
            return true;
        }
    }

    private void writeStatus(Socket s, String status, String extraHeaders) {
        try {
            String r = "HTTP/1.1 " + status + "\r\n" + extraHeaders
                    + "Content-Length: 0\r\nConnection: close\r\n\r\n";
            s.getOutputStream().write(r.getBytes("UTF-8"));
            s.getOutputStream().flush();
        } catch (Throwable ignored) {
        }
    }

    private void writeSimple(Socket s, String status) {
        try {
            String r = "HTTP/1.1 " + status + "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
            s.getOutputStream().write(r.getBytes("UTF-8"));
            s.getOutputStream().flush();
        } catch (Throwable ignored) {
        }
    }
}