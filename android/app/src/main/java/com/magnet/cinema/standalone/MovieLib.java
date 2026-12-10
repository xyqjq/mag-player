package com.magnet.cinema.standalone;

import android.content.Context;
import android.graphics.Bitmap;
import android.media.MediaMetadataRetriever;
import android.text.TextUtils;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** 电影库数据：任务里的视频 + 下载目录里的视频 + 手动添加的本地片 + 收藏 */
public final class MovieLib {

    private static final String TAG = "MovieLib";

    public static class Item {
        public String id = "";
        public String title = "";
        public String hash = "";
        public String magnet = "";
        public String state = "";
        public int idx = -1;
        public long size, done;
        public boolean complete, fav, localOnly;
        public File file;
    }

    public static String cleanTitle(String name) {
        if (name == null) return "";
        String s = new File(name).getName();
        int dot = s.lastIndexOf('.');
        if (dot > 2) s = s.substring(0, dot);
        s = s.replaceAll("[\\[\\{][^\\]\\}]*[\\]\\}]", " ");
        s = s.replaceAll("[._]+", " ");
        s = s.replaceAll("(?i)\\b(2160p|1080p|720p|480p|4k|uhd|bluray|blu-ray|bdrip|webrip|web-dl|webdl|hdrip|dvdrip|hdtv|remux|proper|repack|x264|x265|h264|h265|hevc|aac|ac3|dts|truehd|atmos|10bit|8bit|hdr10?|chs|cht|eng|chi)\\b", " ");
        s = s.replaceAll("\\s{2,}", " ").trim();
        return s.isEmpty() ? name : s;
    }

