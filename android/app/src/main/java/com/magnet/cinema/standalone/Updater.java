package com.magnet.cinema.standalone;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;

/**
 * 自更新：拉 latest.json，比版本号，下载新 APK 并调起系统安装器。
 *
 * latest.json 放在仓库根目录，raw 地址即可当更新源（Gitee / GitHub 都行）：
 * { "version": "2.5", "apk": "https://.../mag-player-2.5.apk", "notes": "更新说明" }
 *
 * 想换源不用改代码：设置页没暴露开关，但 prefs 里的 update_feed 优先于默认地址。
 */
public final class Updater {

    /** 默认更新源，按顺序试：Gitee 主，GitHub 备（哪边先连上就用哪边的清单） */
    public static final String[] DEFAULT_FEEDS = {
            "https://gitee.com/xyqjq/mag-player/raw/master/latest.json",
            "https://raw.githubusercontent.com/xyqjq/mag-player/master/latest.json",
    };

    private static final String K_FEED = "update_feed";
    private static final String K_LAST_CHECK = "update_last_check";
    private static final long AUTO_INTERVAL_MS = 24L * 3600L * 1000L;

    private Updater() {
    }

    /** 当前实际尝试的源：设置里的自定义源（如果有）→ Gitee → GitHub */
    public static java.util.List<String> feeds(Context c) {
        java.util.ArrayList<String> out = new java.util.ArrayList<>();
        String f = prefs(c).getString(K_FEED, "");
        if (f != null && !f.trim().isEmpty()) out.add(f.trim());
        for (String d : DEFAULT_FEEDS) {
            if (!out.contains(d)) out.add(d);
        }
        return out;
    }

    /** 第一个源（给界面/日志用） */
    public static String feed(Context c) {
        return feeds(c).get(0);
    }

