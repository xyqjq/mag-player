package com.magnet.cinema.standalone;

import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.View;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import androidx.media3.common.MediaItem;
import androidx.media3.common.C;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.TrackGroup;
import androidx.media3.common.TrackSelectionOverride;
import androidx.media3.common.Tracks;
import androidx.media3.common.Player;
import androidx.media3.exoplayer.ExoPlayer;
import androidx.media3.ui.PlayerView;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStream;
import java.nio.charset.Charset;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

public class PlayerActivity extends AppCompatActivity {

    private static final int[] COLORS = {0xFFFFFFFF, 0xFFFFE066, 0xFF7EF9FF, 0xFFB0FF9B};
    private static final String[] COLOR_NAMES = {"白色", "黄色", "青色", "绿色"};
    private static final String[] FACE_NAMES = {"默认", "衬线", "等宽", "特粗"};

    private ExoPlayer player;
    private PlayerView playerView;
    private TextView subView, toastView, offsetLabel, subInfo, panel, btnSpeed;
    private android.view.View topBar;
    private boolean fsMode = false;
    private Task task;
    private int idx;
    private Engine.FileRow file;
    private File directFile;
    private String subName = "";
    private final List<SrtParser.Cue> cues = new ArrayList<>();
    private long offsetMs = 0;
    private boolean subOn = true;
    private int colorIdx = 0;
    private int fontFace = 0;   // 0 默认 1 衬线 2 等宽 3 圆润
    private boolean bold = false;
    private int fontSize = 20;
    private int bottomDp = 80;
    private float speed = 1f;
    private int audioPick = 0;
    private java.util.ArrayList<TrackGroup> audioGroups = new java.util.ArrayList<>();
    private int retries = 0;
    private boolean autoSubTried = false;
    private final Handler h = new Handler(Looper.getMainLooper());
    private long lastReport = 0;

