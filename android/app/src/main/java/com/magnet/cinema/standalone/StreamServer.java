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
            serve(t, idx, f, start, end, out);
        } catch (Throwable e) {
            Log.d(TAG, "conn end " + e);
        } finally {
            try {
                s.close();
            } catch (Throwable ignored) {
            }
        }
    }

    private void serve(Task t, int idx, File f, long start, long end, OutputStream out) {
        byte[] buf = new byte[256 * 1024];
        long pos = start;
        long lastMove = System.currentTimeMillis();
        try (RandomAccessFile raf = new RandomAccessFile(f, "r")) {
            while (pos <= end) {
                if (!engine.haveAt(t, idx, pos)) {
                    // 还没下载到这一片：等它一会儿
                    long waited = System.currentTimeMillis() - lastMove;
                    if (waited > 5000 && System.currentTimeMillis() - lastWaitLog > 5000) {
                        lastWaitLog = System.currentTimeMillis();
                        Log.i(TAG, "等待分片 pos=" + pos + " 已等 " + (waited / 1000) + "s "
                                + engine.pieceState(t, idx, pos));
                    }
                    if (System.currentTimeMillis() - lastMove > 180000) return;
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
                out.write(buf, 0, read);
                out.flush();
                pos += read;
                lastMove = System.currentTimeMillis();
            }
        } catch (Throwable e) {
            Log.d(TAG, "serve end " + e);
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