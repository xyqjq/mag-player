package com.magnet.cinema.standalone;

import android.text.TextUtils;

import org.json.JSONObject;

/** 一个下载任务（磁力链接） */
public class Task {
    public String magnet = "";
    public String torrent = "";   // 导入的 .torrent 文件路径
    public String name = "";
    public String hash = "";
    public long added;
    public boolean paused;
    /** 每个文件的下载优先级（Priority.swig()，-1=没设置）；用来记住「只下这一集」这类选择 */
    public int[] filePrio;
    public transient boolean prioApplied;

    public String title() {
        if (!TextUtils.isEmpty(name)) return name;
        if (!TextUtils.isEmpty(hash) && hash.length() >= 8) return "磁力任务 " + hash.substring(0, 8);
        return "磁力任务";
    }

    public JSONObject toJson() {
        try {
            JSONObject o = new JSONObject();
            o.put("magnet", magnet);
            o.put("torrent", torrent == null ? "" : torrent);
            o.put("name", name == null ? "" : name);
            o.put("hash", hash == null ? "" : hash);
            o.put("added", added);
            o.put("paused", paused);
            if (filePrio != null && filePrio.length > 0) {
                org.json.JSONArray a = new org.json.JSONArray();
                for (int p : filePrio) a.put(p);
                o.put("prio", a);
            }
            return o;
        } catch (Exception e) {
            return new JSONObject();
        }
    }

    public static Task from(JSONObject o) {
        if (o == null) return null;
        Task t = new Task();
        t.magnet = o.optString("magnet", "");
        t.torrent = o.optString("torrent", "");
        t.name = o.optString("name", "");
        t.hash = o.optString("hash", "");
        t.added = o.optLong("added", 0);
        t.paused = o.optBoolean("paused", false);
        org.json.JSONArray pa = o.optJSONArray("prio");
        if (pa != null && pa.length() > 0) {
            int[] arr = new int[pa.length()];
            for (int i = 0; i < arr.length; i++) arr[i] = pa.optInt(i, -1);
            t.filePrio = arr;
        }
        return t;
    }
}