    private final ActivityResultLauncher<String[]> picker =
            registerForActivityResult(new ActivityResultContracts.OpenDocument(), uri -> {
                if (uri != null) loadSubtitleUri(uri);
            });

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            renderSubtitle();
            maybeReport();
            h.postDelayed(this, 200);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_player);
        Engine en = Engine.get(this);
        String direct = getIntent().getStringExtra("path");
        task = en.find(getIntent().getStringExtra("hash"));
        boolean directMode = false;
        if (task == null && !TextUtils.isEmpty(direct)) {
            // 本地文件：先记下来，等下面控件初始化完再开播（startDirect 会用到 playerView）
            directFile = new File(direct);
            if (!directFile.exists()) {
                Toast.makeText(this, "这个文件不在了", Toast.LENGTH_SHORT).show();
                finish();
                return;
            }
            directMode = true;
        } else if (task == null) {
            Toast.makeText(this, "任务不存在了", Toast.LENGTH_SHORT).show();
            finish();
            return;
        } else {
            idx = getIntent().getIntExtra("idx", 0);
        }

        playerView = findViewById(R.id.player);
        subView = findViewById(R.id.subtitle);
        toastView = findViewById(R.id.toast);
        offsetLabel = findViewById(R.id.offsetLabel);
        subInfo = findViewById(R.id.subInfo);
        panel = findViewById(R.id.panel);
        btnSpeed = findViewById(R.id.btnSpeed);
        topBar = findViewById(R.id.topBar);
        findViewById(R.id.btnFs).setOnClickListener(v -> toggleFullscreen());
        // 点画面出播放控制条时，顶栏跟着一起出现；控制条自动隐藏时一起收起
        playerView.setControllerVisibilityListener(
                (androidx.media3.ui.PlayerView.ControllerVisibilityListener) visibility -> {
                    if (fsMode) {
                        topBar.setVisibility(visibility == android.view.View.VISIBLE
                                ? android.view.View.VISIBLE : android.view.View.GONE);
                    }
                });

        loadPrefs();
        applySubtitleStyle();

        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnPanel).setOnClickListener(v ->
                panel.setVisibility(panel.getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE));
        findViewById(R.id.btnClosePanel).setOnClickListener(v -> panel.setVisibility(View.GONE));
        findViewById(R.id.btnSub).setOnClickListener(v -> {
            try {
                picker.launch(new String[]{"application/octet-stream", "text/plain", "*/*"});
            } catch (Throwable e) {
                toast("打开文件选择器失败：" + e.getMessage());
            }
        });
        findViewById(R.id.btnSubOff).setOnClickListener(v -> {
            subOn = !subOn;
            syncPrefs();
            subView.setVisibility(subOn ? View.VISIBLE : View.GONE);
            toast(subOn ? "字幕已打开" : "字幕已关闭");
        });
        findViewById(R.id.btnAutoSub).setOnClickListener(v -> autoFindSubtitle());
        findViewById(R.id.btnBack05).setOnClickListener(v -> nudge(-500));
        findViewById(R.id.btnFwd05).setOnClickListener(v -> nudge(500));
        findViewById(R.id.btnAlign).setOnClickListener(v -> alignToCurrentCue());
        findViewById(R.id.btnFontUp).setOnClickListener(v -> {
            fontSize = Math.min(48, fontSize + 2);
            applySubtitleStyle();
            syncPrefs();
            toast("字号 " + fontSize);
        });
        findViewById(R.id.btnFontDown).setOnClickListener(v -> {
            fontSize = Math.max(12, fontSize - 2);
            applySubtitleStyle();
            syncPrefs();
            toast("字号 " + fontSize);
        });
        findViewById(R.id.btnPosUp).setOnClickListener(v -> {
            bottomDp = Math.min(280, bottomDp + 20);
            applySubtitleStyle();
            syncPrefs();
            toast("字幕上移");
        });
        findViewById(R.id.btnPosDown).setOnClickListener(v -> {
            bottomDp = Math.max(6, bottomDp - 20);
            applySubtitleStyle();
            syncPrefs();
            toast("字幕下移");
        });
        findViewById(R.id.btnColor).setOnClickListener(v -> {
            colorIdx = (colorIdx + 1) % COLORS.length;
            applySubtitleStyle();
            syncPrefs();
            toast("字幕颜色：" + COLOR_NAMES[colorIdx]);
        });
        findViewById(R.id.btnStyleReset).setOnClickListener(v -> {
            fontSize = 20;
            bottomDp = 80;
            colorIdx = 0;
            offsetMs = 0;
            applySubtitleStyle();
            syncPrefs();
            toast("字幕样式已复位");
        });
        btnSpeed.setOnClickListener(v -> cycleSpeed());
        findViewById(R.id.btnRescan).setOnClickListener(v -> {
            autoSubTried = true;
            autoFindSubtitle();
        });
        findViewById(R.id.btnSaveSub).setOnClickListener(v -> saveSubtitleBesideVideo());
        findViewById(R.id.btnFontFace).setOnClickListener(v -> {
            fontFace = (fontFace + 1) % 4;
            ((TextView) findViewById(R.id.btnFontFace)).setText("字体 " + FACE_NAMES[fontFace]);
            applySubtitleStyle();
            syncPrefs();
            toast("字幕字体：" + FACE_NAMES[fontFace]);
        });
        findViewById(R.id.btnBold).setOnClickListener(v -> {
            bold = !bold;
            ((TextView) findViewById(R.id.btnBold)).setText(bold ? "粗体 开" : "粗体 关");
            applySubtitleStyle();
            syncPrefs();
        });
        findViewById(R.id.btnAudio).setOnClickListener(v -> cycleAudioTrack());
        findViewById(R.id.btnSubSite).setOnClickListener(v -> {
            String q = file != null ? file.name : "";
            if (q == null || q.isEmpty()) q = task != null ? task.name : "";
            Intent i = new Intent(this, SitesActivity.class);
            i.putExtra("kind", "sub");
            i.putExtra("q", q);
            startActivity(i);
        });

        // 从浏览器/文件管理器分享进来的字幕：进播放器就先挂上
        String pending = Sync.prefs(this).getString("pending_sub", "");
        if (!TextUtils.isEmpty(pending)) {
            File pf = new File(pending);
            if (pf.exists()) {
                readSubtitleFile(pf);
                toast("已挂上刚分享的字幕：" + pf.getName());
            }
            Sync.prefs(this).edit().remove("pending_sub").apply();
        }

        if (directMode) {
            startDirect(directFile);
            return;
        }

        en.filesOf(task, list -> {
            for (Engine.FileRow r : list) {
                if (r.idx == idx) {
                    file = r;
                    break;
                }
            }
            File f = en.localFile(task, idx);
            if (f == null) {
                toast("还没拿到这个文件的信息，先在任务页等一下资源解析");
                finish();
                return;
            }
            beginPlayback(f, needStream(idx));
        });
    }

    /** 当前正在播的视频文件：本地直开就是它自己，种子播放走引擎解析 */
    private File videoFile() {
        if (directFile != null) return directFile;
        return task != null ? Engine.get(this).localFile(task, idx) : null;
    }

    /** 电影库里点开本地文件：不走种子，直接播 */
    private void startDirect(File f) {
        player = new ExoPlayer.Builder(this).build();
        playerView.setPlayer(player);
        player.setPlayWhenReady(true);
        player.addListener(new Player.Listener() {
            @Override
            public void onPlayerError(PlaybackException error) {
                toast("播放失败：" + (error.getMessage() == null ? "" : error.getMessage()));
            }

            @Override
            public void onPlaybackStateChanged(int state) {
                if (state == Player.STATE_READY && !autoSubTried) {
                    autoSubTried = true;
                    autoFindSubtitleBeside(f);
                }
            }
        });
        player.setMediaItem(MediaItem.fromUri(Uri.fromFile(f)));
        player.prepare();
        h.removeCallbacks(tick);
        h.post(tick);
    }

    /** 本地文件：找同目录同名字幕 */
    private void autoFindSubtitleBeside(File video) {
        try {
            String base = video.getName();
            int dot = base.lastIndexOf('.');
            if (dot > 0) base = base.substring(0, dot);
            File dir = video.getParentFile();
            if (dir == null) return;
            File[] fs = dir.listFiles();
            if (fs == null) return;
            for (File c : fs) {
                String n = c.getName().toLowerCase(Locale.ROOT);
                if (n.startsWith(base.toLowerCase(Locale.ROOT))
                        && (n.endsWith(".srt") || n.endsWith(".ass") || n.endsWith(".vtt"))) {
                    readSubtitleFile(c);
                    return;
                }
            }
        } catch (Throwable ignored) {
        }
    }

    /** 这个文件是不是还没下完（没下完就走本地 http 边下边播） */
    private boolean needStream(int idx) {
        try {
            long[] pr = Engine.get(this).fileProgress(task, idx);
            if (pr == null) return true;
            return pr[0] < pr[1];
        } catch (Throwable e) {
            return true;
        }
    }

    private Uri mediaUri(boolean stream) {
        if (stream) {
            StreamServer ss = StreamServer.get(this);
            if (ss.ok()) return Uri.parse(ss.url(task, idx));
        }
        File f = Engine.get(this).localFile(task, idx);
        return Uri.fromFile(f);
    }

    private void beginPlayback(File f, boolean stream) {
        if (!f.exists()) toast("文件还没下载，正在优先补这块数据…");
        player = new ExoPlayer.Builder(this).build();
        playerView.setPlayer(player);
        player.setPlayWhenReady(true);
        player.addListener(new Player.Listener() {
            @Override
            public void onPlayerError(PlaybackException error) {
                retryAfterBuffer(error);
            }

            @Override
            public void onPlaybackStateChanged(int state) {
                if (state == Player.STATE_READY && !autoSubTried) {
                    autoSubTried = true;
                    autoFindSubtitle();
                }
            }
        });
        player.setMediaItem(MediaItem.fromUri(mediaUri(stream)));
        player.prepare();
        Engine.get(this).boostFile(task, idx);
        toast("只优先下载当前这一集，其它文件已暂停（任务页可恢复整包下载）");
        h.removeCallbacks(tick);
        h.post(tick);
    }

    /** 边下边播：数据还没到位就等一会儿从原位置续上 */
    private void retryAfterBuffer(PlaybackException error) {
        if (player == null) return;
        if (retries >= 25) {
            String m = error.getMessage() == null ? "" : error.getMessage();
            toast("播放失败：" + (m.length() > 50 ? m.substring(0, 50) : m)
                    + "\n可能是手机不支持这种编码（HEVC / DTS 常见）");
            return;
        }
        retries++;
        long pos = 0;
        try {
            pos = player.getCurrentPosition();
        } catch (Throwable ignored) {
        }
        final long resumeAt = Math.max(0, pos - 1000);
        toast("数据还没下到，" + 3 + " 秒后自动续播（第 " + retries + " 次）");
        File f = Engine.get(this).localFile(task, idx);
        if (f == null) return;
        final boolean stream = needStream(idx);
        h.postDelayed(() -> {
            if (player == null) return;
            player.setMediaItem(MediaItem.fromUri(mediaUri(stream)));
            player.prepare();
            player.seekTo(resumeAt);
            player.play();
        }, 3000);
    }

    private void loadPrefs() {
        SharedPreferences sp = Sync.prefs(this);
        fontSize = sp.getInt("sub_size", 20);
        bottomDp = sp.getInt("sub_bottom", 80);
        colorIdx = sp.getInt("sub_color", 0);
        fontFace = sp.getInt("sub_face", 0);
        bold = sp.getBoolean("sub_bold", false);
        subOn = sp.getBoolean("sub_on", true);
        if (colorIdx < 0 || colorIdx >= COLORS.length) colorIdx = 0;
    }

    private void syncPrefs() {
        Sync.prefs(this).edit()
                .putInt("sub_size", fontSize)
                .putInt("sub_bottom", bottomDp)
                .putInt("sub_color", colorIdx)
                .putInt("sub_face", fontFace)
                .putBoolean("sub_bold", bold)
                .putBoolean("sub_on", subOn)
                .apply();
    }

    private void applySubtitleStyle() {
        android.graphics.Typeface tf;
        switch (fontFace) {
            case 1:
                tf = android.graphics.Typeface.SERIF;
                break;
            case 2:
                tf = android.graphics.Typeface.MONOSPACE;
                break;
            case 3:
                tf = android.graphics.Typeface.create("sans-serif-black", android.graphics.Typeface.NORMAL);
                break;
            default:
                tf = android.graphics.Typeface.DEFAULT;
        }
        subView.setTypeface(tf, bold ? android.graphics.Typeface.BOLD : android.graphics.Typeface.NORMAL);
        subView.setTextSize(TypedValue.COMPLEX_UNIT_SP, fontSize);
        subView.setTextColor(COLORS[colorIdx]);
        android.widget.FrameLayout.LayoutParams lp =
                (android.widget.FrameLayout.LayoutParams) subView.getLayoutParams();
        if (lp != null) {
            lp.bottomMargin = (int) (bottomDp * getResources().getDisplayMetrics().density);
            subView.setLayoutParams(lp);
        }
        subView.setVisibility(subOn ? View.VISIBLE : View.GONE);
        updateOffsetLabel();
    }

    private void updateOffsetLabel() {
        offsetLabel.setText(String.format(Locale.ROOT, "时间轴偏移 %+.1fs　字号 %dsp　位置 %ddp",
                offsetMs / 1000.0, fontSize, bottomDp));
    }

    private void autoFindSubtitle() {
        try {
            File video = videoFile();
            if (video == null) return;
            File dir = video.getParentFile();
            String base = video.getName();
            int dot = base.lastIndexOf('.');
            if (dot > 0) base = base.substring(0, dot);
            List<File> cands = new ArrayList<>();
            collectSubs(dir, cands);
            collectSubs(Engine.get(this).root, cands);
            String b = base.toLowerCase(Locale.ROOT);
            File best = null;
            for (File c : cands) {
                String n = c.getName().toLowerCase(Locale.ROOT);
                if (n.startsWith(b)) {
                    best = c;
                    break;
                }
            }
            if (best == null && b.length() > 8) {
                String key = b.substring(0, Math.min(b.length(), 14));
                for (File c : cands) {
                    if (c.getName().toLowerCase(Locale.ROOT).contains(key)) {
                        best = c;
                        break;
                    }
                }
            }
            if (best == null) {
                subInfo.setText("未找到匹配字幕（点「选择字幕」手动指定 .srt）");
                return;
            }
            readSubtitleFile(best);
        } catch (Throwable e) {
            toast("自动找字幕失败：" + e.getMessage());
        }
    }

    private void collectSubs(File dir, List<File> out) {
        if (dir == null || !dir.isDirectory() || out.size() > 200) return;
        File[] fs = dir.listFiles();
        if (fs == null) return;
        for (File f : fs) {
            if (f.isDirectory()) collectSubs(f, out);
            else {
                String n = f.getName().toLowerCase(Locale.ROOT);
                if (n.endsWith(".srt") || n.endsWith(".vtt")) out.add(f);
            }
        }
    }

    private void readSubtitleFile(File f) {
        try {
            String txt = IoUtil.readText(f);
            if (txt == null) {
                toast("读取字幕失败");
                return;
            }
            applyCues(SrtParser.parse(txt), f.getName());
        } catch (Throwable e) {
            toast("解析字幕失败：" + e.getMessage());
        }
    }

    private void loadSubtitleUri(Uri uri) {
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
            byte[] data = bo.toByteArray();
            String txt;
            try {
                txt = new String(data, Charset.forName("UTF-8"));
                if (txt.indexOf('\uFFFD') >= 0) throw new RuntimeException("bad utf8");
            } catch (Throwable e) {
                txt = new String(data, Charset.forName("GBK"));
            }
            String name = uri.getLastPathSegment();
            if (name != null && name.contains("/")) name = name.substring(name.lastIndexOf('/') + 1);
            applyCues(SrtParser.parse(txt), name == null ? "外部字幕" : name);
        } catch (Throwable e) {
            toast("加载字幕失败：" + e.getMessage());
        }
    }

    private void applyCues(List<SrtParser.Cue> list, String name) {
        cues.clear();
        if (list != null) cues.addAll(list);
        subName = name == null ? "" : name;
        if (cues.isEmpty()) {
            toast("这个字幕没解析出内容，可能是 .ass 特效字幕或文件损坏");
            subInfo.setText("字幕解析失败：" + subName);
        } else {
            toast("已加载 " + cues.size() + " 条字幕");
            subInfo.setText("字幕：" + subName + " · " + cues.size() + " 条");
        }
        updateOffsetLabel();
    }

    private void renderSubtitle() {
        if (player == null) return;
        if (!subOn || cues.isEmpty()) {
            if (subView.getText().length() > 0) subView.setText("");
            return;
        }
        long t = player.getCurrentPosition() - offsetMs;
        String hit = "";
        for (SrtParser.Cue c : cues) {
            if (t >= c.start && t <= c.end) {
                hit = c.text;
                break;
            }
            if (c.start > t + 1500) break;
        }
        if (!hit.equals(subView.getText().toString())) subView.setText(hit);
    }

    private void nudge(long ms) {
        offsetMs += ms;
        updateOffsetLabel();
        toast(String.format(Locale.ROOT, "字幕偏移 %+.1fs", offsetMs / 1000.0));
    }

    /** 时间轴校对：把当前画面这一句的起点对齐到此刻 */
    private void alignToCurrentCue() {
        if (player == null || cues.isEmpty()) {
            toast("先加载字幕再校对");
            return;
        }
        long pos = player.getCurrentPosition();
        SrtParser.Cue best = null;
        long bestDiff = Long.MAX_VALUE;
        for (SrtParser.Cue c : cues) {
            long d = Math.abs(c.start - pos);
            if (d < bestDiff) {
                bestDiff = d;
                best = c;
            }
        }
        if (best == null) return;
        offsetMs = pos - best.start;
        updateOffsetLabel();
        toast(String.format(Locale.ROOT, "已对齐到当前句（偏移 %+.1fs）", offsetMs / 1000.0));
    }

    /** 把当前已加载的字幕写成「影片同名.srt」放到影片旁边，下次打开自动匹配 */
    private void saveSubtitleBesideVideo() {
        if (cues.isEmpty()) {
            toast("还没有加载字幕，先点「选择字幕」载入一个");
            return;
        }
        try {
            File video = videoFile();
            if (video == null) {
                toast("影片还没就绪，等解析完再存");
                return;
            }
            String base = video.getName();
            int dot = base.lastIndexOf('.');
            if (dot > 0) base = base.substring(0, dot);
            File out = new File(video.getParentFile(), base + ".srt");
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < cues.size(); i++) {
                SrtParser.Cue c = cues.get(i);
                sb.append(i + 1).append("\r\n")
                        .append(srtTime(c.start)).append(" --> ").append(srtTime(c.end)).append("\r\n")
                        .append(c.text == null ? "" : c.text).append("\r\n\r\n");
            }
            java.io.FileOutputStream fo = new java.io.FileOutputStream(out);
            try {
                fo.write(sb.toString().getBytes(Charset.forName("UTF-8")));
            } finally {
                fo.close();
            }
            toast("已存为同名字幕 " + out.getName() + "，下次打开自动挂上");
        } catch (Throwable e) {
            toast("保存字幕失败：" + e.getMessage());
        }
    }

    private static String srtTime(long ms) {
        long hh = ms / 3600000;
        long mm = (ms / 60000) % 60;
        long ss = (ms / 1000) % 60;
        long ff = ms % 1000;
        return String.format(Locale.ROOT, "%02d:%02d:%02d,%03d", hh, mm, ss, ff);
    }

    /** 多音轨切换：多声道（杜比 5.1 / 国配 / 导演解说）都能选 */
    private void cycleAudioTrack() {
        if (player == null) {
            toast("播放器还没准备好");
            return;
        }
        try {
            Tracks tracks = player.getCurrentTracks();
            audioGroups.clear();
            for (Tracks.Group g : tracks.getGroups()) {
                if (g.getType() == C.TRACK_TYPE_AUDIO) audioGroups.add(g.getMediaTrackGroup());
            }
            if (audioGroups.isEmpty()) {
                toast("还没解析出音轨，等两秒再点");
                return;
            }
            if (audioGroups.size() == 1) {
                toast("这个文件只有一条音轨");
                return;
            }
            audioPick = (audioPick + 1) % audioGroups.size();
            TrackGroup g = audioGroups.get(audioPick);
            player.setTrackSelectionParameters(player.getTrackSelectionParameters().buildUpon()
                    .setTrackTypeDisabled(C.TRACK_TYPE_AUDIO, false)
                    .setOverrideForType(new TrackSelectionOverride(g, 0))
                    .build());
            String label = "";
            androidx.media3.common.Format f = g.getFormat(0);
            if (f != null) {
                if (f.label != null) label = " · " + f.label;
                if (f.channelCount > 2) label += " · " + f.channelCount + "声道";
            }
            ((TextView) findViewById(R.id.btnAudio)).setText("音轨 " + (audioPick + 1) + "/" + audioGroups.size());
            toast("已切到音轨 " + (audioPick + 1) + label);
        } catch (Throwable e) {
            toast("切音轨失败：" + e.getMessage());
        }
    }

    /** 全屏播放：隐藏按钮和系统栏，只留画面 + 字幕；再点一次或按返回键退出 */
    private void toggleFullscreen() {
        fsMode = !fsMode;
        android.view.Window w = getWindow();
        android.view.View decor = w.getDecorView();
        if (fsMode) {
            w.addFlags(android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN);
            decor.setSystemUiVisibility(
                    android.view.View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | android.view.View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                            | android.view.View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | android.view.View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                            | android.view.View.SYSTEM_UI_FLAG_FULLSCREEN
                            | android.view.View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
            topBar.setVisibility(android.view.View.GONE);
            panel.setVisibility(android.view.View.GONE);
            playerView.setControllerShowTimeoutMs(3000);
            playerView.showController();
            toast("全屏播放中：点画面出按钮，按返回键退出全屏");
        } else {
            w.clearFlags(android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN);
            decor.setSystemUiVisibility(android.view.View.SYSTEM_UI_FLAG_VISIBLE);
            topBar.setVisibility(android.view.View.VISIBLE);
            playerView.hideController();
        }
    }

    @Override
    public void onBackPressed() {
        if (fsMode) {
            toggleFullscreen();
            return;
        }
        super.onBackPressed();
    }

    private void cycleSpeed() {
        float[] all = {1f, 1.25f, 1.5f, 2f, 0.75f};
        int i = 0;
        for (int k = 0; k < all.length; k++) if (Math.abs(all[k] - speed) < 0.01f) i = k;
        speed = all[(i + 1) % all.length];
        if (player != null) player.setPlaybackSpeed(speed);
        btnSpeed.setText(String.format(Locale.ROOT, "倍速 %.2fx", speed));
        toast(String.format(Locale.ROOT, "播放速度 %.2fx", speed));
    }

    private void maybeReport() {
        if (player == null) return;
        long now = System.currentTimeMillis();
        if (now - lastReport < 10000) return;
        lastReport = now;
        report();
    }

    private void report() {
        try {
            if (player == null) return;
            long pos = player.getCurrentPosition();
            long dur = player.getDuration();
            if (dur <= 0 || pos < 3000) return;
            if (task == null) {
                // 本地文件（电影库/文件管理器点开）：没有种子信息，用文件路径生成一条记录
                if (directFile == null) return;
                String path = directFile.getAbsolutePath();
                String id = "local:" + Integer.toHexString(path.hashCode());
                String nm = directFile.getName();
                HistoryStore.get(this).upsert(id, 0, nm, nm, directFile.length(),
                        pos / 1000.0, dur / 1000.0, subName, "");
                return;
            }
            String nm = file != null ? file.name : "";
            if (TextUtils.isEmpty(nm)) nm = task.title();
            HistoryStore.get(this).upsert(task.hash, idx, nm, task.title(),
                    file != null ? file.size : 0, pos / 1000.0, dur / 1000.0, subName, task.magnet);
        } catch (Throwable ignored) {
        }
    }

    private void toast(String s) {
        toastView.setText(s);
        toastView.setVisibility(View.VISIBLE);
        h.removeCallbacks(hideToast);
        h.postDelayed(hideToast, 3500);
    }

    private final Runnable hideToast = () -> {
        if (toastView != null) toastView.setVisibility(View.GONE);
    };

    @Override
    protected void onPause() {
        super.onPause();
        report();
        if (player != null) player.pause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        h.removeCallbacks(tick);
        h.post(tick);
        if (player != null) player.play();
    }

    @Override
    protected void onDestroy() {
        h.removeCallbacks(tick);
        report();
        if (player != null) {
            player.release();
            player = null;
        }
        super.onDestroy();
    }
}