    private static String hid(String s) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-1");
            byte[] b = md.digest(s.getBytes("UTF-8"));
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 8; i++) sb.append(String.format("%02x", b[i]));
            return sb.toString();
        } catch (Throwable e) {
            return String.valueOf(s.hashCode());
        }
    }

    /* ---------------- 收藏 / 本地 ---------------- */

    private static JSONArray arr(Context c, String key) {
        try {
            String s = Sync.prefs(c).getString(key, "[]");
            return new JSONArray(s == null ? "[]" : s);
        } catch (Throwable e) {
            return new JSONArray();
        }
    }

    private static void save(Context c, String key, JSONArray a) {
        Sync.prefs(c).edit().putString(key, a.toString()).apply();
    }

    public static boolean isFav(Context c, String magnet) {
        if (TextUtils.isEmpty(magnet)) return false;
        JSONArray a = arr(c, "lib_favs");
        for (int i = 0; i < a.length(); i++) {
            JSONObject o = a.optJSONObject(i);
            if (o != null && magnet.equals(o.optString("magnet"))) return true;
        }
        return false;
    }

    public static void toggleFav(Context c, String title, String magnet) {
        JSONArray a = arr(c, "lib_favs");
        JSONArray n = new JSONArray();
        boolean removed = false;
        for (int i = 0; i < a.length(); i++) {
            JSONObject o = a.optJSONObject(i);
            if (o != null && magnet != null && magnet.equals(o.optString("magnet"))) {
                removed = true;
                continue;
            }
            n.put(o);
        }
        if (!removed) {
            try {
                JSONObject o = new JSONObject();
                o.put("title", title == null ? "未命名" : title);
                o.put("magnet", magnet == null ? "" : magnet);
                o.put("added", System.currentTimeMillis());
                n.put(o);
            } catch (Throwable ignored) {
            }
        }
        save(c, "lib_favs", n);
    }

    public static void addLocal(Context c, String path) {
        try {
            String p = new File(path).getAbsolutePath();
            JSONArray a = arr(c, "lib_locals");
            for (int i = 0; i < a.length(); i++) {
                if (p.equals(a.optString(i))) return;
            }
            a.put(p);
            save(c, "lib_locals", a);
        } catch (Throwable ignored) {
        }
    }

    public static void removeLocal(Context c, String path) {
        JSONArray a = arr(c, "lib_locals");
        JSONArray n = new JSONArray();
        for (int i = 0; i < a.length(); i++) {
            String s = a.optString(i);
            if (!s.equals(path)) n.put(s);
        }
        save(c, "lib_locals", n);
    }

    /* ---------------- 汇总 ---------------- */

    public interface Cb {
        void done(List<Item> list);
    }

    /** 任务里的视频（异步取文件列表） + 下载目录里的本地片 + 手动添加 + 收藏 */
    public static void buildAsync(final Context c, final Cb cb) {
        final Engine en = Engine.get(c);
        final List<Task> tasks = en.tasks();
        final List<Item> out = new ArrayList<Item>();
        if (tasks.isEmpty()) {
            finishLocal(c, en, out, cb);
            return;
        }
        final java.util.concurrent.atomic.AtomicInteger left =
                new java.util.concurrent.atomic.AtomicInteger(tasks.size());
        for (final Task t : tasks) {
            en.filesOf(t, list -> {
                for (Engine.FileRow r : list) {
                    if (!r.video) continue;
                    Item it = new Item();
                    it.hash = t.hash == null ? "" : t.hash;
                    it.magnet = t.magnet == null ? "" : t.magnet;
                    it.idx = r.idx;
                    it.title = cleanTitle(r.name);
                    it.size = r.size;
                    it.state = "任务";
                    it.id = "t:" + it.hash + ":" + r.idx;
                    it.file = en.localFile(t, r.idx);
                    long[] pr = en.fileProgress(t, r.idx);
                    if (pr != null) {
                        it.done = pr[0];
                        it.size = pr[1];
                        it.complete = pr[1] > 0 && pr[0] >= pr[1];
                    }
                    it.fav = isFav(c, it.magnet);
                    out.add(it);
                }
                if (left.decrementAndGet() == 0) finishLocal(c, en, out, cb);
            });
        }
    }

    private static void finishLocal(Context c, Engine en, List<Item> out, Cb cb) {
        List<String> seen = new ArrayList<>();
        for (Item x : out) {
            if (x.file != null) seen.add(x.file.getAbsolutePath());
        }
        File root = en.root;
        if (root != null && root.exists()) {
            List<File> all = new ArrayList<>();
            collect(root, all);
            for (File f : all) {
                if (seen.contains(f.getAbsolutePath())) continue;
                Item it = new Item();
                it.id = "f:" + f.getAbsolutePath();
                it.title = cleanTitle(f.getName());
                it.file = f;
                it.size = f.length();
                it.done = f.length();
                it.complete = true;
                it.localOnly = true;
                it.state = "本地";
                out.add(it);
                seen.add(f.getAbsolutePath());
            }
        }
        JSONArray locals = arr(c, "lib_locals");
        for (int i = 0; i < locals.length(); i++) {
            String p = locals.optString(i);
            File f = new File(p);
            if (!f.isFile() || seen.contains(f.getAbsolutePath())) continue;
            Item it = new Item();
            it.id = "f:" + f.getAbsolutePath();
            it.title = cleanTitle(f.getName());
            it.file = f;
            it.size = f.length();
            it.done = f.length();
            it.complete = true;
            it.localOnly = true;
            it.state = "本地";
            out.add(it);
            seen.add(f.getAbsolutePath());
        }
        JSONArray favs = arr(c, "lib_favs");
        for (int i = 0; i < favs.length(); i++) {
            JSONObject o = favs.optJSONObject(i);
            if (o == null) continue;
            String mag = o.optString("magnet");
            boolean dup = false;
            for (Item x : out) {
                if (!TextUtils.isEmpty(mag) && mag.equals(x.magnet)) dup = true;
            }
            if (dup) continue;
            Item it = new Item();
            it.id = "v:" + hid(mag);
            it.title = o.optString("title", "未命名");
            it.magnet = mag;
            it.fav = true;
            it.state = "收藏";
            out.add(it);
        }
        cb.done(new ArrayList<>(out));
    }

    private static void collect(File dir, List<File> out) {
        if (dir == null || !dir.isDirectory() || out.size() > 400) return;
        File[] fs = dir.listFiles();
        if (fs == null) return;
        for (File f : fs) {
            if (f.isDirectory()) collect(f, out);
            else if (Engine.isVideo(f.getName())) out.add(f);
        }
    }

    /* ---------------- 封面 ---------------- */

    public static File coverFile(Context c, Item it) {
        File dir = new File(c.getFilesDir(), "covers");
        if (!dir.exists()) dir.mkdirs();
        return new File(dir, hid(it.id) + ".jpg");
    }

    /** 抽一帧存成封面（在后台线程调用） */
    public static File makeCover(Context c, Item it) {
        if (it == null || it.file == null || !it.file.exists()) return null;
        File out = coverFile(c, it);
        if (out.exists() && out.length() > 1024) return out;
        MediaMetadataRetriever mmr = new MediaMetadataRetriever();
        try {
            mmr.setDataSource(it.file.getAbsolutePath());
            String ms = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION);
            long dur = 0;
            try {
                dur = Long.parseLong(ms == null ? "0" : ms);
            } catch (Throwable ignored) {
            }
            long at = Math.max(3000, dur / 4);
            Bitmap bmp = mmr.getFrameAtTime(at * 1000L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC);
            if (bmp == null) bmp = mmr.getFrameAtTime(0);
            if (bmp == null) return null;
            // 缩到 2:3 竖版
            int w = 360, h = 540;
            int sw = bmp.getWidth(), sh = bmp.getHeight();
            float scale = Math.max(w / (float) sw, h / (float) sh);
            int nw = Math.round(sw * scale), nh = Math.round(sh * scale);
            Bitmap scaled = Bitmap.createScaledBitmap(bmp, nw, nh, true);
            int x = Math.max(0, (nw - w) / 2), y = Math.max(0, (nh - h) / 2);
            Bitmap crop = Bitmap.createBitmap(scaled, x, y, Math.min(w, nw), Math.min(h, nh));
            FileOutputStream fo = new FileOutputStream(out);
            crop.compress(Bitmap.CompressFormat.JPEG, 88, fo);
            fo.close();
            return out;
        } catch (Throwable e) {
            Log.w(TAG, "cover fail " + e);
            return null;
        } finally {
            try {
                mmr.release();
            } catch (Throwable ignored) {
            }
        }
    }

    public static String sizeText(long n) {
        if (n <= 0) return "-";
        double d = n;
        String[] u = {"B", "KB", "MB", "GB", "TB"};
        int i = 0;
        while (d >= 1024 && i < u.length - 1) {
            d /= 1024;
            i++;
        }
        return String.format(Locale.ROOT, i >= 2 ? "%.1f %s" : "%.0f %s", d, u[i]);
    }
}