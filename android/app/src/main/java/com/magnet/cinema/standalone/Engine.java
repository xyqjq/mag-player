package com.magnet.cinema.standalone;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.util.Log;

import com.frostwire.jlibtorrent.FileStorage;
import com.frostwire.jlibtorrent.Priority;
import com.frostwire.jlibtorrent.SessionManager;
import com.frostwire.jlibtorrent.Sha1Hash;
import com.frostwire.jlibtorrent.TorrentFlags;
import com.frostwire.jlibtorrent.TorrentHandle;
import com.frostwire.jlibtorrent.TorrentInfo;
import com.frostwire.jlibtorrent.TorrentStatus;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 本机 BT 引擎：jlibtorrent 会话 + 任务表 + 1 秒一次的状态快照。
 * 所有 jlibtorrent 调用都跑在同一个后台线程上，界面线程只读快照。
 */
public final class Engine {

    private static final String TAG = "Engine";
    private static Engine inst;

    public static synchronized Engine get(Context c) {
        if (inst == null) inst = new Engine(c.getApplicationContext());
        return inst;
    }

    public interface Cb<T> {
        void run(T value);
    }

    public static class Snap {
        public float progress;
        public long dl, ul, done, total;
        public int peers;
        public String state = "等待";
        public boolean finished, hasMeta, paused;
    }

    public static class FileRow {
        public int idx;
        public String path = "";
        public String name = "";
        public long size;
        public boolean video;
    }

    private final Context app;
    public final File root;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final List<Task> tasks = new ArrayList<>();
    private final LinkedBlockingQueue<Runnable> jobs = new LinkedBlockingQueue<>();
    private final Map<String, Snap> snaps = new HashMap<>();
    private final Map<String, Map<Integer, String>> pathCache = new HashMap<>();
    private final Set<String> seqApplied = new HashSet<>();
    private volatile int lastWinStart = -1;
    private volatile int lastWinEnd = -1;
    private volatile boolean pausedAll = false;
    // 播放器真正读到哪一片（StreamServer 上报）：起播解析索引时还没有时长，只能靠读指针定优先级
    private volatile String readWinKey = null;
    private volatile int readWinP0 = -1;
    private volatile int readWinP1 = -1;
    private volatile long readPriLastMs = 0;
    private volatile long lastReadSetMs = 0;
    private volatile long lastPrioSetMs = 0;
    private volatile int readCut = -1;
    private volatile int readWinLast = -1;
    private volatile long lastPriLogMs = 0;

    private SessionManager sm;
    private Thread worker;

    private static final Pattern BTIH = Pattern.compile("urn:btih:([0-9a-fA-F]{40}|[a-zA-Z2-7]{32})");
    private static final String[] VIDEO_EXT = {
            "mp4", "mkv", "avi", "mov", "wmv", "flv", "ts", "m2ts", "webm", "mpg", "mpeg", "rmvb", "m4v", "3gp"
    };

    private Engine(Context c) {
        app = c;
        File ext = c.getExternalFilesDir(null);
        if (ext == null) ext = c.getFilesDir();
        root = new File(ext, "downloads");
        if (!root.exists()) root.mkdirs();
        loadTasks();
        startWorker();
    }

    /* ---------------- 任务表持久化 ---------------- */

    private File tasksFile() {
        return new File(app.getFilesDir(), "tasks.json");
    }

    private void loadTasks() {
        try {
            // 主文件被截断就回退 .bak，避免一次断电把整个任务表清零
            String s = IoUtil.readJsonWithBackup(tasksFile());
            if (s == null || s.trim().isEmpty()) return;
            JSONArray arr = new JSONArray(s);
            for (int i = 0; i < arr.length(); i++) {
                Task t = Task.from(arr.getJSONObject(i));
                if (t != null && !TextUtils.isEmpty(t.magnet)) tasks.add(t);
            }
        } catch (Throwable e) {
            Log.w(TAG, "读取任务失败 " + e);
        }
    }

    private void saveTasks() {
        try {
            JSONArray arr = new JSONArray();
            synchronized (tasks) {
                for (Task t : tasks) arr.put(t.toJson());
            }
            String json = arr.toString();
            if (!IoUtil.writeTextAtomic(tasksFile(), json)) {
                Log.w(TAG, "任务表写入失败");
            }
        } catch (Throwable e) {
            Log.w(TAG, "保存任务失败 " + e);
        }
    }

    /* ---------------- 工作线程 ---------------- */

    private void startWorker() {
        worker = new Thread(() -> {
            while (true) {
                try {
                    Runnable r = jobs.poll(900, TimeUnit.MILLISECONDS);
                    if (r != null) {
                        try {
                            r.run();
                        } catch (Throwable e) {
                            Log.w(TAG, "job fail " + e);
                        }
                    }
                    if (sm != null) doSnapshot();
                } catch (InterruptedException e) {
                    return;
                }
            }
        }, "engine-worker");
        worker.start();
        jobs.offer(this::startSession);
    }

    // 磁力链接里常不带 tracker，靠 DHT 之外补几个公共 tracker，元数据能快很多
    private static final String[] TRACKERS = {
            "udp://tracker.opentrackr.org:1337/announce",
            "udp://open.tracker.cl:1337/announce",
            "udp://tracker.openbittorrent.com:6969/announce",
            "udp://opentracker.i2p.rocks:6969/announce",
            "https://tracker.gbitt.info:443/announce",
            "udp://tracker.torrent.eu.org:451/announce",
            "udp://open.stealth.si:80/announce",
            "udp://tracker.moeking.me:6969/announce",
            "udp://explodie.org:6969/announce",
            "udp://tracker1.bt.moack.co.kr:80/announce",
            "udp://tracker2.dler.org:80/announce",
            "udp://tracker3.itzmx.com:6969/announce",
            "udp://tracker4.fossd.net:6969/announce",
            "udp://open.demonii.com:1337/announce",
            "udp://tracker.tiny-vps.com:6969/announce",
            "udp://tracker.bittor.pw:1337/announce",
            "udp://tracker.theoks.net:6969/announce",
            "https://tracker.tamersunion.org:443/announce",
    };

    /** 看看 tracker 到底通不通：不通的话对端就只能靠 DHT 慢慢找 */
    public void logTrackers(Task t) {
        if (t == null || TextUtils.isEmpty(t.hash)) return;
        jobs.offer(() -> {
            try {
                TorrentHandle th = sm == null ? null : sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                StringBuilder sb = new StringBuilder();
                int ok = 0, bad = 0;
                for (com.frostwire.jlibtorrent.AnnounceEntry e : th.trackers()) {
                    boolean v = e.isVerified();
                    if (v) ok++; else bad++;
                    if (sb.length() < 600) {
                        sb.append(v ? "+" : "-").append(e.url())
                          .append("[做种").append(e.scrapeComplete())
                          .append("/下载").append(e.scrapeIncomplete()).append("] ");
                    }
                }
                Diag.i(TAG, "tracker 共 " + (ok + bad) + "：" + ok + " 通 / " + bad + " 未通 " + sb);
                // 连上的人太少时，重新去 announce 一次，把 tracker 手里最新的对端要回来
                try {
                    com.frostwire.jlibtorrent.TorrentStatus st = th.status();
                    if (st.numPeers() < 8) {
                        th.forceReannounce();
                        Diag.i(TAG, "对端只有 " + st.numPeers() + " 个，已强制重新 announce");
                    }
                } catch (Throwable ignored) {
                }
            } catch (Throwable e) {
                Diag.i(TAG, "tracker 状态读不到：" + e);
            }
        });
    }

