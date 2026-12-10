package com.magnet.cinema.standalone;

import android.content.Context;
import android.content.SharedPreferences;
import android.text.TextUtils;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** 收藏的影视站 / 字幕站：可带 {q} 搜索模板，一键带片名去搜 */
public final class Sites {

    public static class Site {
        public String name = "";
        public String url = "";
        public String note = "";
        public String kind = "movie";   // movie / sub
        public String search = "";      // 搜索模板，{q} 代表关键字

        public JSONObject toJson() {
            try {
                JSONObject o = new JSONObject();
                o.put("name", name);
                o.put("url", url);
                o.put("note", note);
                o.put("kind", kind);
                o.put("search", search);
                return o;
            } catch (Exception e) {
                return new JSONObject();
            }
        }

        public static Site from(JSONObject o) {
            if (o == null) return null;
            Site s = new Site();
            s.name = o.optString("name", "");
            s.url = o.optString("url", "");
            s.note = o.optString("note", "");
            s.kind = o.optString("kind", "movie");
            s.search = o.optString("search", "");
            return s;
        }
    }

    private static final String KEY = "site_list";

    /** 首次进入时给几个能直接用的站点，用户可改可删 */
    private static List<Site> defaults() {
        List<Site> out = new ArrayList<>();
        out.add(mk("BTDigg（DHT 磁力索引）", "https://btdig.com",
                "https://btdig.com/search?q={q}", "movie", ""));
        out.add(mk("BT4G", "https://bt4gprx.com",
                "https://bt4gprx.com/search?q={q}", "movie", ""));
        out.add(mk("磁力搜（示例，可改成你常用的）", "https://cilisousuo.cc",
                "https://cilisousuo.cc/search?word={q}", "movie", ""));
        out.add(mk("OpenSubtitles", "https://www.opensubtitles.org",
                "https://www.opensubtitles.org/zh/search/sublanguageid-all/moviename-{q}",
                "sub", ""));
        out.add(mk("SUBHD", "https://subhd.tv", "https://subhd.tv/search/{q}", "sub", ""));
        out.add(mk("字幕库", "https://www.zimuku.org",
                "https://www.zimuku.org/search?q={q}", "sub", ""));
        out.add(mk("Assrt 字幕组", "https://assrt.net",
                "https://assrt.net/sub/?searchword={q}", "sub", ""));
        return out;
    }

    private static Site mk(String n, String u, String s, String k, String note) {
        Site x = new Site();
        x.name = n;
        x.url = u;
        x.search = s;
        x.kind = k;
        x.note = note;
        return x;
    }

    public static List<Site> load(Context c) {
        List<Site> out = new ArrayList<>();
        SharedPreferences sp = Sync.prefs(c);
        String raw = sp.getString(KEY, "");
        if (raw == null || raw.isEmpty()) {
            List<Site> d = defaults();
            save(c, d);
            return d;
        }
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                Site s = Site.from(arr.optJSONObject(i));
                if (s != null && !s.url.isEmpty()) out.add(s);
            }
        } catch (Throwable ignored) {
        }
        return out;
    }

    public static List<Site> load(Context c, String kind) {
        List<Site> all = load(c);
        List<Site> out = new ArrayList<>();
        for (Site s : all) {
            if (kind.equals(s.kind)) out.add(s);
        }
        if (kind.equals("movie") && out.isEmpty()) {
            // 老版本存的站点没有 kind，默认当影视站
            for (Site s : all) {
                if (s.kind == null || s.kind.isEmpty()) out.add(s);
            }
        }
        return out;
    }

    public static void save(Context c, List<Site> list) {
        JSONArray arr = new JSONArray();
        for (Site s : list) arr.put(s.toJson());
        Sync.prefs(c).edit().putString(KEY, arr.toString()).apply();
    }

    /* ---------------- 站点收藏的多端同步 ---------------- */

    /** 导出成与 PC 版一致的格式：{"updated":ts,"movies":[...],"subs":[...]} */
    public static JSONObject exportJson(Context c) {
        try {
            JSONArray movies = new JSONArray();
            JSONArray subs = new JSONArray();
            for (Site s : load(c)) {
                if ("sub".equals(s.kind)) subs.put(s.toJson());
                else movies.put(s.toJson());
            }
            JSONObject out = new JSONObject();
            out.put("updated", System.currentTimeMillis());
            out.put("movies", movies);
            out.put("subs", subs);
            return out;
        } catch (Throwable e) {
            return new JSONObject();
        }
    }

    /** 合并云端站点：按 url 去重，本地已有的保留本地（名称/备注不被覆盖）。返回合并后总数。 */
    public static int mergeRemote(Context c, String remoteJson) {
        List<Site> local = load(c);
        if (remoteJson == null || remoteJson.trim().isEmpty()) return local.size();
        java.util.Set<String> seen = new java.util.HashSet<>();
        for (Site s : local) seen.add(s.url.toLowerCase());
        try {
            String t = remoteJson.trim();
            JSONObject root;
            if (t.startsWith("{")) {
                root = new JSONObject(t);
            } else {
                root = new JSONObject();
                root.put("movies", new JSONArray(t));
            }
            String[] groups = {"movies", "subs"};
            for (String g : groups) {
                JSONArray arr = root.optJSONArray(g);
                if (arr == null) continue;
                for (int i = 0; i < arr.length(); i++) {
                    Site s = Site.from(arr.optJSONObject(i));
                    if (s == null) continue;
                    s.url = fixUrl(s.url);
                    if (s.url.isEmpty() || seen.contains(s.url.toLowerCase())) continue;
                    if (TextUtils.isEmpty(s.kind)) s.kind = "subs".equals(g) ? "sub" : "movie";
                    s.search = s.search == null ? "" : s.search;
                    s.note = s.note == null ? "" : s.note;
                    local.add(s);
                    seen.add(s.url.toLowerCase());
                }
            }
        } catch (Throwable ignored) {
        }
        save(c, local);
        return local.size();
    }

    public static String fixUrl(String url) {
        String u = url == null ? "" : url.trim();
        if (u.isEmpty()) return "";
        if (!u.toLowerCase().startsWith("http://") && !u.toLowerCase().startsWith("https://")) {
            u = "https://" + u;
        }
        return u;
    }

    /** 把关键字套进搜索模板 */
    public static String searchUrl(Site s, String keyword) {
        String kw = keyword == null ? "" : keyword.trim();
        if (kw.isEmpty()) return s.url;
        if (s.search == null || s.search.trim().isEmpty()) return s.url;
        try {
            return s.search.replace("{q}", java.net.URLEncoder.encode(kw, "UTF-8"));
        } catch (Throwable e) {
            return s.url;
        }
    }

    /** 从文件名/任务名里抠片名 */
    public static String cleanKeyword(String name) {
        if (name == null) return "";
        String s = name.replaceAll("(?i)\\.(mp4|mkv|avi|rmvb|wmv|flv|ts|mov|m2ts|srt|ass|vtt)$", "");
        s = s.replaceAll("[\\[\\(【（].*?[\\]\\)】）]", " ");
        s = s.replaceAll("(?i)\\b(1080p|2160p|720p|4k|uhd|bluray|blu-ray|web-?dl|webrip|hdtv|"
                + "x264|x265|h264|h265|hevc|aac|dts|ac3|remux|hdr|10bit|proper|repack|"
                + "chs|cht|eng|中字|国语|粤语|双语)\\b", " ");
        s = s.replaceAll("[._]+", " ");
        s = s.replaceAll("\\s{2,}", " ").trim();
        return s.length() > 80 ? s.substring(0, 80) : s;
    }
}