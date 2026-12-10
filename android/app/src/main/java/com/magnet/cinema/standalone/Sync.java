package com.magnet.cinema.standalone;

import android.content.Context;
import android.content.SharedPreferences;
import android.text.TextUtils;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** 播放记录的多端同步：与 PC 版共用同一个 WebDAV json 文件与字段 */
public final class Sync {

    public static final String K_URL = "sync_url";
    public static final String K_USER = "sync_user";
    public static final String K_PASS = "sync_pass";
    public static final String K_AUTO = "sync_auto";

    public static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("magnet_cinema", Context.MODE_PRIVATE);
    }

    public static boolean configured(Context c) {
        return !TextUtils.isEmpty(prefs(c).getString(K_URL, ""));
    }

    public interface Cb {
        void done(boolean ok, String msg);
    }

    /** 后台线程执行：拉取 -> 按 updated 新者胜合并 -> 回写 */
    public static void sync(Context c, Cb cb) {
        final Context app = c.getApplicationContext();
        new Thread(() -> {
            SharedPreferences sp = prefs(app);
            String url = sp.getString(K_URL, "");
            String user = sp.getString(K_USER, "");
            String pass = sp.getString(K_PASS, "");
            if (TextUtils.isEmpty(url)) {
                cb.done(false, "还没填同步地址（设置 → 记录同步）");
                return;
            }
            HistoryStore hs = HistoryStore.get(app);
            int remoteCount = 0;
            try {
                WebDav.Resp r = WebDav.call(url, user, pass, "GET", null);
                if (!r.notFound && r.body != null) {
                    String txt = new String(r.body, java.nio.charset.StandardCharsets.UTF_8).trim();
                    JSONArray arr;
                    if (txt.startsWith("{")) arr = new JSONObject(txt).optJSONArray("items");
                    else arr = new JSONArray(txt);
                    List<HistoryStore.Item> remote = new ArrayList<>();
                    if (arr != null) {
                        for (int i = 0; i < arr.length(); i++) {
                            HistoryStore.Item it = HistoryStore.Item.from(arr.optJSONObject(i));
                            if (it != null) remote.add(it);
                        }
                    }
                    remoteCount = remote.size();
                    hs.merge(remote);
                }
                WebDav.save(url, user, pass, hs.exportJson());
                cb.done(true, "同步完成：云端 " + remoteCount + " 条，本机合计 " + hs.size() + " 条");
            } catch (Throwable e) {
                cb.done(false, "同步失败：" + trim(e.getMessage()));
            }
        }, "sync").start();
    }

    private static String trim(String s) {
        if (s == null) return "网络异常";
        return s.length() > 80 ? s.substring(0, 80) : s;
    }
}