    /** 用户自己填的 tracker（设置里每行一个），和内置的合在一起用 */
    public static java.util.List<String> customTrackers(Context c) {
        java.util.List<String> out = new java.util.ArrayList<>();
        try {
            String raw = Sync.prefs(c).getString("bt_trackers", "");
            for (String line : raw.split("[\\n,，\\s]+")) {
                String u = line.trim();
                if (u.isEmpty()) continue;
                if (!(u.startsWith("udp://") || u.startsWith("http://")
                        || u.startsWith("https://") || u.startsWith("wss://"))) continue;
                if (u.indexOf('/', u.indexOf("://") + 3) < 0) u = u + "/announce";
                if (!out.contains(u)) out.add(u);
            }
        } catch (Throwable ignored) {
        }
        return out;
    }

    /** 内置 tracker + 用户自定义，用于展示“推荐列表” */
    public static java.util.List<String> allTrackers(Context c) {
        java.util.List<String> out = new java.util.ArrayList<>();
        for (String t : TRACKERS) out.add(t);
        for (String t : customTrackers(c)) if (!out.contains(t)) out.add(t);
        return out;
    }

    /** 把公共 tracker 补进磁力链接（已有的不重复加） */
    static String withTrackers(String magnet) {
        if (TextUtils.isEmpty(magnet)) return magnet;
        StringBuilder sb = new StringBuilder(magnet);
        for (String tr : TRACKERS) {
            String enc = java.net.URLEncoder.encode(tr);
            if (magnet.contains(enc) || magnet.contains(tr)) continue;
            sb.append(sb.indexOf("?") >= 0 ? "&" : "?").append("tr=").append(enc);
        }
        return sb.toString();
    }

    /** 把用户自定义 tracker 拼到磁力里（内置的在 withTrackers 里加） */
    String magnetWithCustom(String magnet) {
        if (TextUtils.isEmpty(magnet)) return magnet;
        StringBuilder sb = new StringBuilder(magnet);
        for (String tr : customTrackers(app)) {
            String enc = java.net.URLEncoder.encode(tr);
            if (magnet.contains(enc) || magnet.contains(tr)) continue;
            sb.append(sb.indexOf("?") >= 0 ? "&" : "?").append("tr=").append(enc);
        }
        return sb.toString();
    }

    /** 把内置 + 自定义 tracker 补进所有已有任务：老任务也能借上新加的公共 tracker */
    public void applyTrackersToAll() {
        jobs.offer(() -> {
            int n = 0;
            for (Task t : tasks) {
                try {
                    com.frostwire.jlibtorrent.TorrentHandle th =
                            sm == null || TextUtils.isEmpty(t.hash) ? null : sm.find(new Sha1Hash(t.hash));
                    if (th == null) continue;
                    for (String tr : allTrackers(app)) {
                        th.addTracker(new com.frostwire.jlibtorrent.AnnounceEntry(tr));
                        n++;
                    }
                } catch (Throwable ignored) {
                }
            }
            final int cnt = n;
            ui.post(() -> Diag.i("Engine", "已给现有任务补 " + cnt + " 个公共 tracker"));
        });
    }

    /** 把自定义 tracker 加进所有已有任务（设置页保存后调用） */
    public void applyCustomTrackersToAll() {
        jobs.offer(() -> {
            int n = 0;
            for (Task t : tasks) {
                try {
                    com.frostwire.jlibtorrent.TorrentHandle th = sm == null || TextUtils.isEmpty(t.hash) ? null : sm.find(new Sha1Hash(t.hash));
                    if (th == null) continue;
                    for (String tr : customTrackers(app)) { th.addTracker(new com.frostwire.jlibtorrent.AnnounceEntry(tr)); n++; }
                } catch (Throwable ignored) {
                }
            }
            final int cnt = n;
            ui.post(() -> Log.i("Engine", "已给现有任务补 " + cnt + " 个自定义 tracker"));
        });
    }

    /** 网络模式、限速、并发数；默认「只走 tracker」，不主动开 DHT 做公网节点 */
    /** 从订阅文本里挑出 tracker（每行一个或任意位置出现都行，兼容 JSON 里带引号的写法） */
    public static java.util.List<String> extractTrackers(String text) {
        java.util.List<String> out = new java.util.ArrayList<>();
        if (text == null) return out;
        java.util.regex.Matcher m = java.util.regex.Pattern
                .compile("(?i)(udp|https?|wss)://[^\\s\"'<>,]+").matcher(text);
        while (m.find()) {
            String u = m.group().trim();
            if (u.length() > 12 && (u.contains("/announce") || u.matches("(?i).*:[0-9]{2,5}.*"))) {
                if (!out.contains(u)) out.add(u);
            }
        }
        return out;
    }

