package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.os.Bundle;
import android.text.InputType;
import android.widget.EditText;
import android.widget.TextView;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

public class SettingsActivity extends AppCompatActivity {

    private EditText inUrl, inUser, inPass;
    private TextView syncState, dir;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);
        inUrl = findViewById(R.id.inUrl);
        inUser = findViewById(R.id.inUser);
        inPass = findViewById(R.id.inPass);
        syncState = findViewById(R.id.syncState);
        dir = findViewById(R.id.tvDir);

        inUrl.setText(Sync.prefs(this).getString(Sync.K_URL, ""));
        inUser.setText(Sync.prefs(this).getString(Sync.K_USER, ""));
        inPass.setText(Sync.prefs(this).getString(Sync.K_PASS, ""));
        dir.setText("视频存这里：\n" + Engine.get(this).root.getAbsolutePath()
                + "\n\n手机自带的「文件管理」里能看到这个文件夹，想拷到电脑可以直接复制。");

        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnSave).setOnClickListener(v -> {
            save();
            doSync();
        });
        findViewById(R.id.btnSyncNow).setOnClickListener(v -> doSync());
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
                                + "• 记录同步：坚果云 需在「安全」里生成应用密码，不要用登录密码。")
                        .setPositiveButton("知道了", null)
                        .show());
    }

    private void save() {
        Sync.prefs(this).edit()
                .putString(Sync.K_URL, inUrl.getText().toString().trim())
                .putString(Sync.K_USER, inUser.getText().toString().trim())
                .putString(Sync.K_PASS, inPass.getText().toString())
                .apply();
        Toast.makeText(this, "已保存", Toast.LENGTH_SHORT).show();
    }

    private void doSync() {
        syncState.setText("正在同步…");
        Sync.sync(this, (ok, msg) -> runOnUiThread(() -> {
            syncState.setText(msg);
            Toast.makeText(this, msg, Toast.LENGTH_LONG).show();
        }));
    }
}