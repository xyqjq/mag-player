package com.magnet.cinema.standalone;

import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ActivityInfo;
import android.content.res.Configuration;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.View;
import android.view.ViewGroup;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;
import androidx.media3.common.AudioAttributes;
import androidx.media3.common.Format;
import androidx.media3.common.MediaItem;
import androidx.media3.common.MimeTypes;
import androidx.media3.common.C;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.TrackGroup;
import androidx.media3.common.TrackSelectionOverride;
import androidx.media3.common.Tracks;
import androidx.media3.common.Player;
import androidx.media3.exoplayer.DefaultRenderersFactory;
import androidx.media3.exoplayer.DefaultLoadControl;
import androidx.media3.exoplayer.ExoPlayer;
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector;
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
    private android.widget.TextView waitStatus;
    private TextView subView, toastView, offsetLabel, subInfo, btnSpeed;
    private android.view.View panel;   // 面板是个容器，不是文字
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
    private boolean audioMutedFallback = false;   // 音轨解不了时已降级成无声播放
    private boolean audioProbed = false;
    private boolean videoProbed = false;
    private boolean stallWarned = false;
    private boolean compatAsked = false;   // 已经弹过「换兼容模式」的对话框
    private boolean locked = false;
    private android.view.GestureDetector gd;
    private long pressDownAt = 0;
    private boolean speedBoostedIf = false;
    private float savedSpeed = 1f;
    private long playbackStartAt = 0;   // 播了几秒还没有画面：编码解不开
    private long lastFocus = 0;
    private long pendingResumeMs = 0;   // 上次看到哪儿了，READY 后跳过去
    private boolean resumedOnce = false;

    // 横竖屏切换 + 安全区适配
    private static final String PREF_ORIENT = "player_orient";
    private TextView btnOrient;
    private View panelScroll;
    private int topBarBaseTop;
    private int waitBaseTop;
    private int toastBaseTop;
    private int panelBasePadBottom;

    private final ActivityResultLauncher<String[]> picker =
            registerForActivityResult(new ActivityResultContracts.OpenDocument(), uri -> {
                if (uri != null) loadSubtitleUri(uri);
            });

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            renderSubtitle();
            maybeReport();
            maybeFocusWindow();
            maybeWarnStall();
            maybeDataHint();
            h.postDelayed(this, 200);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_player);
        // 看片时屏幕别灭（全屏/小窗都生效）
        getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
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
        waitStatus = findViewById(R.id.waitStatus);
        subView = findViewById(R.id.subtitle);
        toastView = findViewById(R.id.toast);
        offsetLabel = findViewById(R.id.offsetLabel);
        subInfo = findViewById(R.id.subInfo);
        panel = findViewById(R.id.panel);
        btnSpeed = findViewById(R.id.btnSpeed);
        topBar = findViewById(R.id.topBar);
        btnOrient = findViewById(R.id.btnOrient);
        panelScroll = findViewById(R.id.panelScroll);
        findViewById(R.id.btnFs).setOnClickListener(v -> toggleFullscreen());
        // 点画面出播放控制条时，顶栏跟着一起出现；控制条自动隐藏时一起收起
        playerView.setControllerVisibilityListener(
                (androidx.media3.ui.PlayerView.ControllerVisibilityListener) visibility -> {
                    if (fsMode) {
                        topBar.setVisibility(visibility == android.view.View.VISIBLE
                                ? android.view.View.VISIBLE : android.view.View.GONE);
                    }
                });

        // 顶部/底部控件避开刘海、状态栏、手势条；竖屏时面板高度按屏幕高度调整
        setupInsets();
        updatePanelHeight();
        // 恢复上次锁定的横竖屏；没有记录就跟随系统
        applySavedOrientation();
        syncOrientButton();

        loadPrefs();
        applySubtitleStyle();

        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnPanel).setOnClickListener(v ->
                setPanelOpen(panel.getVisibility() != View.VISIBLE));

        // 横竖屏切换：记忆上次选择，没选过就跟随系统
        btnOrient.setOnClickListener(v -> toggleOrientation());

        // P2-13：双击左右半屏快进/快退 10 秒；长按 2 倍速；锁屏键防误触
        findViewById(R.id.btnLock).setOnClickListener(v -> setLocked(!locked));
        gd = new android.view.GestureDetector(this,
                new android.view.GestureDetector.SimpleOnGestureListener() {
                    @Override
                    public boolean onDown(android.view.MotionEvent e) {
                        return true;
                    }

                    @Override
                    public boolean onSingleTapConfirmed(android.view.MotionEvent e) {
                        if (locked) {
                            setLocked(false);
                            return true;
                        }
                        return false;
                    }

                    @Override
                    public boolean onDoubleTap(android.view.MotionEvent e) {
                        if (locked || player == null) return false;
                        boolean forward = e.getX() > playerView.getWidth() / 2f;
                        try {
                            long pos = player.getCurrentPosition();
                            long dur = player.getDuration();
                            long to = Math.max(0, pos + (forward ? 10000 : -10000));
                            if (dur > 0) to = Math.min(to, dur - 1000);
                            seek("双击", to);
                            toast(forward ? "快进 10 秒 → " + clock(to) : "← 快退 10 秒 " + clock(to));
                        } catch (Throwable ignored) {
                        }
                        return true;
                    }
                });
        findViewById(R.id.btnClosePanel).setOnClickListener(v -> setPanelOpen(false));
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

        // 先算好「上次看到哪儿」，等播放器 READY 再跳过去
        pendingResumeMs = resumePoint();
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

    /** 上次看到哪儿了（秒）：太靠前/太靠后都不算，避免「刚点开就跳结尾」 */
    private long resumePoint() {
        try {
            String key;
            int fidx = 0;
            if (directFile != null) {
                key = "local:" + Integer.toHexString(directFile.getAbsolutePath().hashCode());
            } else if (task != null) {
                key = task.hash;
                fidx = idx;
            } else {
                return 0;
            }
            HistoryStore.Item it = HistoryStore.get(this).get(key, fidx);
            if (it == null || it.pos <= 8) return 0;
            if (it.dur > 0 && it.pos >= it.dur - 15) return 0;
            return (long) (it.pos * 1000);
        } catch (Throwable e) {
            return 0;
        }
    }

    @Override
    public boolean dispatchTouchEvent(android.view.MotionEvent ev) {
        // 锁定状态：把触摸全吃掉，只有长按 0.6 秒才解锁，免得误触暂停/退出全屏
        if (locked) {
            int a = ev.getActionMasked();
            if (a == android.view.MotionEvent.ACTION_DOWN) {
                pressDownAt = System.currentTimeMillis();
            } else if (a == android.view.MotionEvent.ACTION_UP) {
                if (System.currentTimeMillis() - pressDownAt >= 600) {
                    setLocked(false);
                } else {
                    toast("已锁定：长按画面 0.6 秒解锁");
                }
            }
            return true;
        }
        // 手势要在最外层接：PlayerView 的控制条子 View 会先把事件吃掉
        if (gd != null) {
            gd.onTouchEvent(ev);
            int a = ev.getActionMasked();
            if (a == android.view.MotionEvent.ACTION_DOWN) {
                h.postDelayed(boostSpeed, 480);
            } else if (a == android.view.MotionEvent.ACTION_UP
                    || a == android.view.MotionEvent.ACTION_CANCEL) {
                h.removeCallbacks(boostSpeed);
                if (speedBoostedIf) {
                    speedBoostedIf = false;
                    try {
                        player.setPlaybackParameters(
                                new androidx.media3.common.PlaybackParameters(savedSpeed));
                    } catch (Throwable ignored) {
                    }
                    toast("恢复 " + savedSpeed + "×");
                }
            }
        }
        return super.dispatchTouchEvent(ev);
    }

    @Override
    protected void onStop() {
        // 退出/切后台时把最后位置存一下，下次接着看
        try {
            if (task != null) Engine.get(this).releasePlayback(task);
        } catch (Throwable ignored) {
        }
        try {
            if (player != null && player.getDuration() > 0) report();
        } catch (Throwable ignored) {
        }
        super.onStop();
    }

    /** READY 后跳回上次的位置，只在第一次生效 */
    private void applyResume() {
        if (resumedOnce || pendingResumeMs <= 0 || player == null) return;
        resumedOnce = true;
        Diag.i("Player", "跳回上次位置 " + pendingResumeMs + "ms");
        try {
            seek("续播", pendingResumeMs);
            toast("从上次 " + clock(pendingResumeMs) + " 继续播放");
        } catch (Throwable ignored) {
        }
    }

    /** 谁在改播放位置：抓当前线程栈顶几层，够看出是 UI 触摸还是播放器内部 */
    private static String where() {
        StackTraceElement[] st = Thread.currentThread().getStackTrace();
        StringBuilder sb = new StringBuilder();
        int n = 0;
        for (StackTraceElement e : st) {
            String c = e.getClassName();
            if (c.startsWith("dalvik.") || c.startsWith("java.lang.Thread")
                    || c.startsWith("com.magnet.cinema.standalone.PlayerActivity")
                    || c.contains("Nest$")) continue;
            sb.append(c).append('.').append(e.getMethodName()).append(' ');
            if (++n >= 10) break;
        }
        return sb.toString();
    }

    private long lastHolesMs = 0;
    private String lastTrackerLogHash = null;

    /** 顺手记一下当前还缺哪些片：拖动卡住时能直接看出是「整段没下」还是「零散空洞」 */
    private void logHolesSoon() {
        if (task == null || player == null) return;
        long now = System.currentTimeMillis();
        if (now - lastHolesMs < 3000) return;
        lastHolesMs = now;
        try {
            if (needStream(idx)) {
                Engine.get(this).logHoles(task, idx);
                if (task.hash != null && task.hash.equals(lastTrackerLogHash)) {
                    // 同一个任务只打一次 tracker 状态，免得日志刷满
                } else {
                    lastTrackerLogHash = task.hash;
                    Engine.get(this).logTrackers(task);
                }
            }
        } catch (Throwable ignored) {
        }
    }

    /** 所有跳转都从这里走一遍，出问题能看出是谁在跳 */
    private void seek(String why, long ms) {
        if (player == null) return;
        Diag.i("Player", "seek(" + why + ") -> " + ms);
        try {
            player.seekTo(ms);
        } catch (Throwable e) {
            Diag.i("Player", "seek(" + why + ") 失败：" + e);
        }
    }

    private String stateName(int st) {
        switch (st) {
            case Player.STATE_IDLE: return "IDLE";
            case Player.STATE_BUFFERING: return "BUFFERING";
            case Player.STATE_READY: return "READY";
            case Player.STATE_ENDED: return "ENDED";
            default: return String.valueOf(st);
        }
    }

    private long posSafe() {
        try {
            return player == null ? -1 : player.getCurrentPosition();
        } catch (Throwable e) {
            return -1;
        }
    }

    private long durSafe() {
        try {
            return player == null ? -1 : player.getDuration();
        } catch (Throwable e) {
            return -1;
        }
    }

    private static String clock(long ms) {
        long t = Math.max(0, ms) / 1000;
        long hh = t / 3600, mm = (t % 3600) / 60, ss = t % 60;
        return hh > 0 ? String.format(Locale.ROOT, "%d:%02d:%02d", hh, mm, ss)
                : String.format(Locale.ROOT, "%02d:%02d", mm, ss);
    }

    /** 当前正在播的视频文件：本地直开就是它自己，种子播放走引擎解析 */
    private File videoFile() {
        if (directFile != null) return directFile;
        return task != null ? Engine.get(this).localFile(task, idx) : null;
    }

    /** 电影库里点开本地文件：不走种子，直接播 */
    private void startDirect(File f) {
        player = newPlayer(false, false);
        playerView.setPlayer(player);
        player.setPlayWhenReady(true);
        attachPlayer(player, false, true);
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
        player = newPlayer(stream, false);
        playerView.setPlayer(player);
        player.setPlayWhenReady(true);
        attachPlayer(player, stream, false);
        player.setMediaItem(MediaItem.fromUri(mediaUri(stream)));
        player.prepare();
        Engine eng = Engine.get(this);
        eng.boostFile(task, idx);
        if (task != null) {
            // 全部丢给后台线程：界面线程里调 jlibtorrent/读磁盘会卡住点击
            eng.boostFileEdges(task, idx, 4L << 20, 4L << 20);
            eng.boostIndex(task, idx);
        }
        toast("只优先下载当前这一集，其它文件已暂停（任务页可恢复整包下载）");
        h.removeCallbacks(tick);
        h.post(tick);
    }

    /**
     * 统一的播放器：硬解失败自动换软解；声音按电影用法拿系统音频焦点、拔耳机暂停；
     * withoutAudio=true 时干脆不选音轨（音轨没有解码器时用）。
     */
    private ExoPlayer newPlayer(boolean stream, boolean withoutAudio) {
        // 系统解码器优先；声音（AC3/EAC3/DTS/TrueHD）和视频（HEVC 10bit / MPEG-2 等）
        // 硬解不支持时由 FFmpeg 软解兜上，视频软解可在设置里关掉
        DefaultRenderersFactory rf = new SoftMediaRenderersFactory(this,
                Sync.prefs(this).getBoolean("soft_video", true));
        DefaultTrackSelector ts = new DefaultTrackSelector(this);
        if (withoutAudio) {
            ts.setParameters(ts.buildUponParameters()
                    .setTrackTypeDisabled(C.TRACK_TYPE_AUDIO, true));
        }
        // 边下边播时缓冲别开太大：大文件（几十 G）按默认 50s 缓冲会吃掉可观内存
        DefaultLoadControl lc = new DefaultLoadControl.Builder()
                .setBufferDurationsMs(stream ? 12000 : 50000,
                        stream ? 60000 : 120000,
                        stream ? 2000 : 5000,
                        stream ? 4000 : 5000)
                // 回退缓冲只留 30 秒（边下边播）/ 2 分钟（本地），别一直往后攒
                .setBackBuffer(stream ? 30000 : 120000, true)
                .build();
        // 边下边播时服务端常要等几十秒才凑齐一片，ExoPlayer 默认读超时 8 秒就会自己放弃重试，
        // 于是表现成「黑屏 + 时不时重连」；这里把网络读超时放宽到 3 分钟。
        androidx.media3.datasource.DefaultHttpDataSource.Factory http =
                new androidx.media3.datasource.DefaultHttpDataSource.Factory()
                        .setConnectTimeoutMs(20000)
                        .setReadTimeoutMs(180000)
                        .setAllowCrossProtocolRedirects(true)
                        .setUserAgent("MagPlayer/2.6");
        androidx.media3.datasource.DefaultDataSource.Factory dsf =
                new androidx.media3.datasource.DefaultDataSource.Factory(this, http);
        androidx.media3.exoplayer.source.DefaultMediaSourceFactory msf =
                new androidx.media3.exoplayer.source.DefaultMediaSourceFactory(dsf);

        return new ExoPlayer.Builder(this, rf)
                .setTrackSelector(ts)
                .setLoadControl(lc)
                .setMediaSourceFactory(msf)
                .setAudioAttributes(new AudioAttributes.Builder()
                        .setUsage(C.USAGE_MEDIA)
                        .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE)
                        .build(), true)
                .setHandleAudioBecomingNoisy(true)
                .setWakeMode(stream ? C.WAKE_MODE_NETWORK : C.WAKE_MODE_LOCAL)
                .build();
    }

    /** 挂监听：解码失败兜底 + 轨道变化时探测音轨能力 + READY 后自动找字幕 */
    private void attachPlayer(ExoPlayer p, boolean stream, boolean direct) {
        playbackStartAt = System.currentTimeMillis();
        // media3 会在内部悄悄重试加载错误，不走 onPlayerError；这里记下来，才看得出“位置跳回 0”是谁引起的
        p.addAnalyticsListener(new androidx.media3.exoplayer.analytics.AnalyticsListener() {
            @Override
            public void onLoadError(androidx.media3.exoplayer.analytics.AnalyticsListener.EventTime t,
                                    androidx.media3.exoplayer.source.LoadEventInfo info,
                                    androidx.media3.exoplayer.source.MediaLoadData data,
                                    java.io.IOException e, boolean cancelled) {
                Diag.i("Player", "内部加载错误 cancelled=" + cancelled + " pos=" + t.currentPlaybackPositionMs
                        + " bytes=" + info.dataSpec.position + " err=" + e);
            }
        });
        try {
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < p.getRendererCount(); i++) {
                sb.append(p.getRenderer(i).getName());
                if (i + 1 < p.getRendererCount()) sb.append(", ");
            }
            android.util.Log.i("PlayerActivity", "渲染器：" + sb);
        } catch (Throwable ignored) {
        }
        p.addListener(new Player.Listener() {
            @Override
            public void onPlayerError(PlaybackException error) {
                Diag.i("Player", "出错 code=" + error.errorCode + " pos=" + posSafe()
                        + " retries=" + retries + " " + error.getMessage());
                handlePlaybackError(error, stream);
            }

            @Override
            public void onPlaybackStateChanged(int state) {
                Diag.i("Player", "状态=" + stateName(state) + " pos=" + posSafe()
                        + " dur=" + durSafe() + " stream=" + stream);
                if (state == Player.STATE_READY) logHolesSoon();
                if (state == Player.STATE_ENDED) {
                    onPlaybackEnded();
                } else if (state == Player.STATE_READY) {
                    applyResume();
                    if (!autoSubTried) {
                        autoSubTried = true;
                        if (direct) autoFindSubtitleBeside(directFile);
                        else autoFindSubtitle();
                    }
                }
            }

            // TODO(边下边播卡住，待修)：缺片时 ExoPlayer 会自己报一次 reason=SEEK 的
            //  newPos.positionMs=0（日志里没有我们发起的 seek，AnalyticsListener.onLoadError 也不触发），
            //  然后从 00:00 重新播。表现为「拖到某个位置后画面跳回开头」。
            //  待办：区分「用户拖动」和「播放器重置」——用户没碰进度条时，若发现位置被重置成 0
            //  且原来位置 >10s，就 seek 回 lastGoodPos，并用 waitStatus 说明正在等这一段。
            //  注意：空洞补上之前会反复跳，需要配合「没有可用来源」提示一起看。
            @Override
            public void onPositionDiscontinuity(Player.PositionInfo oldPos,
                                                Player.PositionInfo newPos, int reason) {
                if (reason == Player.DISCONTINUITY_REASON_SEEK && Diag.enabled()) {
                    Diag.i("Player", "跳转栈 " + where());
                }
                Diag.i("Player", "跳转 reason=" + reason + " " + oldPos.positionMs
                        + " -> " + newPos.positionMs);
                logHolesSoon();
                if (reason != Player.DISCONTINUITY_REASON_SEEK) return;
                seekAtMs = System.currentTimeMillis();
                seekToMs = Math.max(0, newPos.positionMs);
                seekHinted = false;
                lastDataHint = 0;
            }

            @Override
            public void onTracksChanged(Tracks tracks) {
                maybeDegradeUnsupportedAudio(tracks, stream);
                maybeProbeVideo(tracks);
            }
        });
    }

    private boolean endedHandled = false;

    /** 播完了：存进度、提示，能续下一集就续 */
    private void onPlaybackEnded() {
        if (endedHandled) return;
        endedHandled = true;
        try {
            report();
        } catch (Throwable ignored) {
        }
        if (task == null) {
            toast("播放结束");
            return;
        }
        Engine.get(this).nextVideo(task, idx, next -> {
            if (next == null) {
                toast("播放结束");
                return;
            }
            if (Sync.prefs(this).getBoolean("auto_next", true)) {
                toast("播放结束，3 秒后播下一集：" + next.name);
                h.postDelayed(() -> {
                    if (!isFinishing() && !isDestroyed()) playEpisode(next.idx);
                }, 3000);
            } else {
                new android.app.AlertDialog.Builder(this)
                        .setMessage("这一集播完了。下一个视频是：\n" + next.name)
                        .setPositiveButton("继续播放", (d, w) -> playEpisode(next.idx))
                        .setNegativeButton("先不", null)
                        .show();
            }
        });
    }

    /** 换一集：直接重启播放页，索引交给它自己处理 */
    private void playEpisode(int nextIdx) {
        Intent it = new Intent(this, PlayerActivity.class);
        it.putExtra("hash", task.hash);
        it.putExtra("idx", nextIdx);
        startActivity(it);
        finish();
    }

    /** 边下边播：数据还没到位就等一会儿从原位置续上 */
    private void retryAfterBuffer(PlaybackException error) {
        if (player == null) return;
        if (retries >= 25) {
            showFatal(error);
            return;
        }
        retries++;
        long pos = 0;
        try {
            pos = player.getCurrentPosition();
        } catch (Throwable ignored) {
        }
        final long resumeAt = Math.max(0, pos - 1000);
        Diag.i("Player", "数据没到，第 " + retries + " 次续播 pos=" + pos + " resumeAt=" + resumeAt);
        toast("数据还没下到，" + 3 + " 秒后自动续播（第 " + retries + " 次）");
        File f = Engine.get(this).localFile(task, idx);
        if (f == null) return;
        final boolean stream = needStream(idx);
        h.postDelayed(() -> {
            if (player == null) return;
            player.setMediaItem(MediaItem.fromUri(mediaUri(stream)));
            player.prepare();
            seek("重连续播", resumeAt);
            player.play();
        }, 3000);
    }

    // ---------- 解码失败：先救能救的，再报错 ----------

    /** 播放出错的总入口：数据没到就续播，音轨解不了就无声播，其它才算真失败 */
    private void handlePlaybackError(PlaybackException error, boolean stream) {
        int code = error.errorCode;
        boolean io = code >= PlaybackException.ERROR_CODE_IO_UNSPECIFIED
                && code <= PlaybackException.ERROR_CODE_IO_CLEARTEXT_NOT_PERMITTED;
        if (io && task != null) {
            retryAfterBuffer(error);
            return;
        }
        if (!audioMutedFallback && looksLikeAudioError(error)) {
            degradeToSilent(stream, "这条音轨手机解不了");
            return;
        }
        showFatal(error);
    }

    /** 20 秒还解析不出时长：给「继续等 / 换兼容模式」的选择，别让人干等黑屏 */
    private void askCompatWhileWaiting() {
        try {
            new android.app.AlertDialog.Builder(this)
                    .setTitle("还在等数据")
                    .setMessage("文件头/尾还没下到（边边下边播常见）。可以继续等，也可以先用兼容模式试试。")
                    .setPositiveButton("用兼容模式", (d, w) -> openCompatPlayer())
                    .setNegativeButton("继续等", null)
                    .show();
        } catch (Throwable ignored) {
        }
    }

    private void showFatal(PlaybackException error) {
        String m = error.getMessage() == null ? "" : error.getMessage();
        String hint;
        if (isContainerError(error)) {
            hint = "这个封装的容器本机还不支持（WMV / RMVB 常见），用桌面版打开试试";
        } else if (isIoError(error)) {
            // 读文件/读网络失败：多半是没给存储权限，或者文件被移走了
            hint = "读不到这个文件：检查「设置 → 应用 → 磁影 → 权限」里的视频/音频权限，"
                    + "或者确认文件还在原位置";
        } else if (looksLikeAudioError(error)) {
            hint = "这个音轨没有可用解码器（杜比 AC3/EAC3、DTS 常见），接功放直通或换片源";
        } else {
            hint = "这个视频编码手机可能不支持（HEVC 10bit / AV1 常见）";
        }
        toast("播放失败：" + (m.length() > 40 ? m.substring(0, 40) : m) + "\n" + hint);
        // 容器/编码搞不定时，给个「兼容模式」出口（libvlc 那套解码器能应付 WMV/RMVB/VC-1 等）
        if (isContainerError(error) || (!looksLikeAudioError(error) && !isIoError(error))) {
            new android.app.AlertDialog.Builder(this)
                    .setTitle("换成兼容模式试试？")
                    .setMessage("内置播放器打不开这个格式（WMV / RMVB / 老式编码常见）。"
                            + "兼容模式用的是另一套解码器，能播，但字幕只能读外挂的，进度照样记录。")
                    .setPositiveButton("用兼容模式", (d, w) -> openCompatPlayer())
                    .setNegativeButton("算了", null)
                    .show();
        }
    }

    /** 带着当前文件/种子信息跳到 libvlc 兼容播放页 */
    private void openCompatPlayer() {
        try {
            android.content.Intent it = new android.content.Intent(this, CompatPlayerActivity.class);
            if (task == null && directFile != null) {
                it.putExtra("path", directFile.getAbsolutePath());
                it.putExtra("name", directFile.getName());
                it.putExtra("size", directFile.length());
                it.putExtra("title", directFile.getName());
            } else if (task != null) {
                it.putExtra("hash", task.hash);
                it.putExtra("idx", idx);
                it.putExtra("title", task.title());
                it.putExtra("magnet", task.magnet);
                if (file != null) {
                    it.putExtra("name", file.name);
                    it.putExtra("size", file.size);
                }
            }
            startActivity(it);
            finish();
        } catch (Throwable e) {
            toast("兼容模式起不来：" + e.getMessage());
        }
    }

    /** 解析器认不出容器：ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED / Malformed */
    private static boolean isContainerError(PlaybackException e) {
        int c = e.errorCode;
        return c == PlaybackException.ERROR_CODE_PARSING_CONTAINER_UNSUPPORTED
                || c == PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED
                || c == PlaybackException.ERROR_CODE_PARSING_MANIFEST_UNSUPPORTED
                || c == PlaybackException.ERROR_CODE_PARSING_MANIFEST_MALFORMED;
    }

    /** ERROR_CODE_IO_*：读不到数据，不是编解码器的问题 */
    private static boolean isIoError(PlaybackException e) {
        int c = e.errorCode;
        return c >= PlaybackException.ERROR_CODE_IO_UNSPECIFIED
                && c <= PlaybackException.ERROR_CODE_IO_CLEARTEXT_NOT_PERMITTED;
    }

    /** 失败原因是不是出在音轨上（媒体库把 AudioSink / AudioTrack / 音频 mime 写进错误链） */
    private static boolean looksLikeAudioError(Throwable e) {
        for (int i = 0; i < 6 && e != null; i++) {
            String cls = e.getClass().getSimpleName();
            String msg = e.getMessage() == null ? "" : e.getMessage();
            if (cls.contains("Audio") || msg.contains("AudioSink") || msg.contains("AudioTrack")) return true;
            if (msg.contains("audio/ac3") || msg.contains("audio/eac3")
                    || msg.contains("audio/vnd.dts") || msg.contains("audio/true-hd")
                    || msg.contains("audio/x-ms-wma")) return true;
            Throwable next = e.getCause();
            if (next == e) break;
            e = next;
        }
        return false;
    }

    /** 音轨放不出来：重建成只放画面的播放器，进度不丢、画面继续 */
    private void degradeToSilent(boolean stream, String why) {
        if (audioMutedFallback) return;
        audioMutedFallback = true;
        long pos = 0;
        if (player != null) {
            try {
                pos = player.getCurrentPosition();
            } catch (Throwable ignored) {
            }
            playerView.setPlayer(null);
            player.release();
            player = null;
        }
        player = newPlayer(stream, true);
        playerView.setPlayer(player);
        attachPlayer(player, stream, directFile != null);
        try {
            player.setMediaItem(directFile != null
                    ? MediaItem.fromUri(Uri.fromFile(directFile))
                    : MediaItem.fromUri(mediaUri(stream)));
            player.prepare();
            seek("音轨降级", pos);
            player.setPlayWhenReady(true);   // 降级后直接接着放，别卡在暂停
        } catch (Throwable ignored) {
        }
        Diag.i("Player", "音轨降级为无声播放：" + why);
        ((TextView) findViewById(R.id.btnAudio)).setText("音轨 无声");
        toast(why + "，已切换成无声播放（杜比/DTS 需要手机或功放支持）");
    }

    /**
     * 起播时先探音轨：系统里根本没有对应解码器的（DTS、TrueHD、多数设备的 AC3/EAC3），
     * 与其播到一半报错，不如直接按无声播放，画面先看起来。
     */
    private void maybeDegradeUnsupportedAudio(Tracks tracks, boolean stream) {
        if (audioProbed || audioMutedFallback || tracks == null) return;
        int groups = 0, supported = 0;
        for (Tracks.Group g : tracks.getGroups()) {
            if (g.getType() != C.TRACK_TYPE_AUDIO) continue;
            for (int i = 0; i < g.length; i++) {
                groups++;
                Format f = g.getTrackFormat(i);
                if (f == null || hasDecoderFor(f)) supported++;
            }
        }
        if (groups == 0) return;   // 轨道还没解析出来，等下一次回调
        audioProbed = true;
        if (supported == 0) degradeToSilent(stream, "这个音轨手机没有解码器");
    }

    /** 系统 MediaCodec 里有没有能解这种音频的解码器 */
    private static boolean hasDecoderFor(Format f) {
        if (TextUtils.isEmpty(f.sampleMimeType)) return true;
        // FFmpeg 能解的音轨（杜比/DTS/TrueHD）也算“有解码器”，别再降级成无声
        try {
            if (io.github.anilbeesetti.nextlib.media3ext.ffdecoder.FfmpegLibrary
                    .supportsFormat(f.sampleMimeType)) {
                return true;
            }
        } catch (Throwable ignored) {
        }
        try {
            android.media.MediaCodecList list =
                    new android.media.MediaCodecList(android.media.MediaCodecList.REGULAR_CODECS);
            android.media.MediaFormat mf = new android.media.MediaFormat();
            mf.setString(android.media.MediaFormat.KEY_MIME, f.sampleMimeType);
            if (f.sampleRate > 0) mf.setInteger(android.media.MediaFormat.KEY_SAMPLE_RATE, f.sampleRate);
            if (f.channelCount > 0) mf.setInteger(android.media.MediaFormat.KEY_CHANNEL_COUNT, f.channelCount);
            return list.findDecoderForFormat(mf) != null;
        } catch (Throwable e) {
            return true;   // 探测本身失败就别折腾，交给播放器自己去试
        }
    }

    /**
     * 起播时先摸一下视频编码的底：
     * 硬解能解就不打扰；只能软解就提示一句“会发热”；两条路都没有就直说播不了，
     * 不用等播放器卡几秒再报“格式不支持”。
     */
    private void maybeProbeVideo(Tracks tracks) {
        if (videoProbed || tracks == null) return;
        Format vf = null;
        Tracks.Group vg = null;
        for (Tracks.Group g : tracks.getGroups()) {
            if (g.getType() != C.TRACK_TYPE_VIDEO) continue;
            if (g.length > 0) {
                vg = g;
                vf = g.getTrackFormat(0);
            }
            break;
        }
        // 没有任何渲染器认这条视频轨：WMV/老压缩/未知编码，直接说清楚，别让人盯着黑屏
        if (vg != null && !vg.isSupported()) {
            videoProbed = true;
            toast("本机播不了这个视频编码"
                    + (vf != null && !TextUtils.isEmpty(vf.sampleMimeType)
                    ? "：" + shortMime(vf.sampleMimeType) : "（WMV / 老式压缩常见）")
                    + "。建议用桌面版播放，或者换 H.264 / HEVC 的片源");
            return;
        }
        if (vf == null || TextUtils.isEmpty(vf.sampleMimeType)) return;
        videoProbed = true;
        if (hasPlatformDecoder(vf)) return;   // 硬解（或系统软解）能解，什么都不用说
        boolean ffmpeg = false;
        try {
            ffmpeg = io.github.anilbeesetti.nextlib.media3ext.ffdecoder.FfmpegLibrary
                    .supportsFormat(vf.sampleMimeType);
        } catch (Throwable ignored) {
        }
        boolean softOn = Sync.prefs(this).getBoolean("soft_video", true);
        if (ffmpeg && softOn) {
            toast("本机没有这个视频编码的硬解，已改用 CPU 软解，可能会发热");
        } else if (!ffmpeg) {
            toast("本机播不了这个视频编码：" + shortMime(vf.sampleMimeType)
                    + "。建议用桌面版播放，或者换 H.264 / HEVC 8bit 的片源");
        }
    }

    /** 只看系统（MediaCodec）能不能解，不看 FFmpeg */
    private static boolean hasPlatformDecoder(Format f) {
        if (TextUtils.isEmpty(f.sampleMimeType)) return true;
        try {
            android.media.MediaCodecList list =
                    new android.media.MediaCodecList(android.media.MediaCodecList.REGULAR_CODECS);
            android.media.MediaFormat mf = new android.media.MediaFormat();
            mf.setString(android.media.MediaFormat.KEY_MIME, f.sampleMimeType);
            if (f.width > 0) mf.setInteger(android.media.MediaFormat.KEY_WIDTH, f.width);
            if (f.height > 0) mf.setInteger(android.media.MediaFormat.KEY_HEIGHT, f.height);
            return list.findDecoderForFormat(mf) != null;
        } catch (Throwable e) {
            return true;
        }
    }

    private static String shortMime(String mime) {
        if (mime == null) return "未知格式";
        switch (mime) {
            case MimeTypes.VIDEO_AV1: return "AV1";
            case MimeTypes.VIDEO_VP9: return "VP9";
            case MimeTypes.VIDEO_VC1: return "VC-1";
            case MimeTypes.VIDEO_MPEG2: return "MPEG-2";
            case MimeTypes.VIDEO_H265: return "HEVC";
            default: return mime;
        }
    }

    // ---------- 边下边播：随播放位置挪动下载窗口 ----------

    /** 播了几秒还是没有视频输出：多半是编码/容器解不开，给一句明白话，别黑屏干等 */
    private long lastDataHint = 0;
    // 用户刚拖动过进度条：目标位置要是还没下到，立刻说一句“正在下这一段”，
    // 否则播放器一声不响地等片，看着就像拖完卡死了
    private long seekAtMs = 0;
    private long seekToMs = 0;
    private boolean seekHinted = false;

    /** 持续显示在播放器上的等待状态：没有来源时说清楚，不让用户以为卡死 */
    private void updateWaitStatus(long pos) {
        if (waitStatus == null || task == null) return;
        Engine.Snap sn = Engine.get(this).snapOf(task);
        String msg;
        if (sn != null && sn.peers == 0 && sn.dl < 4 * 1024) {
            msg = "这一段（" + clock(pos) + "）暂时没有可用来源，下载器仍在寻找，请稍候或换个时间点";
        } else if (sn != null) {
            msg = "这一段还没下完，正在补 · " + (sn.dl / 1024) + "KB/s · " + sn.peers + " 个源";
        } else {
            msg = "这一段还没下完，正在补";
        }
        waitStatus.setText(msg);
        waitStatus.setVisibility(android.view.View.VISIBLE);
        Diag.i("Player", "等待状态显示 pos=" + pos + " msg=" + msg);
    }

    private void clearWaitStatus() {
        if (waitStatus != null) waitStatus.setVisibility(android.view.View.GONE);
    }

    /** 边下边播时卡在“等数据”，给个明确提示，别让用户以为是卡死 */
    private void maybeDataHint() {
        if (player == null) return;
        int st = player.getPlaybackState();
        long pos = 0;
        long dur = 0;
        try {
            pos = player.getCurrentPosition();
            dur = player.getDuration();
        } catch (Throwable ignored) {
        }
        long now = System.currentTimeMillis();
        if (dur <= 0) {
            // 时长都还没解析出来：多半是 MP4 的 moov 索引在文件末尾，而末尾还没下到
            if (st == Player.STATE_BUFFERING && player.getPlayWhenReady()
                    && now - playbackStartAt > 6000 && now - lastDataHint > 12000) {
                lastDataHint = now;
                long[] pr = task != null ? Engine.get(this).fileProgress(task, idx) : null;
                String pct = (pr != null && pr[1] > 0)
                        ? String.format(java.util.Locale.CHINA, "%.1f%%", 100.0 * pr[0] / pr[1]) : "";
                toast("正在优先下载文件头/尾" + (pct.isEmpty() ? "" : "（" + pct + "）") + "，索引到就能播");
                if (!compatAsked && now - playbackStartAt > 20000) {
                    compatAsked = true;
                    askCompatWhileWaiting();
                }
            }
            return;
        }
        boolean waiting = st == Player.STATE_BUFFERING && player.getPlayWhenReady()
                && pos > 1000 && pos < dur - 2000;
        if (!waiting) {
            clearWaitStatus();
            return;
        }
        updateWaitStatus(pos);
        // 刚拖过进度条：优先说清“在给这一段时间补数据”，比泛泛的“等数据”有用
        boolean justSeeked = seekAtMs > 0 && !seekHinted && now - seekAtMs < 6000;
        if (justSeeked && now - seekAtMs < 1200) return;
        if (!justSeeked && now - lastDataHint < 15000) return;
        if (justSeeked) seekHinted = true;
        lastDataHint = now;
        String tail = "";
        boolean lonely = false;
        if (task != null) {
            Engine.Snap sn = Engine.get(this).snapOf(task);
            if (sn != null) {
                tail = " · " + (sn.dl / 1024) + "KB/s · " + sn.peers + " 个源";
                // 一个对端都没有时，所谓“正在下载”其实是干等，直说比让用户看着转圈好
                lonely = sn.peers == 0 && sn.dl < 4 * 1024;
            }
        }
        // 持续状态由 waitStatus 横幅负责，这里不再重复弹 toast
        if (!lonely) {
            toast(justSeeked
                    ? "正跳到 " + clock(pos) + "，这一段还没下完，正在补" + tail
                    : "这一段还没下完，正在补" + tail);
        }
    }

    private final Runnable boostSpeed = new Runnable() {
        @Override
        public void run() {
            if (locked || player == null) return;
            try {
                if (!speedBoostedIf) {
                    savedSpeed = player.getPlaybackParameters().speed;
                    speedBoostedIf = true;
                    player.setPlaybackParameters(new androidx.media3.common.PlaybackParameters(2f));
                    toast("长按 2× 速，松手恢复");
                }
            } catch (Throwable ignored) {
            }
        }
    };

    private void setLocked(boolean on) {
        locked = on;
        if (on) {
            setPanelOpen(false);
            playerView.setUseController(false);
            findViewById(R.id.topBar).setVisibility(android.view.View.GONE);
            toast("已锁定：长按画面 0.6 秒解锁");
        } else {
            playerView.setUseController(true);
            findViewById(R.id.topBar).setVisibility(android.view.View.VISIBLE);
            toast("已解锁");
        }
    }

    private void maybeWarnStall() {
        if (stallWarned || playbackStartAt <= 0 || player == null) return;
        if (System.currentTimeMillis() - playbackStartAt < 4500) return;
        String name = null;
        if (directFile != null) name = directFile.getName();
        else if (file != null) name = file.name;
        if (name == null || !Engine.isVideo(name)) return;      // 纯音频不管
        if (player.getVideoFormat() != null) return;            // 已经有画面了
        int st = player.getPlaybackState();
        if (st == Player.STATE_IDLE) return;
        // BUFFERING 也可能是“解不开所以永远等第一帧”，
        // 用“已经攒够 2 秒数据仍然没有画面格式”来区分“还在读”和“读到了但解不了”
        boolean hasData = st == Player.STATE_READY || st == Player.STATE_ENDED
                || player.getTotalBufferedDuration() > 2000000;
        if (!hasData) return;
        stallWarned = true;
        toast("这个视频本机解不开（老式编码或损坏），建议用桌面版播放");
    }

    private void maybeFocusWindow() {
        if (task == null || player == null || file == null || file.size <= 0) return;
        long now = System.currentTimeMillis();
        if (now - lastFocus < 4000) return;
        lastFocus = now;
        try {
            long dur = player.getDuration();
            long pos = player.getCurrentPosition();
            if (dur <= 0) return;
            long[] pr = Engine.get(this).fileProgress(task, idx);
            if (pr != null && pr[0] >= pr[1]) return;   // 已经下完整了
            double ratio = Math.max(0, Math.min(1, (double) pos / dur));
            long at = (long) (file.size * ratio);
            long from = Math.max(0, at - 2L * 1024 * 1024);
            long to = Math.min(file.size, at + 64L * 1024 * 1024);
            Engine.get(this).focusPlaybackWindow(task, idx, from, to);
        } catch (Throwable ignored) {
        }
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
            String txt = IoUtil.decodeText(IoUtil.readBytes(f));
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
            // 字幕编码五花八门：UTF-8 / GBK / GB18030 / Big5 / 带 BOM 的 UTF-16 都要能认
            String txt = IoUtil.decodeText(bo.toByteArray());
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
            IoUtil.writeTextAtomic(out, sb.toString());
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
        if (fsMode) {
            w.addFlags(android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN);
            setSystemBarsHidden(true);
            topBar.setVisibility(android.view.View.GONE);
            setPanelOpen(false);
            playerView.setControllerShowTimeoutMs(3000);
            playerView.showController();
            toast("全屏播放中：点画面出按钮，按返回键退出全屏");
        } else {
            w.clearFlags(android.view.WindowManager.LayoutParams.FLAG_FULLSCREEN);
            setSystemBarsHidden(false);
            topBar.setVisibility(android.view.View.VISIBLE);
            playerView.hideController();
        }
    }

    /** 隐藏/恢复系统栏；内容本身铺满整屏，靠 insets 让控件避开安全区 */
    private void setSystemBarsHidden(boolean hidden) {
        WindowInsetsControllerCompat c = WindowCompat.getInsetsController(getWindow(),
                getWindow().getDecorView());
        c.setSystemBarsBehavior(
                WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
        if (hidden) {
            c.hide(WindowInsetsCompat.Type.systemBars());
        } else {
            c.show(WindowInsetsCompat.Type.systemBars());
        }
    }

    // ---------------- 横竖屏切换 / 安全区适配 ----------------

    /** 内容铺满整屏（视频画到系统栏后面），顶部/底部控件按安全区 insets 内缩 */
    private void setupInsets() {
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        final View decor = getWindow().getDecorView();
        ViewGroup.MarginLayoutParams tlp = (ViewGroup.MarginLayoutParams) topBar.getLayoutParams();
        topBarBaseTop = tlp.topMargin;
        ViewGroup.MarginLayoutParams wlp =
                (ViewGroup.MarginLayoutParams) waitStatus.getLayoutParams();
        waitBaseTop = wlp.topMargin;
        ViewGroup.MarginLayoutParams tstlp =
                (ViewGroup.MarginLayoutParams) toastView.getLayoutParams();
        toastBaseTop = tstlp.topMargin;
        panelBasePadBottom = panel.getPaddingBottom();
        ViewCompat.setOnApplyWindowInsetsListener(decor, (v, insets) -> {
            Insets bars = insets.getInsets(WindowInsetsCompat.Type.systemBars()
                    | WindowInsetsCompat.Type.displayCutout());
            setTopMargin(topBar, topBarBaseTop + bars.top);
            setTopMargin(waitStatus, waitBaseTop + bars.top);
            setTopMargin(toastView, toastBaseTop + bars.top);
            panel.setPadding(panel.getPaddingLeft(), panel.getPaddingTop(),
                    panel.getPaddingRight(), panelBasePadBottom + bars.bottom);
            return insets;
        });
        ViewCompat.requestApplyInsets(decor);
        Diag.i("Player", "insets listener installed");
    }

    private void setTopMargin(View v, int top) {
        if (v == null) return;
        ViewGroup.LayoutParams lp = v.getLayoutParams();
        if (!(lp instanceof ViewGroup.MarginLayoutParams)) return;
        ViewGroup.MarginLayoutParams m = (ViewGroup.MarginLayoutParams) lp;
        if (m.topMargin == top) return;
        m.topMargin = top;
        v.setLayoutParams(m);
    }

    /** 竖屏时面板最多占屏幕高度一半，避免把视频全挡住；横屏收窄到 210dp */
    private void updatePanelHeight() {
        if (panelScroll == null) return;
        boolean portrait = getResources().getConfiguration().orientation
                == Configuration.ORIENTATION_PORTRAIT;
        float density = getResources().getDisplayMetrics().density;
        int minH = (int) (160 * density);
        int h = portrait
                ? (int) (getResources().getDisplayMetrics().heightPixels * 0.45f)
                : (int) (210 * density);
        if (h < minH) h = minH;
        ViewGroup.LayoutParams lp = panelScroll.getLayoutParams();
        if (lp != null && lp.height != h) {
            lp.height = h;
            panelScroll.setLayoutParams(lp);
        }
        Diag.i("Player", "panel height=" + h + " portrait=" + portrait);
        // 面板开着时把高度/位置跟着刷一遍（转屏后不能还压在控制条上）
        if (panel != null && panel.getVisibility() == View.VISIBLE) setPanelOpen(true);
    }

    /** 开/收底部面板。打开时整体上移，给播放控制条（进度条/时间）留出位置，别把控制条压住 */
    private void setPanelOpen(boolean open) {
        if (panel == null) return;
        panel.setVisibility(open ? View.VISIBLE : View.GONE);
        ViewGroup.LayoutParams lp = panel.getLayoutParams();
        if (!(lp instanceof ViewGroup.MarginLayoutParams)) return;
        boolean portrait = getResources().getConfiguration().orientation
                == Configuration.ORIENTATION_PORTRAIT;
        int gap = open
                ? (int) ((portrait ? 112 : 84) * getResources().getDisplayMetrics().density)
                : 0;
        ViewGroup.MarginLayoutParams m = (ViewGroup.MarginLayoutParams) lp;
        if (m.bottomMargin != gap) {
            m.bottomMargin = gap;
            panel.setLayoutParams(m);
            Diag.i("Player", "panel open=" + open + " bottomMargin=" + gap);
        }
    }

    /** 点一下在「锁横屏 / 锁竖屏」之间切换；当前跟随系统时先切到与当前方向相反的一边 */
    private void toggleOrientation() {
        int cur = getRequestedOrientation();
        int actual = getResources().getConfiguration().orientation;
        int target;
        if (cur == ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE) {
            target = ActivityInfo.SCREEN_ORIENTATION_PORTRAIT;
        } else if (cur == ActivityInfo.SCREEN_ORIENTATION_PORTRAIT) {
            target = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE;
        } else if (actual == Configuration.ORIENTATION_LANDSCAPE) {
            target = ActivityInfo.SCREEN_ORIENTATION_PORTRAIT;
        } else {
            target = ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE;
        }
        Diag.i("Player", "toggleOrientation cur=" + cur + " actual=" + actual + " -> " + target);
        try {
            setRequestedOrientation(target);
        } catch (Throwable e) {
            Diag.i("Player", "setRequestedOrientation failed: " + e);
        }
        // 记住这次选择，下次进播放页直接应用
        SharedPreferences.Editor e = Sync.prefs(this).edit();
        e.putInt(PREF_ORIENT, target);
        e.apply();
        syncOrientButton();
        // 没有真的转屏时（比如本来就是横屏再锁横屏）也把面板高度刷一下
        h.postDelayed(this::updatePanelHeight, 300);
    }

    /** 恢复上次锁定的方向；没有记录就保持跟随系统 */
    private void applySavedOrientation() {
        int saved = Sync.prefs(this).getInt(PREF_ORIENT,
                ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED);
        if (saved != ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                && saved != ActivityInfo.SCREEN_ORIENTATION_PORTRAIT) {
            Diag.i("Player", "orientation follow system, saved=" + saved);
            return;
        }
        Diag.i("Player", "apply saved orientation=" + saved + " current="
                + getResources().getConfiguration().orientation);
        try {
            setRequestedOrientation(saved);
        } catch (Throwable e) {
            Diag.i("Player", "apply saved orientation failed: " + e);
        }
    }

    /** 按钮文案 = 点一下会锁到的方向：已是横屏锁定时显示「▯ 竖屏」，否则显示「⛶ 横屏」 */
    private void syncOrientButton() {
        if (btnOrient == null) return;
        int cur = getRequestedOrientation();
        boolean nextLandscape;
        if (cur == ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE) {
            nextLandscape = false;
        } else if (cur == ActivityInfo.SCREEN_ORIENTATION_PORTRAIT) {
            nextLandscape = true;
        } else {
            nextLandscape = getResources().getConfiguration().orientation
                    != Configuration.ORIENTATION_LANDSCAPE;
        }
        btnOrient.setText(nextLandscape ? "横屏" : "竖屏");
        Diag.i("Player", "orient button text=" + btnOrient.getText()
                + " requested=" + cur);
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        Diag.i("Player", "onConfigurationChanged orientation=" + newConfig.orientation
                + " requested=" + getRequestedOrientation()
                + " playing=" + (player != null && player.isPlaying())
                + " pos=" + (player != null ? player.getCurrentPosition() : -1));
        syncOrientButton();
        updatePanelHeight();
        ViewCompat.requestApplyInsets(getWindow().getDecorView());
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
        // 退出播放页恢复跟随系统，别把方向锁泄漏给别的界面（下次进页再用偏好恢复）
        try {
            if (getRequestedOrientation() != ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED) {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED);
                Diag.i("Player", "onDestroy reset requestedOrientation=UNSPECIFIED");
            }
        } catch (Throwable e) {
            Diag.i("Player", "onDestroy reset orientation failed: " + e);
        }
        super.onDestroy();
    }
}