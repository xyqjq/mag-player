package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.EditText;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatActivity;
import androidx.recyclerview.widget.LinearLayoutManager;
import androidx.recyclerview.widget.RecyclerView;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;

public class MainActivity extends AppCompatActivity {

    private Engine engine;
    private final List<Task> shown = new ArrayList<>();
    private Adapter adapter;
    private TextView empty, footer, tvClip;
    private EditText input;
    private String sort = "time";
    private boolean clipDialogShowing = false;
    private boolean lastBusy = false;
    private final Handler h = new Handler(Looper.getMainLooper());

    private final ActivityResultLauncher<String[]> torrentPicker =
            registerForActivityResult(new ActivityResultContracts.OpenDocument(), uri -> {
                if (uri != null) importTorrent(uri);
            });

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            refresh();
            h.postDelayed(this, 1000);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        engine = Engine.get(this);

        input = findViewById(R.id.inputMagnet);
        empty = findViewById(R.id.empty);
        footer = findViewById(R.id.footer);
        tvClip = findViewById(R.id.tvClip);

        RecyclerView list = findViewById(R.id.list);
        list.setLayoutManager(new LinearLayoutManager(this));
        adapter = new Adapter();
        list.setAdapter(adapter);

        findViewById(R.id.btnAdd).setOnClickListener(v -> doAdd(input.getText().toString()));
        findViewById(R.id.btnHistory).setOnClickListener(v ->
                startActivity(new Intent(this, HistoryActivity.class)));
        findViewById(R.id.btnSettings).setOnClickListener(v ->
                startActivity(new Intent(this, SettingsActivity.class)));
        findViewById(R.id.btnSites).setOnClickListener(v ->
                startActivity(new Intent(this, SitesActivity.class)));
        findViewById(R.id.btnLibrary).setOnClickListener(v ->
                startActivity(new Intent(this, LibraryActivity.class)));
        findViewById(R.id.btnTorrent).setOnClickListener(v -> {
            try {
                torrentPicker.launch(new String[]{"application/x-bittorrent", "*/*"});
            } catch (Throwable e) {
                toast("打开文件选择器失败：" + e.getMessage());
            }
        });
        findViewById(R.id.btnPauseAll).setOnClickListener(v -> {
            engine.pauseAll();
            toast("已全部暂停");
            refresh();
        });
        findViewById(R.id.sortTime).setOnClickListener(v -> setSort("time"));
        findViewById(R.id.sortName).setOnClickListener(v -> setSort("name"));
        findViewById(R.id.sortProgress).setOnClickListener(v -> setSort("progress"));

        if (Build.VERSION.SDK_INT >= 33) {
            try {
                // 通知（下载进度）+ 视频权限（电影库/直接打开本地文件）一起要
                requestPermissions(new String[]{
                        "android.permission.POST_NOTIFICATIONS",
                        "android.permission.READ_MEDIA_VIDEO",
                        "android.permission.READ_MEDIA_AUDIO"}, 11);
            } catch (Throwable ignoredEx) {
            }
        }

        if (!Sync.prefs(this).getBoolean("tour_done", false)) {
            h.postDelayed(this::showTour, 400);
        }
        Sync.autoSync(this);
        Updater.autoCheck(this);

        // tracker 订阅：默认带一个公共列表地址（用户可以改），启动时若离上次更新超过 20 小时，
        // 后台拉一次（不打扰用户）。磁力里常带的那几个 tracker 多半早死了，订阅能把新列表补上
        android.content.SharedPreferences sp = Sync.prefs(this);
        if (sp.getString("tracker_subs", "").trim().isEmpty()) {
            sp.edit().putString("tracker_subs",
                    "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt").apply();
        }
        if (!sp.getString("tracker_subs", "").trim().isEmpty()
                && System.currentTimeMillis() - sp.getLong("tracker_sub_last", 0) > 20L * 3600 * 1000) {
            new Thread(() -> {
                try {
                    Engine.refreshTrackersFromSubs(MainActivity.this, false);
                } catch (Throwable ignored) {
                }
            }, "tracker-sub-auto").start();
        }
        handleIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIntent(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        engine.ensureStarted();
        refresh();
        h.removeCallbacks(tick);
        h.post(tick);
        h.postDelayed(this::checkClipboard, 600);
    }

