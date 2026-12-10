package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.os.Bundle;
import android.widget.CheckBox;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.EditText;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

import java.io.File;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import android.text.TextUtils;

import org.json.JSONObject;

/** 设置页：多设备同步（坚果云 / Nextcloud / 自建 WebDAV）+ 下载 + 其他 */
public class SettingsActivity extends AppCompatActivity {

    private EditText inServer, inUser, inPass;
    private Switch swEnable;
    private Switch swSoftVideo;
    private Spinner spBtNet;
    private EditText inMaxActive, inDownLimit, inUpLimit, inTrackers, inTrackerSubs;
    /** 与 Engine 里 bt_net 取值一一对应 */
    private static final String[] NET_MODES = {"public", "lan", "passive"};
    private CheckBox cbHistory, cbFavorites, cbSites;
    private TextView syncState, dir;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);
        inServer = findViewById(R.id.inServer);
        inUser = findViewById(R.id.inUser);
        inPass = findViewById(R.id.inPass);
        swEnable = findViewById(R.id.swEnable);
        swSoftVideo = findViewById(R.id.swSoftVideo);
        swSoftVideo.setChecked(Sync.prefs(this).getBoolean("soft_video", true));
        inMaxActive = findViewById(R.id.inMaxActive);
        inTrackers = findViewById(R.id.inTrackers);
        inTrackers.setText(Sync.prefs(this).getString("bt_trackers", ""));
        findViewById(R.id.btnTrackerFill).setOnClickListener(v -> {
            StringBuilder sb = new StringBuilder();
            for (String tr : Engine.allTrackers(this)) sb.append(tr).append('\n');
            inTrackers.setText(sb.toString().trim());
        });
        inTrackerSubs = findViewById(R.id.inTrackerSubs);
        inTrackerSubs.setText(Sync.prefs(this).getString("tracker_subs", ""));
        findViewById(R.id.btnTrackerSub).setOnClickListener(v -> {
            Sync.prefs(this).edit()
                    .putString("tracker_subs", inTrackerSubs.getText().toString().trim()).apply();
            Toast.makeText(this, "正在从订阅地址拉取…", Toast.LENGTH_SHORT).show();
            new Thread(() -> {
                int added = Engine.refreshTrackersFromSubs(this, true);
                runOnUiThread(() -> {
                    inTrackers.setText(android.text.TextUtils.join("\n", Engine.customTrackers(this)));
                    Engine.get(this).applyCustomTrackersToAll();
                    Toast.makeText(this, added > 0 ? "订阅更新完成，新增 " + added + " 个 tracker"
                            : "没拉到新 tracker（检查地址或网络）", Toast.LENGTH_LONG).show();
                });
            }, "tracker-sub").start();
        });

        findViewById(R.id.btnTrackerSave).setOnClickListener(v -> {
            Sync.prefs(this).edit()
                    .putString("bt_trackers", inTrackers.getText().toString().trim()).apply();
            int n = Engine.customTrackers(this).size();
            Engine.get(this).applyCustomTrackersToAll();
            Toast.makeText(this, n == 0 ? "已清空 tracker，新任务用内置列表"
                    : "已保存 " + n + " 个 tracker，正在补到已有任务", Toast.LENGTH_SHORT).show();
        });

        findViewById(R.id.btnTrackerPaste).setOnClickListener(v -> {
            android.content.ClipboardManager cm = (android.content.ClipboardManager)
                    getSystemService(android.content.Context.CLIPBOARD_SERVICE);
            if (cm == null || !cm.hasPrimaryClip() || cm.getPrimaryClip() == null
                    || cm.getPrimaryClip().getItemCount() == 0) {
                Toast.makeText(this, "剪贴板是空的", Toast.LENGTH_SHORT).show();
                return;
            }
            String txt = String.valueOf(cm.getPrimaryClip().getItemAt(0).coerceToText(this)).trim();
            if (txt.isEmpty()) {
                Toast.makeText(this, "剪贴板里没有文字", Toast.LENGTH_SHORT).show();
                return;
            }
            inTrackers.setText(txt);
        });
        inDownLimit = findViewById(R.id.inDownLimit);
        inUpLimit = findViewById(R.id.inUpLimit);
        spBtNet = findViewById(R.id.spBtNet);
        ArrayAdapter<String> netAdapter = new ArrayAdapter<>(this,
                android.R.layout.simple_spinner_item,
                new String[]{"公开", "常规", "被动"});
        netAdapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spBtNet.setAdapter(netAdapter);
        String mode = Sync.prefs(this).getString("bt_net", "lan");
        for (int i = 0; i < NET_MODES.length; i++) {
            if (NET_MODES[i].equals(mode)) spBtNet.setSelection(i);
        }
        inMaxActive.setText(String.valueOf(Sync.prefs(this).getInt("bt_max_active", 3)));
        inDownLimit.setText(String.valueOf(Sync.prefs(this).getInt("bt_dl_limit", 0)));
        inUpLimit.setText(String.valueOf(Sync.prefs(this).getInt("bt_ul_limit", 0)));
        cbHistory = findViewById(R.id.cbHistory);
        cbFavorites = findViewById(R.id.cbFavorites);
        cbSites = findViewById(R.id.cbSites);
        syncState = findViewById(R.id.syncState);
        dir = findViewById(R.id.tvDir);

        load();
        dir.setText("视频存这里：\n" + Engine.get(this).root.getAbsolutePath()
                + "\n\n手机自带的「文件管理」里能看到这个文件夹，想拷到电脑可以直接复制。");

        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnSave).setOnClickListener(v -> {
            save();
            doSync(null);
        });
        findViewById(R.id.btnSyncAll).setOnClickListener(v -> doSync(null));
        findViewById(R.id.btnSyncHistory).setOnClickListener(v -> doSync("history"));
        findViewById(R.id.btnPauseAll).setOnClickListener(v -> {
            Engine.get(this).pauseAll();
            Toast.makeText(this, "已全部暂停", Toast.LENGTH_SHORT).show();
        });
        findViewById(R.id.btnBgDownload).setOnClickListener(v ->
                new AlertDialog.Builder(this)
                        .setTitle("后台下载")
                        .setMessage("默认已开启：切到别的 App 或锁屏时会用前台服务继续下载。\n\n"
                                + "如果系统仍然杀后台（部分国产 ROM），在系统设置里把「MagPlayer」的电池优化关掉、允许后台运行即可。")
                        .setPositiveButton("知道了", null)
                        .show());
        findViewById(R.id.btnCheckUpdate).setOnClickListener(v -> Updater.check(this, true));

        findViewById(R.id.btnExport).setOnClickListener(v -> exportBackup());
        ((TextView) findViewById(R.id.tvVersion)).setText(
                "MagPlayer 安卓独立版 v" + Updater.version(this) + " · 本机解析磁力，不依赖电脑");
        findViewById(R.id.btnTour).setOnClickListener(v -> {
            Sync.prefs(this).edit().putBoolean("tour_done", false).apply();
            Toast.makeText(this, "回到首页会自动弹出教程", Toast.LENGTH_SHORT).show();
        });
        findViewById(R.id.btnAbout).setOnClickListener(v ->
                new AlertDialog.Builder(this)
                        .setTitle("关于 / 常见问题")
                        .setMessage("这个版本是独立运行：磁力解析和下载都在手机本机完成，不需要电脑开着服务端。\n\n"
                                + "• 加的链接多久出文件？一般 10~60 秒，热门资源更快。\n"
                                + "• 一直 0 个连接？多半是资源太冷门或运营商挡住了 BT，换热门种子试试。\n"
                                + "• 字幕支持 .srt / .vtt；.ass 特效字幕会解析成纯文本，特效无法还原。\n"
                                + "• 播放卡顿/花屏：手机解码器不支持该编码（HEVC 10bit、DTS 音轨常见），换个文件即可。\n"
                                + "• 多设备同步：坚果云要用「应用密码」，不要用登录密码；PC 端填同一个地址和账号即可互通。\n\n"
                                + "免责声明：本 App 只提供 BT / 磁力协议的工具能力，不提供、不存储、不传播任何影视内容。\n"
                                + "你添加的链接来自你自己，下载和观看行为由你负责，请遵守当地法律和版权规定。")
                        .setPositiveButton("知道了", null)
                        .setNeutralButton("崩溃日志", (d, w) -> {
                            String log = CrashLog.read(this);
                            new AlertDialog.Builder(this)
                                    .setTitle("最近一次崩溃")
                                    .setMessage(log == null ? "没有崩溃记录，挺好。" : log)
                                    .setPositiveButton("关闭", null)
                                    .show();
                        })
                        .show());
    }

    private void load() {
        inServer.setText(Sync.prefs(this).getString(Sync.K_URL, Sync.DEFAULT_URL));
        inUser.setText(Sync.prefs(this).getString(Sync.K_USER, ""));
        inPass.setText(Sync.getPassword(this));
        swEnable.setChecked(Sync.enabled(this));
        JSONObject items = items();
        cbHistory.setChecked(items.optBoolean("history", true));
        cbFavorites.setChecked(items.optBoolean("favorites", true));
        cbSites.setChecked(items.optBoolean("sites", true));
        if (Sync.enabled(this) && Sync.configured(this)) {
            syncState.setText("已启用：" + Sync.prefs(this).getString(Sync.K_URL, Sync.DEFAULT_URL));
        } else {
            syncState.setText("还没启用。填好服务器和账号后打开开关，开 App 和手动点同步都会用。");
        }
    }

    private JSONObject items() {
        try {
            return new JSONObject(Sync.prefs(this).getString(Sync.K_ITEMS, "{}"));
        } catch (Throwable e) {
            return new JSONObject();
        }
    }

    private void save() {
        JSONObject items = new JSONObject();
        try {
            items.put("history", cbHistory.isChecked());
            items.put("favorites", cbFavorites.isChecked());
            items.put("sites", cbSites.isChecked());
        } catch (Throwable ignored) {
        }
        Sync.prefs(this).edit()
                .putString(Sync.K_URL, inServer.getText().toString().trim())
                .putString(Sync.K_USER, inUser.getText().toString().trim())
                .putBoolean(Sync.K_ENABLED, swEnable.isChecked())
                .putBoolean("soft_video", swSoftVideo.isChecked())
                .putString("bt_net", NET_MODES[Math.max(0, spBtNet.getSelectedItemPosition())])
                .putInt("bt_max_active", clamp(num(inMaxActive, 3), 1, 10))
                .putInt("bt_dl_limit", clamp(num(inDownLimit, 0), 0, 200000))
                .putInt("bt_ul_limit", clamp(num(inUpLimit, 0), 0, 200000))
                .putString("bt_trackers", inTrackers.getText().toString().trim())
                .putString(Sync.K_ITEMS, items.toString())
                .apply();
        // 密码单独走加密存储，不再明文写进偏好文件
        Sync.setPassword(this, inPass.getText().toString());
        Engine.get(this).reloadNetwork();
        Engine.get(this).applyCustomTrackersToAll();
        Toast.makeText(this, "已保存", Toast.LENGTH_SHORT).show();
    }

    private static int num(EditText e, int def) {
        try {
            String t = e.getText().toString().trim();
            return t.isEmpty() ? def : Integer.parseInt(t);
        } catch (Throwable ignored) {
            return def;
        }
    }

    private static int clamp(int v, int lo, int hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    private void doSync(String only) {
        if (swEnable.isChecked() && inUser.getText().toString().trim().isEmpty()) {
            syncState.setText("先填账号（坚果云邮箱）和应用密码");
            return;
        }
        if (!swEnable.isChecked()) {
            syncState.setText("先打开「启用 WebDAV」开关，再点同步");
            return;
        }
        save();
        syncState.setText("正在同步…（坚果云高峰期可能要几秒）");
        Sync.sync(this, (ok, msg) -> runOnUiThread(() -> {
            syncState.setText(msg);
            Toast.makeText(this, msg, Toast.LENGTH_LONG).show();
        }), only);
    }

    /** P1-7：把任务、观看记录、收藏打包成一个 JSON，写到导出目录并分享出去 */
    private void exportBackup() {
        try {
            JSONObject root = new JSONObject();
            root.put("app", "mag-player");
            root.put("version", Updater.version(this));
            root.put("exported_at", System.currentTimeMillis());
            root.put("tasks", new JSONObject(IoUtil.readText(new File(getFilesDir(), "tasks.json"))));
            root.put("history", new JSONObject(IoUtil.readText(new File(getFilesDir(), "history.json"))));
            String sites = Sync.prefs(this).getString("sites_json", "");
            if (!TextUtils.isEmpty(sites)) {
                try {
                    root.put("sites", new JSONObject(sites));
                } catch (Throwable ignored) {
                }
            }
            File dir = new File(getExternalFilesDir(null), "export");
            if (!dir.exists() && !dir.mkdirs()) throw new RuntimeException("建目录失败");
            String name = "mag-player-backup-" + new SimpleDateFormat("yyyyMMdd-HHmm", Locale.ROOT)
                    .format(new Date()) + ".json";
            File out = new File(dir, name);
            IoUtil.writeTextAtomic(out, root.toString(2));
            android.content.Intent i = new android.content.Intent(android.content.Intent.ACTION_SEND);
            i.setType("application/json");
            android.net.Uri u = androidx.core.content.FileProvider.getUriForFile(this,
                    getPackageName() + ".fileprovider", out);
            i.putExtra(android.content.Intent.EXTRA_STREAM, u);
            i.addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivity(android.content.Intent.createChooser(i, "导出到"));
            Toast.makeText(this, "已导出：" + name, Toast.LENGTH_LONG).show();
        } catch (Throwable e) {
            Toast.makeText(this, "导出失败：" + e, Toast.LENGTH_LONG).show();
        }
    }
}
