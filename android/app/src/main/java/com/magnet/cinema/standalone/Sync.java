package com.magnet.cinema.standalone;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.Uri;
import android.text.TextUtils;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/** 多端同步：坚果云 / Nextcloud / 自建 WebDAV。云端一个目录里放 3 个 json：
 *  history.json（观看记录）、favorites.json（收藏）、sites.json（站点），
 *  与 PC 版格式一致，两个端填同一个服务器和账号即可互通。 */
public final class Sync {

    public static final String K_URL = "sync_url";
    public static final String K_USER = "sync_user";
    public static final String K_PASS = "sync_pass";
    public static final String K_AUTO = "sync_auto";
    public static final String K_ENABLED = "sync_enabled";
    public static final String K_ITEMS = "sync_items";

    /** 坚果云默认地址；PC 端默认也一样 */
    public static final String DEFAULT_URL = "https://dav.jianguoyun.com/dav/";
    // 云端目录沿用旧名，保证老版本/多端同步不断开
    public static final String FOLDER = "MagPlayer";

    public static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("magnet_cinema", Context.MODE_PRIVATE);
    }

    /** WebDAV 密码单独放加密的 SharedPreferences（AES-256-GCM，密钥在系统 Keystore 里） */
    private static SharedPreferences securePrefs(Context c) {
        try {
            androidx.security.crypto.MasterKey key =
                    new androidx.security.crypto.MasterKey.Builder(c)
                            .setKeyScheme(androidx.security.crypto.MasterKey.KeyScheme.AES256_GCM)
                            .build();
            return androidx.security.crypto.EncryptedSharedPreferences.create(
                    c, "magnet_secure", key,
                    androidx.security.crypto.EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                    androidx.security.crypto.EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM);
        } catch (Throwable e) {
            // Keystore 在少数设备上会坏：退回普通 prefs，至少功能还能用
            return c.getSharedPreferences("magnet_secure_fallback", Context.MODE_PRIVATE);
        }
    }

    /** 读密码；老版本明文存在 magnet_cinema 里的，顺手迁移过去并删掉明文 */
    public static String getPassword(Context c) {
        try {
            SharedPreferences sec = securePrefs(c);
            String v = sec.getString(K_PASS, "");
            if (!TextUtils.isEmpty(v)) return v;
            String old = prefs(c).getString(K_PASS, "");
            if (!TextUtils.isEmpty(old)) {
                sec.edit().putString(K_PASS, old).apply();
                prefs(c).edit().remove(K_PASS).apply();
            }
            return old;
        } catch (Throwable e) {
            return prefs(c).getString(K_PASS, "");
        }
    }

    public static void setPassword(Context c, String v) {
        try {
            securePrefs(c).edit().putString(K_PASS, v == null ? "" : v).apply();
            prefs(c).edit().remove(K_PASS).apply();
        } catch (Throwable e) {
            prefs(c).edit().putString(K_PASS, v == null ? "" : v).apply();
        }
    }

    public static boolean configured(Context c) {
        return !TextUtils.isEmpty(prefs(c).getString(K_USER, ""));
    }

    public static boolean enabled(Context c) {
        return prefs(c).getBoolean(K_ENABLED, false);
    }

    public interface Cb {
        void done(boolean ok, String msg);
    }

    /** 兼容旧调用：只同步全部内容 */
    public static void sync(Context c, Cb cb) {
        sync(c, cb, null);
    }

    /**
     * 后台线程执行：拉云端 -> 本地合并 -> 回写云端。
     *
     * @param only null=全部；"history" / "favorites" / "sites" 只同步一项
     */
    public static void sync(final Context c, final Cb cb, final String only) {
        final Context app = c.getApplicationContext();
        new Thread(() -> {
            try {
                String msg = doSync(app, only);
                cb.done(true, msg);
            } catch (Throwable e) {
                cb.done(false, msgFor(e));
            }
        }, "sync").start();
    }

    /** App 启动时静默同步一次（设置里启用才做） */
    public static void autoSync(Context c) {
        if (!enabled(c) || !configured(c)) return;
        sync(c, new Cb() {
            @Override
            public void done(boolean ok, String msg) {
                // 静默：结果只写日志，不打扰用户
                android.util.Log.i("Sync", (ok ? "自动同步成功：" : "自动同步失败：") + msg);
            }
        }, null);
    }

    private static String doSync(Context app, String only) throws Exception {
        SharedPreferences sp = prefs(app);
        String base = baseUrl(app);
        String user = sp.getString(K_USER, "");
        String pass = getPassword(app);
        if (TextUtils.isEmpty(user)) {
            throw new IllegalStateException("还没填账号（坚果云邮箱）");
        }
        ensureFolder(base, user, pass);

        JSONObject items = items(sp);
        boolean wantHistory = only == null || "history".equals(only);
        boolean wantFavorites = only == null || "favorites".equals(only);
        boolean wantSites = only == null || "sites".equals(only);
        List<String> parts = new ArrayList<>();

        if (wantHistory && items.optBoolean("history", true)) {
            HistoryStore hs = HistoryStore.get(app);
            String txt = getText(fileUrl(base, "history.json"), user, pass);
            if (txt != null && !txt.trim().isEmpty()) {
                hs.merge(parseHistory(txt));
            }
            putText(fileUrl(base, "history.json"), user, pass, hs.exportJson());
            parts.add("记录 " + hs.size() + " 条");
        }
        if (wantFavorites && items.optBoolean("favorites", true)) {
            String txt = getText(fileUrl(base, "favorites.json"), user, pass);
            int n = MovieLib.mergeFavorites(app, txt);
            putText(fileUrl(base, "favorites.json"), user, pass,
                    MovieLib.exportFavorites(app).toString());
            parts.add("收藏 " + n + " 部");
        }
        if (wantSites && items.optBoolean("sites", true)) {
            String txt = getText(fileUrl(base, "sites.json"), user, pass);
            int n = Sites.mergeRemote(app, txt);
            putText(fileUrl(base, "sites.json"), user, pass, Sites.exportJson(app).toString());
            parts.add("站点 " + n + " 个");
        }
        if (parts.isEmpty()) return "没有勾选要同步的内容";
        return "同步完成：" + TextUtils.join(" / ", parts);
    }

    /* ---------------- 云端读写 ---------------- */

    private static String baseUrl(Context c) {
        String url = prefs(c).getString(K_URL, DEFAULT_URL);
        if (TextUtils.isEmpty(url)) url = DEFAULT_URL;
        url = url.trim();
        if (!url.toLowerCase().startsWith("http://") && !url.toLowerCase().startsWith("https://")) {
            url = "https://" + url;
        }
        if (!url.endsWith("/")) url = url + "/";
        return url;
    }

    private static String fileUrl(String base, String name) {
        return base + Uri.encode(FOLDER) + "/" + name;
    }

    private static void ensureFolder(String base, String user, String pass) {
        try {
            WebDav.call(base, user, pass, "MKCOL", null);
        } catch (Throwable ignored) {
            // 目录已存在（405/409）或服务器不支持 MKCOL：都直接继续，后面 PUT 会给出真实错误
        }
        try {
            WebDav.call(base + Uri.encode(FOLDER) + "/", user, pass, "MKCOL", null);
        } catch (Throwable ignored) {
        }
    }

    private static String getText(String url, String user, String pass) throws Exception {
        WebDav.Resp r = WebDav.call(url, user, pass, "GET", null);
        if (r.notFound || r.body == null) return null;
        return new String(r.body, StandardCharsets.UTF_8);
    }

    private static void putText(String url, String user, String pass, String text) throws Exception {
        WebDav.save(url, user, pass, text);
    }

    private static List<HistoryStore.Item> parseHistory(String txt) {
        List<HistoryStore.Item> out = new ArrayList<>();
        try {
            String t = txt.trim();
            JSONArray arr;
            if (t.startsWith("{")) arr = new JSONObject(t).optJSONArray("items");
            else arr = new JSONArray(t);
            if (arr == null) return out;
            for (int i = 0; i < arr.length(); i++) {
                HistoryStore.Item it = HistoryStore.Item.from(arr.optJSONObject(i));
                if (it != null) out.add(it);
            }
        } catch (Throwable ignored) {
        }
        return out;
    }

    private static JSONObject items(SharedPreferences sp) {
        try {
            return new JSONObject(sp.getString(K_ITEMS, "{}"));
        } catch (Throwable e) {
            return new JSONObject();
        }
    }

    private static String msgFor(Throwable e) {
        String m = e.getMessage() == null ? "" : e.getMessage();
        if (m.contains("401")) {
            return "认证失败（HTTP 401）：坚果云要用「应用密码」，不是登录密码";
        }
        if (m.contains("404") || m.contains("409")) {
            return "云端目录不存在且自动创建失败（HTTP " + m.replaceAll("[^0-9]", "") + "），"
                    + "检查服务器地址是否以 /dav/ 结尾";
        }
        if (m.contains("507")) return "坚果云空间不足（HTTP 507）";
        return "同步失败：" + (m.length() > 80 ? m.substring(0, 80) : m);
    }
}
