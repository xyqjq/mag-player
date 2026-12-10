package com.magnet.cinema.standalone;

import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

public class FilesActivity extends AppCompatActivity {

    private Engine engine;
    private Task task;
    private final List<Engine.FileRow> rows = new ArrayList<>();
    /** 每个文件「索引好了没有」，决定能不能直接开播 */
    private final java.util.Map<Integer, Engine.IndexInfo> indexStates = new java.util.HashMap<>();
    private BaseAdapter adapter;
    private TextView sub;
    private final Handler h = new Handler(Looper.getMainLooper());
    private boolean loaded = false;

    private final Runnable poll = new Runnable() {
        @Override
        public void run() {
            if (!loaded) loadFiles();
            updateSub();
            refreshIndexes();
            h.postDelayed(this, 3000);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_files);
        engine = Engine.get(this);
        String hash = getIntent().getStringExtra("hash");
        task = engine.find(hash);
        if (task != null) {
            bindTask();
        } else {
            retryBind(0);
        }
    }

    /**
     * 冷启动时任务列表可能还没从磁盘读完，find() 会先返回 null。
     * 以前这里直接 finish()，用户从播放页回来就会莫名退回任务列表（还伴随"点了没反应"）。
     * 现在多等两秒再判「任务不存在」。
     */
    private void retryBind(final int n) {
        task = engine.find(getIntent().getStringExtra("hash"));
        if (task != null) {
            bindTask();
            return;
        }
        if (n < 12) {
            h.postDelayed(() -> retryBind(n + 1), 250);
        } else {
            Toast.makeText(this, "任务不存在了", Toast.LENGTH_SHORT).show();
            finish();
        }
    }

    private void bindTask() {
        ((TextView) findViewById(R.id.title)).setText(task.title());
        sub = findViewById(R.id.sub);
        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnRestoreAll).setOnClickListener(v -> {
            engine.restoreAll(task);
            ((TextView) findViewById(R.id.hint)).setText("已恢复整包下载：所有文件都会开始下载");
            Toast.makeText(this, "已恢复整包下载", Toast.LENGTH_SHORT).show();
        });

        ListView list = findViewById(R.id.list);
        adapter = new BaseAdapter() {
            @Override
            public int getCount() {
                return rows.size();
            }

            @Override
            public Object getItem(int position) {
                return rows.get(position);
            }

            @Override
            public long getItemId(int position) {
                return position;
            }

            @Override
            public View getView(int position, View convert, ViewGroup parent) {
                View v = convert != null ? convert
                        : getLayoutInflater().inflate(R.layout.item_file, parent, false);
                Engine.FileRow r = rows.get(position);
                ((TextView) v.findViewById(R.id.fName)).setText(r.name);
                String tag = r.video ? "▶ 视频" : "文件";
                String meta = tag + " · " + Engine.sizeText(r.size);
                if (r.video) {
                    Engine.IndexInfo ii = indexStates.get(r.idx);
                    if (ii != null && !ii.label().isEmpty()) {
                        meta += " · " + ii.label();
                    } else {
                        meta += " · 点一下直接播放";
                    }
                }
                ((TextView) v.findViewById(R.id.fMeta)).setText(meta);
                return v;
            }
        };
        list.setAdapter(adapter);
        list.setOnItemClickListener((parent, view, position, id) -> {
            Engine.FileRow r = rows.get(position);
            if (!r.video) {
                Toast.makeText(this, "这个不是视频文件", Toast.LENGTH_SHORT).show();
                return;
            }
            Engine.IndexInfo ii = indexStates.get(r.idx);
            if (ii != null && !ii.canPlay()) {
                // 索引还没到 / 开头没下到：先把该抢的片提到最前，别让人进去看黑屏
                engine.boostIndex(task, r.idx);
                if (ii.kind == Engine.IndexInfo.HEAD) {
                    engine.boostFileEdges(task, r.idx, 2L << 20, 0);
                }
                Toast.makeText(this, ii.label() + "，先优先补索引，好了就能播",
                        Toast.LENGTH_SHORT).show();
                return;
            }
            Intent i = new Intent(this, PlayerActivity.class);
            i.putExtra("hash", task.hash);
            i.putExtra("idx", r.idx);
            startActivity(i);
        });
    }

    @Override
    protected void onResume() {
        super.onResume();
        loadFiles();
        h.removeCallbacks(poll);
        h.post(poll);
    }

    @Override
    protected void onPause() {
        super.onPause();
        h.removeCallbacks(poll);
    }

    private void loadFiles() {
        engine.filesOf(task, list -> {
            if (list == null || list.isEmpty()) return;
            loaded = true;
            rows.clear();
            rows.addAll(list);
            adapter.notifyDataSetChanged();
            ((TextView) findViewById(R.id.hint)).setText("点视频文件即可播放，播放时会自动优先下载这个文件");
        });
    }

    private void refreshIndexes() {
        for (Engine.FileRow r : rows) {
            if (!r.video) continue;
            final int idx = r.idx;
            engine.indexInfoAsync(task, idx, info -> {
                indexStates.put(idx, info);
                if (adapter != null) adapter.notifyDataSetChanged();
            });
        }
    }

    private void updateSub() {
        Engine.Snap s = engine.snapOf(task);
        sub.setText(String.format(Locale.ROOT, "%s · %s · %.1f%% · %s 个文件",
                s.state, Engine.rateText(s.dl), s.progress * 100, rows.size()));
        if (!loaded && rows.isEmpty()) {
            ((TextView) findViewById(R.id.hint)).setText("还在获取资源信息，拿到后会列出里面的文件…");
        }
    }
}