    public static String version(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName;
        } catch (Throwable e) {
            return "?";
        }
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("magnet", Context.MODE_PRIVATE);
    }

    /** 静默检查：距上次超过 24 小时才查，查到新版本才弹窗 */
    public static void autoCheck(Activity a) {
        long last = prefs(a).getLong(K_LAST_CHECK, 0L);
        if (System.currentTimeMillis() - last < AUTO_INTERVAL_MS) return;
        prefs(a).edit().putLong(K_LAST_CHECK, System.currentTimeMillis()).apply();
        check(a, false);
    }

    /** 手动检查：按 Gitee → GitHub 顺序试，哪个通用哪个；都没通才报错 */
    public static void check(Activity a, boolean manual) {
        final java.util.List<String> urls = feeds(a);
        new Thread(() -> {
            JSONObject json = null;
            String used = null;
            StringBuilder errs = new StringBuilder();
            for (String u : urls) {
                try {
                    JSONObject o = new JSONObject(httpGet(u));
                    if (o.optString("version", "").isEmpty() || o.optString("apk", "").isEmpty()) {
                        errs.append(host(u)).append(" 清单不完整；");
                        continue;
                    }
                    json = o;
                    used = u;
                    break;
                } catch (Throwable e) {
                    errs.append(host(u)).append(" ").append(shortMsg(e.toString())).append("；");
                }
            }
            final JSONObject j = json;
            final String usedUrl = used;
            final String error = errs.toString();
            a.runOnUiThread(() -> {
                if (j == null) {
                    if (manual) toast(a, "检查更新失败：" + shortMsg(error));
                    return;
                }
                String server = j.optString("version", "");
                String apk = j.optString("apk", "");
                String backup = j.optString("apk_backup", "");
                String sha = j.optString("apk_sha256", "").trim();
                String notes = j.optString("notes", "");
                android.util.Log.i("Updater", "更新清单来自 " + host(usedUrl) + "，服务器版本 " + server);
                if (!newer(server, version(a))) {
                    if (manual) toast(a, "已是最新版本 " + version(a));
                    return;
                }
                new AlertDialog.Builder(a)
                        .setTitle("发现新版本 " + server)
                        .setMessage((notes.isEmpty() ? "有新版本可用。" : notes)
                                + "\n\n当前版本 " + version(a) + " → " + server)
                        .setPositiveButton("下载并安装", (d, w) -> downloadAndInstall(a, apk, backup, server, sha))
                        .setNegativeButton("以后再说", null)
                        .show();
            });
        }, "update-check").start();
    }

    /** 先下主源，主源失败自动换 apk_backup（GitHub）再下一次 */
    private static void downloadAndInstall(Activity a, String apkUrl, String backupUrl,
                                      String ver, String sha256) {
        final AlertDialog dlg = new AlertDialog.Builder(a)
                .setTitle("正在下载 " + ver)
                .setMessage("0%")
                .setCancelable(true)
                .show();
        final Handler ui = new Handler(Looper.getMainLooper());
        final String[] urls = backupUrl == null || backupUrl.trim().isEmpty()
                ? new String[]{apkUrl}
                : new String[]{apkUrl, backupUrl.trim()};
        new Thread(() -> {
            File out = null;
            String err = null;
            for (int i = 0; i < urls.length && out == null; i++) {
                final int attempt = i;
                try {
                    File dir = new File(a.getExternalFilesDir(null), "update");
                    if (!dir.exists() && !dir.mkdirs()) throw new RuntimeException("建目录失败");
                    File target = new File(dir, "mag-player-" + ver + ".apk");
                    if (target.exists()) target.delete();
                    HttpURLConnection conn = open(urls[i]);
                    long total = conn.getContentLengthLong();
                    try (InputStream in = conn.getInputStream();
                         FileOutputStream fos = new FileOutputStream(target)) {
                        byte[] buf = new byte[64 * 1024];
                        long done = 0;
                        int n;
                        int lastPct = -1;
                        while ((n = in.read(buf)) > 0) {
                            fos.write(buf, 0, n);
                            done += n;
                            if (total > 0) {
                                int pct = (int) (done * 100 / total);
                                if (pct != lastPct) {
                                    lastPct = pct;
                                    final int p = pct;
                                    final long mb = done / 1024 / 1024;
                                    ui.post(() -> dlg.setMessage((attempt > 0 ? "备用源 " : "")
                                            + p + "%\n" + mb + " MB"));
                                }
                            }
                        }
                    }
                    if (target.length() <= 0) throw new RuntimeException("下载到 0 字节");
                    if (sha256 != null && !sha256.isEmpty()) {
                        String got = sha256Of(target);
                        if (!sha256.equalsIgnoreCase(got)) {
                            target.delete();
                            throw new RuntimeException("校验不一致（" + got + "）");
                        }
                    }
                    out = target;
                    err = null;
                } catch (Throwable e) {
                    err = e.toString();
                    if (attempt + 1 < urls.length) {
                        final String next = host(urls[attempt + 1]);
                        ui.post(() -> dlg.setMessage("主源失败，换备用源重试\n" + next));
                    }
                }
            }
            final File apk = out;
            final String e2 = err;
            ui.post(() -> {
                try {
                    dlg.dismiss();
                } catch (Throwable ignored) {
                }
                if (e2 != null || apk == null || !apk.exists()) {
                    toast(a, "下载失败：" + shortMsg(e2 == null ? "未知错误" : e2));
                    return;
                }
                install(a, apk);
            });
        }, "update-download").start();
    }

    /** 取域名，报错信息里用 */
    private static String host(String url) {
        try {
            String h = new URL(url).getHost();
            return h == null ? url : h;
        } catch (Throwable e) {
            return url;
        }
    }

    private static void install(Activity a, File apk) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                && !a.getPackageManager().canRequestPackageInstalls()) {
            toast(a, "请在系统设置里允许「MagPlayer」安装未知应用后重试");
            try {
                Intent i = new Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + a.getPackageName()));
                a.startActivity(i);
            } catch (Throwable ignored) {
            }
            return;
        }
        try {
            Uri uri = FileProvider.getUriForFile(a, a.getPackageName() + ".fileprovider", apk);
            Intent i = new Intent(Intent.ACTION_VIEW)
                    .setDataAndType(uri, "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            a.startActivity(i);
        } catch (Throwable e) {
            toast(a, "调起安装器失败：" + shortMsg(e.toString()));
        }
    }

    /** "2.10" > "2.9"：按数字段比，缺的段补 0 */
    static boolean newer(String remote, String local) {
        try {
            String[] r = remote.replaceAll("[^0-9.]", "").split("\\.");
            String[] l = local.replaceAll("[^0-9.]", "").split("\\.");
            int n = Math.max(r.length, l.length);
            for (int i = 0; i < n; i++) {
                int a = i < r.length && !r[i].isEmpty() ? Integer.parseInt(r[i]) : 0;
                int b = i < l.length && !l[i].isEmpty() ? Integer.parseInt(l[i]) : 0;
                if (a != b) return a > b;
            }
        } catch (Throwable ignored) {
        }
        return false;
    }

    private static String httpGet(String url) throws Exception {
        HttpURLConnection conn = open(url);
        try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), "UTF-8"))) {
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = br.readLine()) != null) sb.append(line).append('\n');
            return sb.toString();
        } finally {
            conn.disconnect();
        }
    }

    private static HttpURLConnection open(String url) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(30000);
        conn.setInstanceFollowRedirects(true);
        conn.setRequestProperty("User-Agent", "mag-player/" + Locale.ROOT + " update");
        int code = conn.getResponseCode();
        if (code == 301 || code == 302 || code == 307 || code == 308) {
            String loc = conn.getHeaderField("Location");
            conn.disconnect();
            if (loc == null) throw new RuntimeException("重定向无地址");
            return open(loc);
        }
        if (code != 200) throw new RuntimeException("HTTP " + code);
        return conn;
    }

    private static void toast(Activity a, String m) {
        Toast.makeText(a, m, Toast.LENGTH_LONG).show();
    }

    private static String shortMsg(String s) {
        return s.length() > 80 ? s.substring(0, 80) : s;
    }

    private static String sha256Of(File f) {
        try (java.io.InputStream in = new java.io.FileInputStream(f)) {
            java.security.MessageDigest md = java.security.MessageDigest.getInstance("SHA-256");
            byte[] buf = new byte[64 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) md.update(buf, 0, n);
            StringBuilder sb = new StringBuilder();
            for (byte b : md.digest()) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (Throwable e) {
            return "";
        }
    }
}
