package com.magnet.cinema.standalone;

import android.text.TextUtils;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 播放记录。字段与 PC 版 history.json 完全一致：
 * {"items":[{id,key,idx,name,task,size,pos,dur,sub,magnet,updated}]}
 * id = key + ":" + idx，key 用 info hash，idx 用文件序号 ——
 * 和在 PC 上下过的同一个种子，会自动合并成同一条记录。
 */
public final class HistoryStore {

    private static final int MAX = 800;
    private static HistoryStore inst;

    public static synchronized HistoryStore get(android.content.Context c) {
        if (inst == null) inst = new HistoryStore(new File(c.getFilesDir(), "history.json"));
        return inst;
    }

    public static class Item {
        public String id = "";
        public String key = "";
        public int idx;
        public String name = "";
        public String task = "";
        public long size;
        public double pos;
        public double dur;
        public String sub = "";
        public String magnet = "";
        public long updated;

        public JSONObject toJson() {
            try {
                JSONObject o = new JSONObject();
                o.put("id", id);
                o.put("key", key);
                o.put("idx", idx);
                o.put("name", name);
                o.put("task", task);
                o.put("size", size);
                o.put("pos", Math.round(pos * 10) / 10.0);
                o.put("dur", Math.round(dur * 10) / 10.0);
                o.put("sub", sub);
                o.put("magnet", magnet);
                o.put("updated", updated);
                return o;
            } catch (Exception e) {
                return new JSONObject();
            }
        }

        public static Item from(JSONObject o) {
            if (o == null) return null;
            String id = o.optString("id", "");
            if (TextUtils.isEmpty(id)) return null;
            Item it = new Item();
            it.id = id;
            it.key = o.optString("key", "");
            it.idx = o.optInt("idx", 0);
            it.name = o.optString("name", "");
            it.task = o.optString("task", "");
            it.size = o.optLong("size", 0);
            it.pos = o.optDouble("pos", 0);
            it.dur = o.optDouble("dur", 0);
            it.sub = o.optString("sub", "");
            it.magnet = o.optString("magnet", "");
            it.updated = o.optLong("updated", 0);
            return it;
        }

        public int percent() {
            if (dur <= 0) return 0;
            return (int) Math.max(0, Math.min(100, Math.round(pos * 100 / dur)));
        }
    }

    private final File file;
    private final List<Item> items = new ArrayList<>();

    private HistoryStore(File f) {
        file = f;
        load();
    }

    public synchronized void load() {
        items.clear();
        try {
            if (!file.exists()) return;
            String s = IoUtil.readText(file);
            if (s == null) return;
            Object o = s.trim().startsWith("{") ? new JSONObject(s).opt("items") : new JSONArray(s);
            JSONArray arr = o instanceof JSONArray ? (JSONArray) o : new JSONArray();
            for (int i = 0; i < arr.length(); i++) {
                Item it = Item.from(arr.optJSONObject(i));
                if (it != null) items.add(it);
            }
            sort();
        } catch (Throwable e) {
            Log.w("HistoryStore", "读取失败 " + e);
        }
    }

    public synchronized void save() {
        try {
            JSONObject root = new JSONObject();
            JSONArray arr = new JSONArray();
            for (Item it : items) arr.put(it.toJson());
            root.put("items", arr);
            FileOutputStream fo = new FileOutputStream(file);
            fo.write(root.toString().getBytes(StandardCharsets.UTF_8));
            fo.close();
        } catch (Throwable e) {
            Log.w("HistoryStore", "保存失败 " + e);
        }
    }

    /** 播放器每隔十几秒上报一次 */
    public synchronized void upsert(String key, int idx, String name, String task,
                                   long size, double pos, double dur, String sub, String magnet) {
        if (TextUtils.isEmpty(key) || pos < 3) return;
        String id = key + ":" + idx;
        Item old = null;
        for (Item it : items) if (id.equals(it.id)) {
            old = it;
            break;
        }
        if (old == null) {
            old = new Item();
            old.id = id;
            old.key = key;
            old.idx = idx;
            items.add(old);
        }
        old.name = name == null ? "" : name;
        old.task = task == null ? "" : task;
        old.size = size;
        old.pos = pos;
        old.dur = dur;
        old.sub = sub == null ? "" : sub;
        if (!TextUtils.isEmpty(magnet)) old.magnet = magnet;
        old.updated = System.currentTimeMillis() / 1000L;
        sort();
        if (items.size() > MAX) items.subList(MAX, items.size()).clear();
        save();
    }

    private void sort() {
        Collections.sort(items, (a, b) -> Long.compare(b.updated, a.updated));
    }

    /** 查某一条（种子 hash + 文件序号，或本地文件的 local:xxx + 0），没有返回 null */
    public synchronized Item get(String key, int idx) {
        String id = key + ":" + idx;
        for (Item it : items) if (id.equals(it.id)) return it;
        return null;
    }

    public synchronized List<Item> list() {
        return new ArrayList<>(items);
    }

    /** 与远端合并：同 id 取 updated 较新的一条，返回合并后总数 */
    public synchronized int merge(List<Item> remote) {
        Map<String, Item> best = new LinkedHashMap<>();
        for (Item it : items) best.put(it.id, it);
        for (Item it : remote) {
            if (it == null || TextUtils.isEmpty(it.id)) continue;
            Item cur = best.get(it.id);
            if (cur == null || it.updated >= cur.updated) best.put(it.id, it);
        }
        items.clear();
        items.addAll(best.values());
        sort();
        if (items.size() > MAX) items.subList(MAX, items.size()).clear();
        save();
        return items.size();
    }

    public synchronized String exportJson() {
        try {
            JSONObject root = new JSONObject();
            JSONArray arr = new JSONArray();
            for (Item it : items) arr.put(it.toJson());
            root.put("items", arr);
            return root.toString();
        } catch (Exception e) {
            return "{\"items\":[]}";
        }
    }

    public synchronized void clear() {
        items.clear();
        save();
    }

    public synchronized int size() {
        return items.size();
    }
}