package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.os.Bundle;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

import org.json.JSONObject;

/** 设置页：多设备同步（坚果云 / Nextcloud / 自建 WebDAV）+ 下载 + 其他 */
public class SettingsActivity extends AppCompatActivity {

    private EditText inServer, inUser, inPass;
    private Switch swEnable;
    private Switch swSoftVideo;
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
                                + "如果系统仍然杀后台（部分国产 ROM），在系统设置里把「磁链影院」的电池优化关掉、允许后台运行即可。")
                        .setPositiveButton("知道了", null)
                        .show());
        findViewById(R.id.btnCheckUpdate).setOnClickListener(v -> Updater.check(this, true));
        ((TextView) findViewById(R.id.tvVersion)).setText(
                "磁链影院 安卓独立版 v" + Updater.version(this) + " · 本机解析磁力，不依赖电脑");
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
                                + "• 多设备同步：坚果云要用「应用密码」，不要用登录密码；PC 端填同一个地址和账号即可互通。")
                        .setPositiveButton("知道了", null)
                        .show());
    }

    private void load() {
        inServer.setText(Sync.prefs(this).getString(Sync.K_URL, Sync.DEFAULT_URL));
        inUser.setText(Sync.prefs(this).getString(Sync.K_USER, ""));
        inPass.setText(Sync.prefs(this).getString(Sync.K_PASS, ""));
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
                .putString(Sync.K_PASS, inPass.getText().toString())
                .putBoolean(Sync.K_ENABLED, swEnable.isChecked())
                .putBoolean("soft_video", swSoftVideo.isChecked())
                .putString(Sync.K_ITEMS, items.toString())
                .apply();
        Toast.makeText(this, "已保存", Toast.LENGTH_SHORT).show();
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
}
