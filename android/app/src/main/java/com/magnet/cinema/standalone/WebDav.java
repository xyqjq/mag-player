package com.magnet.cinema.standalone;

import android.util.Base64;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** 极简 WebDAV 客户端：支持坚果云 / Nextcloud / 自建，Basic 认证，读写一个 json 文件 */
public final class WebDav {

    public static final class Resp {
        public int code;
        public byte[] body;
        public boolean notFound;
    }

    private static HttpURLConnection open(String url, String user, String pass, String method) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setRequestMethod(method);
        c.setConnectTimeout(15000);
        c.setReadTimeout(30000);
        c.setInstanceFollowRedirects(true);
        c.setRequestProperty("User-Agent", "MagnetCinema-Android/1.8");
        if (user != null && user.length() > 0) {
            String tok = Base64.encodeToString((user + ":" + (pass == null ? "" : pass))
                    .getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP);
            c.setRequestProperty("Authorization", "Basic " + tok);
        }
        if (dataMethod(method)) c.setDoOutput(true);
        c.setDoInput(true);
        return c;
    }

    private static boolean dataMethod(String m) {
        return "PUT".equals(m) || "POST".equals(m);
    }

    public static Resp call(String url, String user, String pass, String method, String body) throws IOException {
        HttpURLConnection c = open(url, user, pass, method);
        if (body != null) {
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            OutputStream os = c.getOutputStream();
            os.write(body.getBytes(StandardCharsets.UTF_8));
            os.flush();
            os.close();
        }
        Resp r = new Resp();
        r.code = c.getResponseCode();
        if (r.code == 404) {
            r.notFound = true;
            c.disconnect();
            return r;
        }
        if (r.code >= 400) {
            c.disconnect();
            throw new IOException("HTTP " + r.code);
        }
        InputStream is = c.getInputStream();
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = is.read(buf)) > 0) bo.write(buf, 0, n);
        is.close();
        r.body = bo.toByteArray();
        c.disconnect();
        return r;
    }

    /** 有些 WebDAV 服务器不支持 PUT 覆盖，退一步用 POST */
    public static void save(String url, String user, String pass, String json) throws IOException {
        try {
            call(url, user, pass, "PUT", json);
        } catch (IOException e) {
            String m = e.getMessage() == null ? "" : e.getMessage();
            if (m.contains("405") || m.contains("501") || m.contains("403")) {
                call(url, user, pass, "POST", json);
            } else {
                throw e;
            }
        }
    }
}