    @Override
    protected void onPause() {
        super.onPause();
        h.removeCallbacks(tick);
    }

    /* ---------------- 外部入口：分享 / 打开链接 / 剪贴板 ---------------- */

    private void handleIntent(Intent it) {
        if (it == null) return;
        String action = it.getAction() == null ? "" : it.getAction();
        if (Intent.ACTION_VIEW.equals(action) && it.getData() != null) {
            String s = it.getData().toString();
            if (s.startsWith("magnet:")) {
                confirmAdd(s, "打开磁力链接");
                return;
            }
            String name = it.getData().getLastPathSegment();
            String low = name == null ? "" : name.toLowerCase(Locale.ROOT);
            if (low.endsWith(".srt") || low.endsWith(".vtt")) {
                takeSubtitle(it.getData());
            } else if (low.endsWith(".torrent")) {
                importTorrent(it.getData());
            }
            return;
        }
        if (Intent.ACTION_SEND.equals(action)) {
            Uri stream = it.getParcelableExtra(Intent.EXTRA_STREAM);
            if (stream != null) {
                String name = stream.getLastPathSegment();
                String low = name == null ? "" : name.toLowerCase(Locale.ROOT);
                if (low.endsWith(".srt") || low.endsWith(".vtt")) {
                    takeSubtitle(stream);
                } else if (low.endsWith(".torrent")) {
                    importTorrent(stream);
                }
                return;
            }
            String text = it.getStringExtra(Intent.EXTRA_TEXT);
            if (text != null && text.toLowerCase(Locale.ROOT).contains("magnet:")) {
                confirmAdd(text, "来自分享的磁力链接");
            }
        }
    }

