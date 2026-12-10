package com.magnet.cinema.standalone;

import android.app.Activity;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.view.View;
import android.view.WindowManager;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;

import org.videolan.libvlc.LibVLC;
import org.videolan.libvlc.Media;
import org.videolan.libvlc.MediaPlayer;
import org.videolan.libvlc.util.VLCVideoLayout;

import java.io.File;
import java.util.ArrayList;

/**
 * 兼容模式：内置播放器（ExoPlayer）搞不定的格式（WMV/ASF、RMVB、VC-1、PGS 字幕…）
 * 交给 libvlc 播。功能上比正式播放页简单：播放/暂停、拖动进度、记忆进度、断点续播。
 */
public class CompatPlayerActivity extends Activity {

    private LibVLC libVlc;
    private MediaPlayer mp;
    private VLCVideoLayout video;
    private SeekBar seek;
    private TextView tvTitle, tvTime, tvToast, btnPlay;

    private final Handler h = new Handler(Looper.getMainLooper());

    private String key;          // 历史记录 key：本地文件是 local:xxx，种子是 infohash
    private int idx;             // 种子里的第几个文件
    private String name;         // 文件名
    private String taskTitle;    // 任务名
    private long size;           // 文件大小
    private String magnet;

    private boolean dragging;
    private boolean resumedOnce;
    private long pendingResumeMs;
    private long lastReport;
    private long durMs;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_compat);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        video = findViewById(R.id.vlcVideo);
        seek = findViewById(R.id.seek);
        tvTitle = findViewById(R.id.tvTitle);
        tvTime = findViewById(R.id.tvTime);
        tvToast = findViewById(R.id.tvToast);
        btnPlay = findViewById(R.id.btnPlay);

        String path = getIntent().getStringExtra("path");
        String hash = getIntent().getStringExtra("hash");
        idx = getIntent().getIntExtra("idx", 0);
        name = getIntent().getStringExtra("name");
        taskTitle = getIntent().getStringExtra("title");
        size = getIntent().getLongExtra("size", 0);
        magnet = getIntent().getStringExtra("magnet");
        tvTitle.setText(TextUtils.isEmpty(taskTitle) ? name : taskTitle);

        Uri uri;
        if (!TextUtils.isEmpty(path)) {
            File f = new File(path);
            if (!f.exists()) {
                Toast.makeText(this, "文件不在了", Toast.LENGTH_SHORT).show();
                finish();
                return;
            }
            if (TextUtils.isEmpty(name)) name = f.getName();
            key = "local:" + Integer.toHexString(f.getAbsolutePath().hashCode());
            idx = 0;
            uri = Uri.fromFile(f);
        } else if (!TextUtils.isEmpty(hash)) {
            Task t = Engine.get(this).find(hash);
            if (t == null) {
                Toast.makeText(this, "任务不存在了", Toast.LENGTH_SHORT).show();
                finish();
                return;
            }
            StreamServer ss = StreamServer.get(this);
            if (!ss.ok()) {
                Toast.makeText(this, "流服务没起来", Toast.LENGTH_SHORT).show();
                finish();
                return;
            }
            key = hash;
            uri = Uri.parse(ss.url(t, idx));
        } else {
            finish();
            return;
        }

        ArrayList<String> args = new ArrayList<>();
        args.add("--no-drop-late-frames");
        args.add("--no-skip-frames");
        args.add("--network-caching=2000");
        args.add("--file-caching=500");
        try {
            libVlc = new LibVLC(this, args);
            mp = new MediaPlayer(libVlc);
            mp.attachViews(video, null, false, false);
            mp.setEventListener(ev -> {
                if (ev.type == MediaPlayer.Event.Playing
                        || ev.type == MediaPlayer.Event.LengthChanged) {
                    updateTime();
                }
            });
            Media media = new Media(libVlc, uri);
            media.setHWDecoderEnabled(true, false);
            mp.setMedia(media);
            media.release();
            mp.play();
        } catch (Throwable e) {
            toast("兼容模式起不来：" + e.getMessage());
            finish();
            return;
        }

        toast("已进入兼容模式（libvlc 解码）");
        pendingResumeMs = resumePoint();
        if (pendingResumeMs > 0) toast("从上次 " + clock(pendingResumeMs) + " 继续播放");

        seek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar sb, int progress, boolean fromUser) {
                if (fromUser && durMs > 0) tvTime.setText(clock(progress * durMs / 1000));
            }

            @Override
            public void onStartTrackingTouch(SeekBar sb) {
                dragging = true;
            }

            @Override
            public void onStopTrackingTouch(SeekBar sb) {
                dragging = false;
                if (durMs > 0 && mp != null) {
                    mp.setTime((long) (sb.getProgress() / 1000.0 * durMs));
                    seekToTarget = -1;
                }
            }
        });

        btnPlay.setOnClickListener(v -> {
            if (mp == null) return;
            if (mp.isPlaying()) {
                mp.pause();
                btnPlay.setText("▶");
            } else {
                mp.play();
                btnPlay.setText("⏸");
            }
        });
        findViewById(R.id.btnBack).setOnClickListener(v -> finish());

        h.postDelayed(tick, 500);
    }

    private long seekToTarget = -1;

    private long resumePoint() {
        try {
            HistoryStore.Item it = HistoryStore.get(this).get(key, idx);
            if (it == null || it.pos <= 8) return 0;
            if (it.dur > 0 && it.pos >= it.dur - 15) return 0;
            return (long) (it.pos * 1000);
        } catch (Throwable e) {
            return 0;
        }
    }

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            updateTime();
            maybeReport();
            h.postDelayed(this, 500);
        }
    };

    private void updateTime() {
        if (mp == null) return;
        try {
            if (tvToast != null) {
                long len = mp.getLength();
                if (len <= 0) tvToast.setText("正在等数据：索引还没下到（边下边播常见）");
                else if (!mp.isPlaying()) tvToast.setText("缓冲中…");
                else tvToast.setText("");
            }
        } catch (Throwable ignored) {
        }
        try {
            long len = mp.getLength();
            if (len > 0) durMs = len;
            long t = mp.getTime();
            if (!resumedOnce && pendingResumeMs > 0 && len > 0 && t >= 0) {
                resumedOnce = true;
                seekToTarget = pendingResumeMs;
                mp.setTime(pendingResumeMs);
            }
            if (!dragging && durMs > 0) {
                seek.setProgress((int) Math.max(0, Math.min(1000, t * 1000 / durMs)));
            }
            tvTime.setText(clock(t) + " / " + clock(durMs));
            btnPlay.setText(mp.isPlaying() ? "⏸" : "▶");
        } catch (Throwable ignored) {
        }
    }

    private void maybeReport() {
        long now = System.currentTimeMillis();
        if (now - lastReport < 10000) return;
        if (durMs <= 0) return;
        lastReport = now;
        try {
            long t = mp.getTime();
            if (t < 3000) return;
            HistoryStore.get(this).upsert(key, idx, TextUtils.isEmpty(name) ? taskTitle : name,
                    TextUtils.isEmpty(taskTitle) ? name : taskTitle, size,
                    t / 1000.0, durMs / 1000.0, "", magnet == null ? "" : magnet);
        } catch (Throwable ignored) {
        }
    }

    private void toast(String s) {
        tvToast.setText(s);
        tvToast.setVisibility(View.VISIBLE);
        h.removeCallbacks(hideToast);
        h.postDelayed(hideToast, 3500);
    }

    private final Runnable hideToast = () -> tvToast.setVisibility(View.GONE);

    private static String clock(long ms) {
        if (ms < 0) ms = 0;
        long s = ms / 1000;
        return String.format(java.util.Locale.US, "%d:%02d", s / 60, s % 60);
    }

    @Override
    protected void onStop() {
        maybeReport();
        if (mp != null && mp.isPlaying()) {
            mp.pause();
            btnPlay.setText("▶");
        }
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        h.removeCallbacksAndMessages(null);
        try {
            if (mp != null) {
                mp.stop();
                mp.release();
            }
            if (libVlc != null) libVlc.release();
        } catch (Throwable ignored) {
        }
        super.onDestroy();
    }
}