    /** 拉一个纯文本/JSON 订阅地址 */
    public static String fetchText(String url, int timeoutMs) throws Exception {
        java.net.HttpURLConnection c = (java.net.HttpURLConnection) new java.net.URL(url).openConnection();
        c.setConnectTimeout(timeoutMs);
        c.setReadTimeout(timeoutMs);
        c.setInstanceFollowRedirects(true);
        c.setRequestProperty("User-Agent", "MagPlayer tracker-sub");
        try {
            int code = c.getResponseCode();
            if (code < 200 || code >= 300) throw new java.io.IOException("HTTP " + code);
            java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
            java.io.InputStream in = c.getInputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) {
                bo.write(buf, 0, n);
                if (bo.size() > 2_000_000) break;   // 订阅文件不会这么大，防呆
            }
            in.close();
            return bo.toString("UTF-8");
        } finally {
            c.disconnect();
        }
    }

    /** 拉取订阅里的 tracker，合并进 bt_trackers；manual 时返回本次新增数量 */
    public static int refreshTrackersFromSubs(Context c, boolean manual) {
        android.content.SharedPreferences sp = Sync.prefs(c);
        String subsRaw = sp.getString("tracker_subs", "").trim();
        if (subsRaw.isEmpty()) return 0;
        java.util.List<String> fresh = new java.util.ArrayList<>();
        for (String u : subsRaw.split("[\\n,，\\s]+")) {
            if (u == null || u.trim().isEmpty()) continue;
            try {
                fresh.addAll(extractTrackers(fetchText(u.trim(), 12000)));
            } catch (Throwable e) {
                Log.w("Engine", "订阅地址拉取失败：" + u + " -> " + e);
            }
        }
        if (fresh.isEmpty()) return 0;
        java.util.LinkedHashSet<String> all = new java.util.LinkedHashSet<>(customTrackers(c));
        int before = all.size();
        all.addAll(fresh);
        sp.edit().putString("bt_trackers", TextUtils.join("\n", all))
                .putLong("tracker_sub_last", System.currentTimeMillis()).apply();
        int added = all.size() - before;
        Log.i("Engine", "订阅更新 tracker：新增 " + added + " 个，共 " + all.size() + " 个");
        return added;
    }

    private void applyNetworkSettings(SessionManager s, com.frostwire.jlibtorrent.SettingsPack pack) {
        try {
            android.content.SharedPreferences sp = Sync.prefs(app);
            String mode = sp.getString("bt_net", "lan");
            int maxActive = Math.max(1, sp.getInt("bt_max_active", 3));
            int dlKb = Math.max(0, sp.getInt("bt_dl_limit", 0));
            int ulKb = Math.max(0, sp.getInt("bt_ul_limit", 0));
            // 公开：公网监听 + DHT；常规：只回环监听（不让别人连进来做种），但保留 DHT 用来找元数据；
            // 被动：不回环以外监听、也不开 DHT，只靠磁力里自带的 tracker
            // 2.x 只认 "地址:端口" 显式格式，之前 127.0.0.1:6881 会被解析成 0.0.0.0:0
            // 走 SessionManager 的 listenInterfaces，settings_pack 的同名设置在这里不生效
            // libtorrent 2.x 默认开启 DHT，不再有 enableDht；被动模式改由 listenInterfaces 收敛
            pack.setDhtBootstrapNodes("public".equals(mode) || "lan".equals(mode)
                    ? "router.bittorrent.com:6881,router.utorrent.com:6881,dht.transmissionbt.com:6881"
                    : "");
            pack.activeLimit(maxActive);
            pack.activeDownloads(maxActive);
            pack.activeSeeds(maxActive);
            pack.activeChecking(Math.max(1, maxActive));
            pack.downloadRateLimit(dlKb * 1024);
            pack.uploadRateLimit(ulKb * 1024);
            s.applySettings(pack);
            s.downloadRateLimit(dlKb * 1024);
            s.uploadRateLimit(ulKb * 1024);
            Log.i(TAG, "BT 网络模式=" + mode + " 并发=" + maxActive
                    + " 下行=" + (dlKb == 0 ? "不限" : dlKb + "KB/s")
                    + " 上行=" + (ulKb == 0 ? "不限" : ulKb + "KB/s"));
        } catch (Throwable e) {
            Log.w(TAG, "应用网络设置失败 " + e);
        }
    }

    private void startSession() {
        if (sm != null) return;
        try {
            SessionManager s = new SessionManager();
            // 先把配置塞进 SessionParams 再启动，避免默认设置先 listen 一次（0.0.0.0:0 的报错噪声）
            com.frostwire.jlibtorrent.SettingsPack pack = new com.frostwire.jlibtorrent.SettingsPack();
            applyNetworkSettings(s, pack);
            s.start(new com.frostwire.jlibtorrent.SessionParams(pack));
            try {
                s.listenInterfaces("0.0.0.0:6881");
                Log.i("Engine", "监听端口=" + s.listenPort() + " 接口=" + s.listenInterfaces());
            } catch (Throwable e) {
                Log.w("Engine", "设置监听接口失败", e);
            }
            sm = s;
            synchronized (tasks) {
                for (Task t : tasks) attach(t);
            }
            // 会话起来后把所有 tracker（内置 + 自定义 + 订阅）补进已有任务：
            // 老任务多半只带了加任务时的几个 tracker，补上以后能多找到些做种的人
            applyTrackersToAll();
        } catch (Throwable e) {
            Log.e(TAG, "会话启动失败", e);
        }
    }

    public void ensureStarted() {
        if (sm == null) jobs.offer(this::startSession);
    }

    private void attach(Task t) {
        if (sm == null || t == null) return;
        try {
            TorrentHandle th = t.hash != null && !TextUtils.isEmpty(t.hash)
                    ? sm.find(new Sha1Hash(t.hash)) : null;
            if (th != null && th.isValid()) return;
            boolean haveMetaFile = !TextUtils.isEmpty(t.torrent) && new File(t.torrent).exists();
            if (haveMetaFile) {
                File tf = new File(t.torrent);
                TorrentInfo ti = new TorrentInfo(tf);
                if (TextUtils.isEmpty(t.hash)) t.hash = ti.infoHashV1().toHex();
                sm.download(ti, root);
            } else if (!TextUtils.isEmpty(t.magnet)) {
                sm.download(withTrackers(magnetWithCustom(t.magnet)), root, com.frostwire.jlibtorrent.TorrentFlags.AUTO_MANAGED);
            } else if (!TextUtils.isEmpty(t.torrent)) {
                File tf = new File(t.torrent);
                if (!tf.exists()) return;
                TorrentInfo ti = new TorrentInfo(tf);
                if (TextUtils.isEmpty(t.hash)) t.hash = ti.infoHashV1().toHex();
                sm.download(ti, root);
            } else {
                return;
            }
            // 边下边播依赖顺序下载；刚加的句柄可能还查不到，交给每秒快照兜底
            TorrentHandle h1 = TextUtils.isEmpty(t.hash) ? null : sm.find(new Sha1Hash(t.hash));
            if (h1 != null && h1.isValid()) enableSequential(h1, keyOf(t));
            if (t.paused) {
                TorrentHandle h2 = TextUtils.isEmpty(t.hash) ? null : sm.find(new Sha1Hash(t.hash));
                if (h2 != null && h2.isValid()) h2.pause();
            }
        } catch (Throwable e) {
            Log.w(TAG, "attach fail " + e);
        }
    }

    /**
     * 元数据到手后立刻存成 files/torrents/<hash>.torrent。
     * 磁力任务原本只存 magnet 链接，冷启动就得重新找 peer 抓元数据（用户会看到「进度掉回 0%」
     * 或者一直停在「获取元数据」），存一份种子文件之后重启就直接恢复。
     */
    private void persistMetadata(Task t, TorrentHandle th) {
        if (t == null || th == null) return;
        if (!TextUtils.isEmpty(t.torrent) && new File(t.torrent).exists()) return;
        try {
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return;
            File dir = new File(app.getFilesDir(), "torrents");
            if (!dir.exists()) dir.mkdirs();
            String h = ti.infoHashV1().toHex();
            File tf = new File(dir, h + ".torrent");
            if (!tf.exists()) {
                java.io.FileOutputStream fo = new java.io.FileOutputStream(tf);
                fo.write(ti.bencode());
                fo.close();
            }
            t.torrent = tf.getAbsolutePath();
            if (TextUtils.isEmpty(t.hash)) t.hash = h;
            saveTasks();
            Log.i(TAG, "已保存种子信息：" + tf.getName());
        } catch (Throwable e) {
            Log.d(TAG, "保存种子信息失败：" + e);
        }
    }

    /** 导入 .torrent 文件（网页下载下来的种子） */
    public void addTorrent(byte[] data, Cb<String> cb) {
        try {
            TorrentInfo ti = new TorrentInfo(data);
            String hash = ti.infoHashV1().toHex();
            if (find(hash) != null) {
                cb.run("这个种子已经在下载列表里了");
                return;
            }
            File dir = new File(app.getFilesDir(), "torrents");
            if (!dir.exists()) dir.mkdirs();
            File tf = new File(dir, hash + ".torrent");
            java.io.FileOutputStream fo = new java.io.FileOutputStream(tf);
            fo.write(data);
            fo.close();

            Task t = new Task();
            t.hash = hash;
            t.name = ti.name();
            t.torrent = tf.getAbsolutePath();
            t.added = System.currentTimeMillis();
            synchronized (tasks) {
                tasks.add(0, t);
            }
            saveTasks();
            jobs.offer(() -> attach(t));
            cb.run(null);
        } catch (Throwable e) {
            cb.run("种子文件解析失败：" + e.getMessage());
        }
    }

    /* ---------------- 快照 ---------------- */

    private void doSnapshot() {
        Map<String, Snap> next = new HashMap<>();
        List<Task> copy;
        synchronized (tasks) {
            copy = new ArrayList<>(tasks);
        }
        for (Task t : copy) {
            Snap s = new Snap();
            try {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th != null && th.isValid()) {
                    com.frostwire.jlibtorrent.TorrentStatus st = th.status();
                    if (st != null) {
                        if (!t.prioApplied) applySavedPriorities(t, th);
                        s.hasMeta = st.hasMetadata();
                        s.progress = st.progress();
                        s.dl = st.downloadRate();
                        s.ul = st.uploadRate();
                        s.peers = st.numPeers();
                        s.done = st.totalDone();
                        s.total = st.total();
                        s.finished = st.isFinished();
                        s.paused = t.paused;
                        s.state = stateText(st);
                        if (!st.hasMetadata()) {
                            s.state = "获取元数据 · 节点 " + s.peers;
                        }
                        if (!seqApplied.contains(keyOf(t))) enableSequential(th, keyOf(t));
                        if (st.hasMetadata()) persistMetadata(t, th);
                        String nm = st.name();
                        if (!TextUtils.isEmpty(nm) && !nm.equals(t.name)) {
                            t.name = nm;
                            saveTasks();
                        }
                    }
                } else {
                    s.state = "连接中";
                }
            } catch (Throwable e) {
                s.state = "异常";
            }
            next.put(keyOf(t), s);
        }
        synchronized (snaps) {
            snaps.clear();
            snaps.putAll(next);
        }
    }

    private static String stateText(com.frostwire.jlibtorrent.TorrentStatus st) {
        if (st.isFinished()) return "已完成";
        if (st.isSeeding()) return "做种中";
        if (!st.hasMetadata()) return "获取元数据";
        com.frostwire.jlibtorrent.TorrentStatus.State s = st.state();
        if (s == null) return "下载中";
        switch (s) {
            case DOWNLOADING_METADATA:
                return "获取元数据";
            case DOWNLOADING:
                return "下载中";
            case FINISHED:
                return "已完成";
            case SEEDING:
                return "做种中";
            case CHECKING_RESUME_DATA:
                return "校验数据";
            case CHECKING_FILES:
                return "校验文件";
            default:
                return "连接中";
        }
    }

    private static String keyOf(Task t) {
        if (t.hash != null) return t.hash;
        return Integer.toHexString(t.magnet.hashCode());
    }

    public Snap snapOf(Task t) {
        synchronized (snaps) {
            Snap s = snaps.get(keyOf(t));
            return s == null ? new Snap() : s;
        }
    }

    public long totalDownRate() {
        long v = 0;
        synchronized (snaps) {
            for (Snap s : snaps.values()) v += s.dl;
        }
        return v;
    }

    /* ---------------- 对外操作 ---------------- */

    public List<Task> tasks() {
        synchronized (tasks) {
            return new ArrayList<>(tasks);
        }
    }

    public Task find(String hash) {
        synchronized (tasks) {
            for (Task t : tasks) if (hash != null && hash.equals(t.hash)) return t;
        }
        return null;
    }

    /** 添加磁力链接，成功回调返回任务；失败返回提示文案 */
    public void add(String uri, Cb<String> err) {
        String u = uri == null ? "" : uri.trim();
        if (TextUtils.isEmpty(u)) {
            err.run("请先粘贴磁力链接");
            return;
        }
        int mi = u.toLowerCase(Locale.ROOT).indexOf("magnet:");
        if (mi > 0) u = u.substring(mi);
        if (!u.toLowerCase(Locale.ROOT).startsWith("magnet:")) {
            err.run("目前只支持 magnet: 磁力链接，或导入 .torrent 种子文件");
            return;
        }
        String hash = hashOf(u);
        if (hash == null) {
            err.run("链接里没找到 info hash，检查一下是否完整");
            return;
        }
        Task dup = find(hash);
        if (dup != null) {
            err.run("这个资源已经在列表里了");
            return;
        }
        Task t = new Task();
        t.magnet = u;
        t.hash = hash;
        t.name = dnOf(u);
        t.added = System.currentTimeMillis();
        synchronized (tasks) {
            tasks.add(0, t);
        }
        saveTasks();
        jobs.offer(() -> attach(t));
        err.run(null);
    }

    public void toggle(Task t) {
        t.paused = !t.paused;
        saveTasks();
        jobs.offer(() -> {
            try {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th == null || !th.isValid()) {
                    attach(t);
                    return;
                }
                if (t.paused) th.pause();
                else th.resume();
            } catch (Throwable e) {
                Log.w(TAG, "toggle fail " + e);
            }
        });
    }

    public void pauseAll() {
        pausedAll = true;
        jobs.offer(() -> {
            for (Task t : tasks()) {
                t.paused = true;
                try {
                    TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                    if (th != null && th.isValid()) th.pause();
                } catch (Throwable ignored) {
                }
            }
            saveTasks();
        });
    }

    public void removeTask(Task t, boolean deleteFiles) {
        synchronized (tasks) {
            tasks.remove(t);
        }
        saveTasks();
        jobs.offer(() -> {
            try {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th != null && th.isValid()) {
                    sm.remove(th);
                }
            } catch (Throwable e) {
                Log.w(TAG, "remove fail " + e);
            }
            if (deleteFiles) {
                String nm = t.name;
                if (!TextUtils.isEmpty(nm)) IoUtil.deleteRecursive(new File(root, nm));
            }
        });
    }

    /** 读取任务内的文件列表（需要已拿到元数据） */
    public void filesOf(Task t, Cb<List<FileRow>> cb) {
        jobs.offer(() -> {
            List<FileRow> out = new ArrayList<>();
            Map<Integer, String> cache = new HashMap<>();
            try {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th != null && th.isValid()) {
                    TorrentInfo ti = th.torrentFile();
                    if (ti != null) {
                        FileStorage fs = ti.files();
                        int n = fs == null ? 0 : fs.numFiles();
                        for (int i = 0; i < n; i++) {
                            FileRow r = new FileRow();
                            r.idx = i;
                            r.path = fs.filePath(i);
                            r.name = fs.fileName(i);
                            r.size = fs.fileSize(i);
                            r.video = isVideo(r.path);
                            out.add(r);
                            cache.put(i, r.path);
                        }
                    }
                }
            } catch (Throwable e) {
                Log.w(TAG, "files fail " + e);
            }
            synchronized (pathCache) {
                if (!cache.isEmpty()) pathCache.put(keyOf(t), cache);
            }
            ui.post(() -> cb.run(out));
        });
    }

    /** 设置页改完网络参数后重新下发一遍（不用重启会话） */
    public void reloadNetwork() {
        jobs.offer(() -> {
            try {
                if (sm != null) {
                    com.frostwire.jlibtorrent.SettingsPack p2 = sm.settings();
                    applyNetworkSettings(sm, p2 == null ? new com.frostwire.jlibtorrent.SettingsPack() : p2);
                }
            } catch (Throwable e) {
                Log.w(TAG, "网络设置重载失败 " + e);
            }
        });
    }

    /** 当前集之后的下一个视频文件（没有就回 null） */
    public void nextVideo(Task t, int curIdx, Cb<FileRow> cb) {
        filesOf(t, list -> {
            FileRow best = null;
            for (FileRow r : list) {
                if (!r.video) continue;
                if (r.idx <= curIdx) continue;
                if (best == null || r.idx < best.idx) best = r;
            }
            cb.run(best);
        });
    }

    /** 播放时把该文件的下载优先级提到最高，边下边播更顺 */
    public void boostFile(Task t, int idx) {
        jobs.offer(() -> {
            try {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                int n = ti.numFiles();
                Priority[] ps = new Priority[n];
                for (int i = 0; i < n; i++) ps[i] = Priority.IGNORE;
                if (idx >= 0 && idx < n) ps[idx] = Priority.SEVEN;
                th.prioritizeFiles(ps);
                // 记住这次选择：重启后照旧「只下这一集」，不把整包都拖下来
                t.filePrio = new int[n];
                for (int i = 0; i < n; i++) t.filePrio[i] = ps[i].swig();
                t.prioApplied = true;
                saveTasks();
            } catch (Throwable e) {
                Log.w(TAG, "boost fail " + e);
            }
        });
    }

    /**
     * 顺序下载开关：1.2.0.18 这版 jar 里没有 setSequentialDownload，所以这里只是碰运气；
     * 真正的「按播放位置优先下载」由 focusPlaybackWindow 用分片 deadline 实现。
     */
    private void enableSequential(TorrentHandle th, String key) {
        try {
            // jlibtorrent 只有 setFlags(TorrentFlags.SEQUENTIAL_DOWNLOAD)，没有 setSequentialDownload；
            // 顺序下载是「播放位置之前设 0 + 之后设 7」能立刻生效的前提（否则优先级只决定要不要，不决定顺序）。
            if (!th.hasFlag(TorrentFlags.SEQUENTIAL_DOWNLOAD)) {
                th.setFlags(TorrentFlags.SEQUENTIAL_DOWNLOAD);
            }
        } catch (Throwable e) {
            Log.i(TAG, "顺序下载开关不可用，改用分片 deadline 做窗口优先：" + e);
        } finally {
            // 不管成没成，只尝试一次，别每秒都碰
            if (key != null) seqApplied.add(key);
        }
    }

    /**
     * 边下边播的「窗口优先」：把 [fromByte, toByte] 覆盖到的分片按由近到远设上 deadline，
     * 播放位置附近的数据先到，拖进度条也能很快接上。
     * 这样即使没有 setSequentialDownload，也等价于「只顺序下当前这一段」。
     */
    public void focusPlaybackWindow(Task t, int idx, long fromByte, long toByte) {
        jobs.offer(() -> {
            try {
                if (sm == null || t == null || TextUtils.isEmpty(t.hash)) return;
                TorrentHandle th = sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                FileStorage fs = ti.files();
                if (idx < 0 || idx >= fs.numFiles()) return;
                int pieceLen = fs.pieceLength();
                int nPieces = fs.numPieces();
                if (pieceLen <= 0 || nPieces <= 0) return;
                long fileOff = fs.fileOffset(idx);
                long fileSize = fs.fileSize(idx);
                if (fileSize <= 0) return;
                long lo = Math.max(0, Math.min(fileSize - 1, fromByte));
                long hi = Math.max(lo, Math.min(fileSize - 1, toByte));
                int p0 = (int) Math.max(0, (fileOff + lo) / pieceLen);
                int p1 = (int) Math.min(nPieces - 1, (fileOff + hi) / pieceLen);
                if (p0 == lastWinStart && p1 == lastWinEnd) return;
                int oldStart = lastWinStart;
                int oldEnd = lastWinEnd;
                lastWinStart = p0;
                lastWinEnd = p1;
                // 滑出窗口的旧分片撤掉 deadline，别再占着带宽；新窗口内由近到远排 deadline
                if (oldStart >= 0 && oldEnd >= oldStart) {
                    for (int q = oldStart; q <= oldEnd; q++) {
                        if (q < p0 || q > p1) {
                            try {
                                th.resetPieceDeadline(q);
                            } catch (Throwable ignored) {
                            }
                        }
                    }
                }
                int d = 0;
                for (int p = p0; p <= p1; p++) {
                    th.setPieceDeadline(p, d);
                    d += 40;
                }
            } catch (Throwable e) {
                Log.d(TAG, "窗口优先下载不可用：" + e);
            }
        });
    }

    /**
     * 按「流服务正在往播放器送哪一段」定优先级。播放器一上来只读几十字节 ftyp、再跳到末尾读
     * moov，这段时间 getDuration() 还是 0，focusPlaybackWindow 完全用不上；如果下载器此刻按
     * 自己的顺序下别处，播放器就卡在一个还没到的分片上黑屏/卡进度条。
     * 由 StreamServer 每读一块/每次等片时上报读指针，这里把紧接着的一段设为最紧急。
     *
     * @param pos       该文件内的读位置（字节）
     * @param aheadBytes 往后优先多少字节（一般十来 MB 足够，ExoPlayer 缓冲 60s）
     */
    /** 把该文件还没下到的分片按「段」记一行日志：拖动卡在哪儿、头是不是齐的都看得见 */
    public void logHoles(Task t, int idx) {
        if (t == null || TextUtils.isEmpty(t.hash) || sm == null) return;
        jobs.offer(() -> {
            try {
                TorrentHandle th = sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                FileStorage fs = ti.files();
                if (idx < 0 || idx >= fs.numFiles()) return;
                int pieceLen = fs.pieceLength();
                int nPieces = fs.numPieces();
                long fileOff = fs.fileOffset(idx);
                long fileSize = fs.fileSize(idx);
                if (pieceLen <= 0 || fileSize <= 0) return;
                int pFirst = (int) Math.max(0, fileOff / pieceLen);
                int pLast = (int) Math.min(nPieces - 1, (fileOff + fileSize - 1) / pieceLen);
                StringBuilder sb = new StringBuilder();
                int holes = 0, runStart = -1;
                for (int p = pFirst; p <= pLast; p++) {
                    boolean have = th.havePiece(p);
                    if (!have) {
                        if (runStart < 0) runStart = p;
                        holes++;
                    } else if (runStart >= 0) {
                        sb.append(runStart).append('-').append(p - 1).append(' ');
                        runStart = -1;
                    }
                }
                if (runStart >= 0) sb.append(runStart).append('-').append(pLast).append(' ');
                long bytes = holes * (long) pieceLen;
                Diag.i(TAG, "缺片 " + holes + " 片 / " + (pLast - pFirst + 1)
                        + " 共约 " + (bytes / 1048576) + "MB：" + sb);
            } catch (Throwable e) {
                Diag.i(TAG, "缺片统计失败：" + e);
            }
        });
    }

    public void prioritizeRead(Task t, int idx, long pos, long aheadBytes) {
        if (t == null || TextUtils.isEmpty(t.hash) || sm == null) return;
        long now = System.currentTimeMillis();
        if (now - readPriLastMs < 600) return;   // 每个分片 8 次调用都来一遍会淹了 jobs 队列
        readPriLastMs = now;
        final String key = keyOf(t) + "#" + idx;
        final long ahead = Math.max(2L << 20, aheadBytes);
        jobs.offer(() -> {
            try {
                TorrentHandle th = sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                FileStorage fs = ti.files();
                if (idx < 0 || idx >= fs.numFiles()) return;
                int pieceLen = fs.pieceLength();
                int nPieces = fs.numPieces();
                if (pieceLen <= 0 || nPieces <= 0) return;
                long fileOff = fs.fileOffset(idx);
                long fileSize = fs.fileSize(idx);
                if (fileSize <= 0) return;
                long at = Math.max(0, Math.min(fileSize - 1, pos));
                int p0 = (int) Math.max(0, (fileOff + at) / pieceLen);
                int p1 = (int) Math.min(nPieces - 1, (fileOff + at + ahead) / pieceLen);
                if (key.equals(readWinKey) && p0 == readWinP0 && p1 == readWinP1) {
                    // 窗口没变就隔几秒重设一次，防止被别的窗口（索引优先/预取窗口）撤掉
                    if (now - lastReadSetMs < 3000) return;
                }
                int oldP0 = readWinP0, oldP1 = readWinP1;
                readWinKey = key;
                readWinP0 = p0;
                readWinP1 = p1;
                lastReadSetMs = now;
                if (oldP0 >= 0 && oldP1 >= oldP0) {
                    for (int q = oldP0; q <= oldP1; q++) {
                        if ((q < p0 || q > p1) && q >= 0 && q < nPieces) {
                            try { th.resetPieceDeadline(q); } catch (Throwable ignored) {}
                        }
                    }
                }
                // 只靠 deadline 不够：实测顺序推进只有 60KB/s，带宽被撒在几十个分片上。
                // 打开顺序下载，再把「播放位置之前」的分片设成不要、之后的设成要，
                // 顺序游标就会从播放位置往后下——拖到哪儿就从哪儿开始。
                try {
                    if (!th.hasFlag(TorrentFlags.SEQUENTIAL_DOWNLOAD)) {
                        th.setFlags(TorrentFlags.SEQUENTIAL_DOWNLOAD);
                    }
                } catch (Throwable ignored) {}
                int pFirst = (int) Math.max(0, fileOff / pieceLen);
                int pLast = (int) Math.min(nPieces - 1, (fileOff + fileSize - 1) / pieceLen);
                int cut = Math.max(pFirst, p0 - 1);
                // 只要播放窗口这一段：别处一律「不要」。实测只设 deadline / 只把前面设 0，
                // 分片选择器照样去抓几百片以外的「稀有片」，读指针这点永远轮不上；
                // 把想要的集合收到窗口内，它就没得挑，顺序下载再保证窗口内按序到达。
                int winLast = Math.min(pLast, p1 + 8);
                // 窗口内已经全部下好（快下完、或者用户按了暂停）：把 wanted 放到整段文件，
                // 让下载器从播放位置往后顺延，别让「只看窗口」把后台下载掐死
                try {
                    boolean winDone = true;
                    for (int q = p0; q <= p1 && q <= pLast; q++) {
                        if (!th.havePiece(q)) {
                            winDone = false;
                            break;
                        }
                    }
                    if (winDone) winLast = pLast;
                } catch (Throwable ignored) {
                }
                boolean cutChanged = cut != readCut || winLast != readWinLast;
                readCut = cut;
                readWinLast = winLast;
                if (cutChanged || now - lastPrioSetMs > 3000) {
                    lastPrioSetMs = now;
                    Priority[] pps = new Priority[nPieces];
                    for (int q = 0; q < nPieces; q++) {
                        pps[q] = (q >= cut && q <= winLast) ? Priority.SEVEN : Priority.IGNORE;
                    }
                    th.prioritizePieces(pps);
                    if (System.currentTimeMillis() - lastPriLogMs > 10000) {
                        lastPriLogMs = System.currentTimeMillis();
                        Priority got = Priority.IGNORE;
                        try { got = th.piecePriorities()[p0]; } catch (Throwable ignored) {}
                        TorrentStatus st = null;
                        try { st = th.status(); } catch (Throwable ignored) {}
                        Diag.i(TAG, "读指针优先 顺序=" + th.hasFlag(TorrentFlags.SEQUENTIAL_DOWNLOAD)
                                + " cut=" + cut + " p0=" + p0 + " p1=" + p1
                                + " 该片优先级=" + got + " 已下=" + th.havePiece(p0)
                                + " 有该片peer=" + (th.pieceAvailability()[p0])
                                + (st == null ? "" : " peers=" + st.numPeers() + "/" + st.numSeeds()
                                + " dl=" + st.downloadRate() + " st=" + st.state()));
                    }
                }
                int d = 0;
                for (int p = p0; p <= p1; p++) {
                    th.setPieceDeadline(p, d);
                    d += 10;
                }
            } catch (Throwable e) {
                Diag.i(TAG, "读指针优先下载不可用：" + e);
            }
        });
    }

    /**
     * 文件头尾优先：MP4/MOV 的 moov 索引经常放在文件末尾，边下边播时如果只优先播放窗口，
     * 播放器拿不到 moov 就永远解析不出时长（表现就是黑屏、没有进度条、也不报错）。
     * 起播时把文件头几 MB 和末尾几 MB 也提到最高优先级，索引到了就能正常出画面。
     */
    public void boostFileEdges(Task t, int idx, long headBytes, long tailBytes) {
        jobs.offer(() -> {
            try {
                if (sm == null || t == null || TextUtils.isEmpty(t.hash)) return;
                TorrentHandle th = sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                FileStorage fs = ti.files();
                if (idx < 0 || idx >= fs.numFiles()) return;
                int pieceLen = fs.pieceLength();
                int nPieces = fs.numPieces();
                if (pieceLen <= 0 || nPieces <= 0) return;
                long fileOff = fs.fileOffset(idx);
                long fileSize = fs.fileSize(idx);
                if (fileSize <= 0) return;
                int d = 0;
                int h0 = (int) Math.max(0, fileOff / pieceLen);
                int h1 = (int) Math.min(nPieces - 1, (fileOff + Math.min(headBytes, fileSize)) / pieceLen);
                for (int p = h0; p <= h1; p++) {
                    th.setPieceDeadline(p, d);
                    d += 20;
                }
                d = 0;
                int t0 = (int) Math.max(0, (fileOff + Math.max(0, fileSize - tailBytes)) / pieceLen);
                int t1 = (int) Math.min(nPieces - 1, (fileOff + fileSize - 1) / pieceLen);
                for (int p = t1; p >= t0; p--) {   // 越靠末尾的索引越先要
                    th.setPieceDeadline(p, d);
                    d += 20;
                }
            } catch (Throwable e) {
                Log.d(TAG, "文件头尾优先不可用：" + e);
            }
        });
    }

    // ---------------- 索引就绪探测：能不能开始播 ----------------

    /** 播放前对容器做的探测结果（MP4 要 moov、MKV/TS 不需要） */
    public static class IndexInfo {
        public static final int WAIT_HEAD = 0;  // 文件头还没下到，判断不了
        public static final int HEAD = 1;       // 索引在头（faststart mp4），随时能播
        public static final int TAIL = 2;       // 索引在尾（普通 mp4），要等尾部
        public static final int NO_NEED = 3;    // mkv/ts/avi，不需要索引
        public static final int UNKNOWN = 4;

        public int kind = UNKNOWN;
        public boolean ready;
        public float progress;
        public long needFrom = -1, needTo = -1;   // 索引区（相对文件开头）
        public String container = "";

        public boolean canPlay() {
            return ready;
        }

        public String label() {
            switch (kind) {
                case HEAD:
                    return ready ? "索引在文件头，可边下边播"
                            : "开头数据还没下到（索引已就绪）";
                case TAIL:
                    return ready ? "索引已就绪，可边下边播"
                            : "正在下载索引 " + Math.round(progress * 100) + "%";
                case NO_NEED:
                    return container.isEmpty() ? "无需索引，可直接播" : container + " 无需索引，可直接播";
                case WAIT_HEAD:
                    return "正在下载文件头…";
                default:
                    return "";
            }
        }
    }

    private final java.util.Map<String, IndexInfo> indexCache = new java.util.HashMap<>();

    /**
     * 判断「现在点播放能不能直接出画面」。
     * 只看文件头 64KB（已经下到的部分），根据 box 判断 moov 在头还是在尾；
     * mkv/ts/avi 直接放行。结果按任务+文件缓存，进度每次都重算。
     */
    public IndexInfo indexInfo(Task t, int idx) {
        try {
            if (sm == null || t == null || TextUtils.isEmpty(t.hash)) return null;
            TorrentHandle th = sm.find(new Sha1Hash(t.hash));
            if (th == null || !th.isValid()) return null;
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return null;
            FileStorage fs = ti.files();
            if (idx < 0 || idx >= fs.numFiles()) return null;
            int pieceLen = fs.pieceLength();
            int nPieces = fs.numPieces();
            long fileOff = fs.fileOffset(idx);
            long fileSize = fs.fileSize(idx);
            if (pieceLen <= 0 || fileSize <= 0) return null;
            String key = t.hash + "#" + idx;
            IndexInfo info;
            synchronized (indexCache) {
                info = indexCache.get(key);
            }
            if (info == null || info.kind == IndexInfo.WAIT_HEAD) {
                info = probeIndex(th, fs, idx, pieceLen, fileOff, fileSize);
                synchronized (indexCache) {
                    indexCache.put(key, info);
                }
            }
            if (info.kind == IndexInfo.TAIL) {
                int p0 = (int) ((fileOff + Math.max(0, info.needFrom)) / pieceLen);
                int p1 = (int) Math.min(nPieces - 1, (fileOff + Math.min(fileSize, info.needTo) - 1) / pieceLen);
                int total = 0, have = 0;
                for (int p = Math.max(0, p0); p <= p1; p++) {
                    total++;
                    if (th.havePiece(p)) have++;
                }
                info.progress = total <= 0 ? 0 : (float) have / total;
                info.ready = total > 0 && have >= total;
            }
            return info;
        } catch (Throwable e) {
            Log.d(TAG, "索引探测失败：" + e);
            return null;
        }
    }

    /** 后台线程探测，回调在主线程（FilesActivity 轮询用） */
    public void indexInfoAsync(Task t, int idx, java.util.function.Consumer<IndexInfo> cb) {
        jobs.offer(() -> {
            IndexInfo info = indexInfo(t, idx);
            if (cb != null) ui.post(() -> cb.accept(info));
        });
    }

    /** 只在索引区上设 deadline（mp4 的 moov 通常几百 KB，不用傻等末尾 4MB） */
    public void boostIndex(Task t, int idx) {
        if (t == null || TextUtils.isEmpty(t.hash)) return;
        jobs.offer(() -> {
            try {
                // 探测也放到后台：读写磁盘 + jlibtorrent 调用都不能占界面线程
                IndexInfo info = indexInfo(t, idx);
                if (info == null || info.kind != IndexInfo.TAIL || info.ready) return;
                long from = info.needFrom, to = info.needTo;
                TorrentHandle th = sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                FileStorage fs = ti.files();
                int pieceLen = fs.pieceLength();
                long fileOff = fs.fileOffset(idx);
                int p0 = (int) Math.max(0, (fileOff + Math.max(0, from)) / pieceLen);
                int p1 = (int) Math.min(fs.numPieces() - 1, (fileOff + to - 1) / pieceLen);
                int d = 0;
                for (int p = p1; p >= p0; p--) {
                    th.setPieceDeadline(p, d);
                    d += 20;
                }
                Log.i(TAG, "索引优先：分片 " + p0 + "-" + p1);
            } catch (Throwable e) {
                Log.d(TAG, "索引优先不可用：" + e);
            }
        });
    }

    private IndexInfo probeIndex(TorrentHandle th, FileStorage fs, int idx, int pieceLen,
                                 long fileOff, long fileSize) {
        IndexInfo info = new IndexInfo();
        long headBytes = Math.min(64 * 1024, fileSize);
        int h0 = (int) (fileOff / pieceLen);
        int h1 = (int) ((fileOff + headBytes - 1) / pieceLen);
        for (int p = h0; p <= h1; p++) {
            if (!th.havePiece(p)) {
                info.kind = IndexInfo.WAIT_HEAD;
                return info;
            }
        }
        byte[] head = new byte[(int) headBytes];
        int n = 0;
        try (java.io.RandomAccessFile raf = new java.io.RandomAccessFile(new File(root, fs.filePath(idx)), "r")) {
            while (n < head.length) {
                int r = raf.read(head, n, head.length - n);
                if (r <= 0) break;
                n += r;
            }
        } catch (Throwable e) {
            info.kind = IndexInfo.UNKNOWN;
            info.ready = true;
            return info;
        }

        if (n >= 12 && head[0] == 'R' && head[1] == 'I' && head[2] == 'F' && head[3] == 'F') {
            info.kind = IndexInfo.NO_NEED;
            info.container = "AVI";
            info.ready = true;
            return info;
        }
        if (n >= 4 && (head[0] & 0xFF) == 0x1A && (head[1] & 0xFF) == 0x45
                && (head[2] & 0xFF) == 0xDF && (head[3] & 0xFF) == 0xA3) {
            info.kind = IndexInfo.NO_NEED;
            info.container = "MKV";
            info.ready = true;
            return info;
        }
        if (n >= 1 && (head[0] & 0xFF) == 0x47 && fileSize > 188 * 10) {
            info.kind = IndexInfo.NO_NEED;
            info.container = "TS";
            info.ready = true;
            return info;
        }

        boolean mp4 = false;
        for (int i = 4; i + 4 <= Math.min(n, 4096); i++) {
            if (head[i] == 'f' && head[i + 1] == 't' && head[i + 2] == 'y' && head[i + 3] == 'p') {
                mp4 = true;
                break;
            }
        }
        if (mp4) {
            long off = 0;
            while (off + 8 <= n) {
                long size = readBE(head, (int) off, 4);
                String type = new String(head, (int) off + 4, 4, java.nio.charset.StandardCharsets.US_ASCII);
                long real = size;
                if (size == 1 && off + 16 <= n) real = readBE(head, (int) off + 8, 8);
                else if (size == 0) real = fileSize - off;
                if ("moov".equals(type)) {
                    info.kind = IndexInfo.HEAD;
                    info.container = "MP4";
                    // 有 moov 只说明索引能读；起播还要文件开头连续几片，
                    // 没下到照样黑屏（以前这里一律标"可边下边播"，点了才发现没数据）
                    int first = (int) (fileOff / pieceLen);
                    int need = Math.min(8, Math.max(1, fs.numPieces() - first));
                    boolean ok = true;
                    for (int q = first; q < first + need; q++) {
                        if (!th.havePiece(q)) {
                            ok = false;
                            break;
                        }
                    }
                    info.ready = ok;
                    info.progress = ok ? 1f : 0f;
                    return info;
                }
                if ("mdat".equals(type)) {
                    info.kind = IndexInfo.TAIL;
                    info.container = "MP4";
                    long start = off + real;
                    if (real <= 0 || start <= off) start = Math.max(0, fileSize - (8L << 20));
                    info.needFrom = start;
                    info.needTo = fileSize;
                    return info;
                }
                if (real < 8) break;
                off += real;
                if (off > headBytes) break;
            }
            info.kind = IndexInfo.TAIL;
            info.container = "MP4";
            info.needFrom = Math.max(0, fileSize - (8L << 20));
            info.needTo = fileSize;
            return info;
        }
        info.kind = IndexInfo.UNKNOWN;
        info.ready = true;   // 认不出来就放行，让播放器自己试
        return info;
    }

    private static long readBE(byte[] b, int off, int len) {
        long v = 0;
        for (int i = 0; i < len; i++) v = (v << 8) | (b[off + i] & 0xFF);
        return v;
    }

    /**
     * 退出播放页时调用：把播放窗口/索引用的分片 deadline 全部撤掉。
     * 否则这些 deadline 会一直留着，libtorrent 会继续把「播放窗口」当最紧急，
     * 其它分片排不上队，表现就是退出播放后速度掉到 0 或来回抖。
     */
    public void releasePlayback(Task t) {
        lastWinStart = -1;
        lastWinEnd = -1;
        if (t == null || TextUtils.isEmpty(t.hash)) return;
        jobs.offer(() -> {
            try {
                TorrentHandle th = sm.find(new Sha1Hash(t.hash));
                if (th == null || !th.isValid()) return;
                th.clearPieceDeadlines();
                applySavedPriorities(t, th);
                // 播放窗口会把播放位置之前的分片设成“不下载”，人走了就该放手：
                // 把所有分片恢复成普通优先级，后台继续按顺序把整包补齐
                try {
                    int n = th.torrentFile() != null ? th.torrentFile().numPieces() : 0;
                    if (n > 0) {
                        Priority[] all = new Priority[n];
                        for (int i = 0; i < n; i++) all[i] = Priority.SEVEN;
                        th.prioritizePieces(all);
                    }
                } catch (Throwable ignored) {
                }
                readCut = -1;
                readWinLast = -1;
                lastPrioSetMs = 0;
                Diag.i(TAG, "退出播放：撤销播放窗口，整包继续下载");
            } catch (Throwable e) {
                Log.d(TAG, "撤销 deadline 失败：" + e);
            }
        });
    }

    /** 撤销「只下当前集」：所有文件恢复默认优先级，整包一起下 */
    public void restoreAll(Task t) {
        jobs.offer(() -> {
            try {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th == null || !th.isValid()) return;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return;
                int n = ti.numFiles();
                if (n <= 0) return;
                Priority[] ps = new Priority[n];
                for (int i = 0; i < n; i++) ps[i] = Priority.FOUR;
                th.clearPieceDeadlines();
                lastWinStart = -1;
                lastWinEnd = -1;
                th.prioritizeFiles(ps);
                t.filePrio = null;
                t.prioApplied = true;
                saveTasks();
                seqApplied.remove(keyOf(t));
            } catch (Throwable e) {
                Log.w(TAG, "restore fail " + e);
            }
        });
    }

    /** 重启后把上次保存的文件优先级贴回去（只在第一次拿到元数据时做一遍） */
    private void applySavedPriorities(Task t, TorrentHandle th) {
        if (t == null || th == null || t.filePrio == null || t.filePrio.length == 0) return;
        try {
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return;
            int n = ti.numFiles();
            if (n != t.filePrio.length) {
                t.filePrio = null;
                t.prioApplied = true;
                return;
            }
            Priority[] ps = new Priority[n];
            for (int i = 0; i < n; i++) {
                int v = t.filePrio[i];
                ps[i] = v < 0 ? Priority.NORMAL : Priority.fromSwig(v);
            }
            th.prioritizeFiles(ps);
            t.prioApplied = true;
            Log.i(TAG, "恢复文件优先级：" + t.title() + "（" + n + " 个文件）");
        } catch (Throwable e) {
            Log.w(TAG, "恢复优先级失败 " + e);
        }
    }

    /** 是否还有没下完的任务：前台服务只在真的有活时挂着 */
    public boolean hasActiveDownloads() {
        List<Task> copy;
        synchronized (tasks) {
            copy = new ArrayList<>(tasks);
        }
        for (Task t : copy) {
            if (t.paused) continue;
            Snap s = snapOf(t);
            if (!s.finished && s.progress < 0.999f) return true;
        }
        return false;
    }

    /** 本机文件路径：优先用缓存的相对路径，避免在界面线程碰 jlibtorrent 对象 */
    public File localFile(Task t, int idx) {
        try {
            String rel = null;
            synchronized (pathCache) {
                Map<Integer, String> m = pathCache.get(keyOf(t));
                if (m != null) rel = m.get(idx);
            }
            if (rel == null) {
                TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
                if (th == null || !th.isValid()) return null;
                TorrentInfo ti = th.torrentFile();
                if (ti == null) return null;
                rel = ti.files().filePath(idx);
            }
            if (rel == null) return null;
            File f = new File(root, rel);
            if (f.exists()) return f;
            // 单文件种子有时直接落在根目录
            File flat = new File(root, new File(rel).getName());
            return flat.exists() ? flat : f;
        } catch (Throwable e) {
            return null;
        }
    }

    /* ---------------- 边下边播用的几何信息 ---------------- */

    /** 文件在种子里的起点、大小、分片长度：{offset, size, pieceLen} */
    public long[] fileGeom(Task t, int idx) {
        try {
            TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
            if (th == null || !th.isValid()) return null;
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return null;
            FileStorage fs = ti.files();
            if (fs == null || idx < 0 || idx >= fs.numFiles()) return null;
            return new long[]{fs.fileOffset(idx), fs.fileSize(idx), ti.pieceLength()};
        } catch (Throwable e) {
            return null;
        }
    }

    /** 某个文件位置所在的这一片数据是否已经到手 */
    public boolean haveAt(Task t, int idx, long filePos) {
        try {
            TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
            if (th == null || !th.isValid()) return false;
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return false;
            FileStorage fs = ti.files();
            if (fs == null) return false;
            long off = fs.fileOffset(idx);
            long piece = (off + filePos) / ti.pieceLength();
            return th.havePiece((int) piece);
        } catch (Throwable e) {
            return false;
        }
    }

    /**
     * 诊断用：告诉 StreamServer 它等的是哪一片、这一片到底有没有。
     */
    public String pieceState(Task t, int idx, long filePos) {
        try {
            TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
            if (th == null || !th.isValid()) return "no-handle";
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return "no-info";
            FileStorage fs = ti.files();
            long off = fs.fileOffset(idx);
            int pl = ti.pieceLength();
            int p = (int) ((off + filePos) / pl);
            boolean have = p >= 0 && p < ti.numPieces() && th.havePiece(p);
            String extra = "";
            try {
                com.frostwire.jlibtorrent.TorrentStatus st = th.status();
                if (st != null) {
                    extra = " peers=" + st.numPeers() + " dl=" + st.downloadRate() + " st=" + st.state();
                }
            } catch (Throwable ignored) {
            }
            try {
                int[] av = th.pieceAvailability();
                if (av != null && p >= 0 && p < av.length) extra += " avail=" + av[p];
            } catch (Throwable ignored) {
            }
            try {
                java.util.List<com.frostwire.jlibtorrent.PartialPieceInfo> q = th.getDownloadQueue();
                if (q != null) {
                    StringBuilder sb = new StringBuilder(" q=");
                    int n = Math.min(6, q.size());
                    for (int i = 0; i < n; i++) sb.append(i == 0 ? "" : ",").append(q.get(i).pieceIndex());
                    extra += sb + "/" + q.size();
                }
            } catch (Throwable ignored) {
            }
            extra += " win=" + readWinP0 + "-" + readWinP1;
            return "p=" + p + " have=" + have + " pieceLen=" + pl + " fileOff=" + off + extra;
        } catch (Throwable e) {
            return "err:" + e;
        }
    }

    /** 已下载字节数 / 总大小：{done, size} */
    public long[] fileProgress(Task t, int idx) {
        try {
            TorrentHandle th = t.hash != null ? sm.find(new Sha1Hash(t.hash)) : null;
            if (th == null || !th.isValid()) return null;
            TorrentInfo ti = th.torrentFile();
            if (ti == null) return null;
            FileStorage fs = ti.files();
            if (fs == null || idx < 0 || idx >= fs.numFiles()) return null;
            long[] prog = th.fileProgress();
            long done = (prog != null && idx < prog.length) ? prog[idx] : 0;
            return new long[]{done, fs.fileSize(idx)};
        } catch (Throwable e) {
            return null;
        }
    }

    /* ---------------- 工具 ---------------- */

    public static boolean isVideo(String path) {
        if (path == null) return false;
        int i = path.lastIndexOf('.');
        if (i < 0) return false;
        String ext = path.substring(i + 1).toLowerCase(Locale.ROOT);
        for (String v : VIDEO_EXT) if (v.equals(ext)) return true;
        return false;
    }

    public static String dnOf(String magnet) {
        try {
            int i = magnet.indexOf("dn=");
            if (i < 0) return "";
            String rest = magnet.substring(i + 3);
            int amp = rest.indexOf('&');
            if (amp >= 0) rest = rest.substring(0, amp);
            return java.net.URLDecoder.decode(rest, "UTF-8");
        } catch (Throwable e) {
            return "";
        }
    }

    public static String hashOf(String magnet) {
        if (magnet == null) return null;
        Matcher m = BTIH.matcher(magnet);
        if (!m.find()) return null;
        String raw = m.group(1);
        if (raw.length() == 40) return raw.toLowerCase(Locale.ROOT);
        byte[] b = base32(raw);
        if (b == null || b.length != 20) return null;
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format("%02x", x));
        return sb.toString();
    }

    private static byte[] base32(String s) {
        String abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
        int bits = 0;
        int value = 0;
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        for (char c : s.toUpperCase(Locale.ROOT).toCharArray()) {
            int idx = abc.indexOf(c);
            if (idx < 0) return null;
            value = (value << 5) | idx;
            bits += 5;
            if (bits >= 8) {
                out.write((value >>> (bits - 8)) & 0xFF);
                bits -= 8;
            }
        }
        return out.toByteArray();
    }

    public static String sizeText(long b) {
        if (b <= 0) return "0 B";
        String[] u = {"B", "KB", "MB", "GB", "TB"};
        int i = 0;
        double v = b;
        while (v >= 1024 && i < u.length - 1) {
            v /= 1024;
            i++;
        }
        return String.format(Locale.ROOT, i == 0 ? "%.0f %s" : "%.2f %s", v, u[i]);
    }

    public static String rateText(long bps) {
        if (bps <= 0) return "0 KB/s";
        return sizeText(bps) + "/s";
    }
}