    private void checkClipboard() {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm == null || !cm.hasPrimaryClip()) return;
            ClipData clip = cm.getPrimaryClip();
            if (clip == null || clip.getItemCount() == 0) return;
            CharSequence cs = clip.getItemAt(0).coerceToText(this);
            if (cs == null) return;
            String text = cs.toString().trim();
            if (!text.toLowerCase(Locale.ROOT).contains("magnet:")) {
                setClipHint("");
                return;
            }
            String last = Sync.prefs(this).getString("last_clip", "");
            if (text.equals(last) || clipDialogShowing) {
                setClipHint("剪贴板里已有磁力链接");
                return;
            }
            setClipHint("剪贴板里发现磁力链接");
            confirmAdd(text, "检测到剪贴板里的磁力链接");
        } catch (Throwable ignored) {
        }
    }

    /** 剪贴板提示单独一行显示；空串时整行隐藏，避免挤占按钮宽度 */
    private void setClipHint(String s) {
        tvClip.setText(s);
        tvClip.setVisibility(s == null || s.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void confirmAdd(final String raw, String title) {
        int at = raw.toLowerCase(Locale.ROOT).indexOf("magnet:");
        final String magnet = raw.substring(Math.max(0, at));
        String dn = Engine.dnOf(magnet);
        if (TextUtils.isEmpty(dn)) dn = magnet.length() > 90 ? magnet.substring(0, 90) + "…" : magnet;
        clipDialogShowing = true;
        new AlertDialog.Builder(this)
                .setTitle(title)
                .setMessage("要现在加进下载列表吗？\n\n" + dn)
                .setPositiveButton("一键添加", (d, w) -> {
                    clipDialogShowing = false;
                    Sync.prefs(this).edit().putString("last_clip", raw).apply();
                    input.setText(magnet);
                    doAdd(magnet);
                })
                .setNegativeButton("先放着", (d, w) -> clipDialogShowing = false)
                .setOnCancelListener(d -> clipDialogShowing = false)
                .show();
    }

    private void importTorrent(Uri uri) {
        try {
            InputStream is = getContentResolver().openInputStream(uri);
            if (is == null) {
                toast("读不到这个文件");
                return;
            }
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = is.read(buf)) > 0) bo.write(buf, 0, n);
            is.close();
            engine.addTorrent(bo.toByteArray(), err -> {
                if (err != null) {
                    toast(err);
                    return;
                }
                syncService();
                toast("种子已导入，开始下载");
                refresh();
            });
        } catch (Throwable e) {
            toast("导入失败：" + e.getMessage());
        }
    }

    /** 分享 / 拖进来的字幕先存进应用私有目录，播放时自动挂上 */
    private void takeSubtitle(Uri uri) {
        try {
            InputStream is = getContentResolver().openInputStream(uri);
            if (is == null) {
                toast("读不到这个字幕文件");
                return;
            }
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = is.read(buf)) > 0) bo.write(buf, 0, n);
            is.close();
            String nm = uri.getLastPathSegment();
            if (nm == null || nm.isEmpty()) nm = "shared.srt";
            if (nm.contains("/")) nm = nm.substring(nm.lastIndexOf('/') + 1);
            File dir = new File(getFilesDir(), "subs");
            if (!dir.exists()) dir.mkdirs();
            File out = new File(dir, "pending_" + System.currentTimeMillis() + "_" + nm);
            FileOutputStream fo = new FileOutputStream(out);
            fo.write(bo.toByteArray());
            fo.close();
            Sync.prefs(this).edit()
                    .putString("pending_sub", out.getAbsolutePath())
                    .putString("pending_sub_name", nm)
                    .apply();
            new AlertDialog.Builder(this)
                    .setTitle("字幕已收到")
                    .setMessage("「" + nm + "」已存好。打开任意视频时会自动挂上；\n"
                            + "播放界面里再点「字幕存到影片旁」，就能固定成这部片的字幕。")
                    .setPositiveButton("知道了", null)
                    .setNeutralButton("去播放记录", (d, w) ->
                            startActivity(new Intent(this, HistoryActivity.class)))
                    .show();
        } catch (Throwable e) {
            toast("接收字幕失败：" + e.getMessage());
        }
    }

    /* ---------------- 列表 ---------------- */

    private void setSort(String s) {
        sort = s;
        ((TextView) findViewById(R.id.sortTime)).setTextColor(getColor(s.equals("time") ? R.color.accent : R.color.dim));
        ((TextView) findViewById(R.id.sortName)).setTextColor(getColor(s.equals("name") ? R.color.accent : R.color.dim));
        ((TextView) findViewById(R.id.sortProgress)).setTextColor(getColor(s.equals("progress") ? R.color.accent : R.color.dim));
        refresh();
    }

    private void doAdd(String txt) {
        engine.add(txt, err -> {
            if (err != null) {
                toast(err);
                return;
            }
            input.setText("");
            syncService();
            toast("已添加，正在解析资源信息");
            refresh();
        });
    }

    private void refresh() {
        List<Task> all = engine.tasks();
        List<Task> list = new ArrayList<>(all);
        if ("name".equals(sort)) {
            Collections.sort(list, (a, b) -> a.title().compareToIgnoreCase(b.title()));
        } else if ("progress".equals(sort)) {
            Collections.sort(list, (a, b) -> Float.compare(
                    engine.snapOf(b).progress, engine.snapOf(a).progress));
        } else {
            Collections.sort(list, (a, b) -> Long.compare(b.added, a.added));
        }
        shown.clear();
        shown.addAll(list);
        adapter.notifyDataSetChanged();
        empty.setVisibility(shown.isEmpty() ? View.VISIBLE : View.GONE);
        footer.setText(String.format(Locale.ROOT, "↓ %s   共 %d 个任务",
                Engine.rateText(engine.totalDownRate()), shown.size()));
        syncService();
    }

    /** 有活才挂前台服务，全都暂停/下完就停掉，别留一条「正在下载」的通知 */
    private void syncService() {
        boolean busy = engine.hasActiveDownloads();
        if (busy == lastBusy) return;
        lastBusy = busy;
        if (busy) DownloadService.start(this);
        else DownloadService.stop(this);
    }

    private void showTour() {
        new AlertDialog.Builder(this)
                .setTitle("四步就能看片")
                .setMessage("1. 找片：点「资源站」先收藏几个影视站/字幕站，点开用浏览器进去挑片。\n\n"
                        + "2. 加片：在网站里复制磁力链接，切回本 App 会自动弹「一键添加」；\n"
                        + "   也可以下 .torrent 种子，用「导入种子文件」加进来。\n\n"
                        + "3. 看片：任务卡点「文件」，点视频直接播，正在下载也能边下边播。\n\n"
                        + "4. 字幕：播放界面右上角「字幕 / 设置」——选字幕、自动匹配、调字号位置颜色、微调时间轴；\n"
                        + "   字幕文件也能在浏览器/文件管理器里「分享」到本 App，播放时自动挂上，\n"
                        + "   再点「字幕存到影片旁」就固定成这部片的字幕了。\n\n"
                        + "进度想多端同步：设置里填一个 WebDAV 地址，和 PC 版填同一个文件即可。")
                .setPositiveButton("开始用", (d, w) -> Sync.prefs(this).edit().putBoolean("tour_done", true).apply())
                .setNegativeButton("去设置", (d, w) -> {
                    Sync.prefs(this).edit().putBoolean("tour_done", true).apply();
                    startActivity(new Intent(this, SettingsActivity.class));
                })
                .show();
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    private void askDelete(Task t) {
        new AlertDialog.Builder(this)
                .setTitle("删除任务")
                .setMessage("只删任务，还是连下载的文件一起删掉？")
                .setPositiveButton("连文件一起删", (d, w) -> {
                    engine.removeTask(t, true);
                    refresh();
                })
                .setNeutralButton("只删任务", (d, w) -> {
                    engine.removeTask(t, false);
                    refresh();
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private class Adapter extends RecyclerView.Adapter<Adapter.VH> {

        class VH extends RecyclerView.ViewHolder {
            TextView name, state, toggle, files, delete;
            ProgressBar bar;

            VH(View v) {
                super(v);
                name = v.findViewById(R.id.tName);
                state = v.findViewById(R.id.tState);
                toggle = v.findViewById(R.id.tToggle);
                files = v.findViewById(R.id.tFiles);
                delete = v.findViewById(R.id.tDelete);
                bar = v.findViewById(R.id.tBar);
            }
        }

        @NonNull
        @Override
        public VH onCreateViewHolder(@NonNull ViewGroup parent, int viewType) {
            return new VH(LayoutInflater.from(parent.getContext()).inflate(R.layout.item_task, parent, false));
        }

        @Override
        public void onBindViewHolder(@NonNull VH vh, int pos) {
            Task t = shown.get(pos);
            Engine.Snap s = engine.snapOf(t);
            vh.name.setText(t.title());
            vh.bar.setProgress((int) Math.max(0, Math.min(1000, s.progress * 1000)));
            StringBuilder sb = new StringBuilder();
            sb.append(s.state);
            if (s.progress > 0) sb.append(" · ").append(String.format(Locale.ROOT, "%.1f%%", s.progress * 100));
            if (s.dl > 0) sb.append(" · ↓ ").append(Engine.rateText(s.dl));
            if (s.peers > 0) sb.append(" · ").append(s.peers).append(" 个连接");
            if (s.total > 0) sb.append(" · ").append(Engine.sizeText(s.done)).append("/").append(Engine.sizeText(s.total));
            vh.state.setText(sb.toString());
            vh.toggle.setText(t.paused ? "继续" : "暂停");
            vh.toggle.setOnClickListener(v -> {
                engine.toggle(t);
                refresh();
            });
            vh.files.setOnClickListener(v -> openFiles(t));
            vh.name.setOnClickListener(v -> openFiles(t));
            vh.delete.setOnClickListener(v -> askDelete(t));
        }

        @Override
        public int getItemCount() {
            return shown.size();
        }
    }

    private void openFiles(Task t) {
        Intent i = new Intent(this, FilesActivity.class);
        i.putExtra("hash", t.hash);
        startActivity(i);
    }
}