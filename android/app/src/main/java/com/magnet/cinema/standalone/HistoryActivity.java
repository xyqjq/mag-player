package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.content.Intent;
import android.os.Bundle;
import android.text.TextUtils;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public class HistoryActivity extends AppCompatActivity {

    private final List<HistoryStore.Item> rows = new ArrayList<>();
    private BaseAdapter adapter;
    private TextView empty, syncInfo;
    private final SimpleDateFormat fmt = new SimpleDateFormat("MM-dd HH:mm", Locale.ROOT);

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_history);
        empty = findViewById(R.id.empty);
        syncInfo = findViewById(R.id.syncInfo);
        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnClear).setOnClickListener(v -> confirmClear());
        findViewById(R.id.btnSettings).setOnClickListener(v ->
                startActivity(new Intent(this, SettingsActivity.class)));
        findViewById(R.id.btnSync).setOnClickListener(v -> {
            Toast.makeText(this, "正在同步…", Toast.LENGTH_SHORT).show();
            doSync();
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
                        : getLayoutInflater().inflate(R.layout.item_history, parent, false);
                HistoryStore.Item it = rows.get(position);
                ((TextView) v.findViewById(R.id.hName)).setText(
                        TextUtils.isEmpty(it.name) ? it.task : it.name);
                String meta = it.percent() + "% · " + formatDur(it.pos) + " / " + formatDur(it.dur)
                        + " · " + fmt.format(new Date(it.updated * 1000L));
                ((TextView) v.findViewById(R.id.hMeta)).setText(meta);
                return v;
            }
        };
        list.setAdapter(adapter);
        list.setOnItemClickListener((parent, view, position, id) -> open(rows.get(position)));

        updateSyncInfo();
    }

    @Override
    protected void onResume() {
        super.onResume();
        load();
        updateSyncInfo();
    }

    private void load() {
        rows.clear();
        rows.addAll(HistoryStore.get(this).list());
        adapter.notifyDataSetChanged();
        empty.setVisibility(rows.isEmpty() ? View.VISIBLE : View.GONE);
    }

    private void updateSyncInfo() {
        if (Sync.configured(this)) {
            String url = Sync.prefs(this).getString(Sync.K_URL, "");
            syncInfo.setText("同步已配置：" + (url.length() > 42 ? url.substring(0, 42) + "…" : url));
        } else {
            syncInfo.setText("还没配置同步（点「同步设置」填 WebDAV 地址，可与 PC 版共用同一份记录）");
        }
    }

    private void open(HistoryStore.Item it) {
        Task t = Engine.get(this).find(it.key);
        if (t == null) {
            new AlertDialog.Builder(this)
                    .setTitle("本机没有这个任务")
                    .setMessage("这条记录来自其他设备。把磁力链接重新加到本机就能继续看：\n\n"
                            + (TextUtils.isEmpty(it.magnet) ? "（这条记录没带磁力链接）" : it.magnet))
                    .setPositiveButton("知道了", null)
                    .show();
            return;
        }
        Intent i = new Intent(this, PlayerActivity.class);
        i.putExtra("hash", t.hash);
        i.putExtra("idx", it.idx);
        startActivity(i);
    }

    private void confirmClear() {
        new AlertDialog.Builder(this)
                .setTitle("清空本机记录")
                .setMessage("只清空这台手机的记录，云端和其他设备的记录不受影响。")
                .setPositiveButton("清空", (d, w) -> {
                    HistoryStore.get(this).clear();
                    load();
                })
                .setNegativeButton("取消", null)
                .show();
    }

    private void doSync() {
        Sync.sync(this, (ok, msg) -> runOnUiThread(() -> {
            Toast.makeText(this, msg, Toast.LENGTH_LONG).show();
            load();
        }));
    }

    private static String formatDur(double sec) {
        long s = Math.max(0, Math.round(sec));
        long m = s / 60;
        long hh = m / 60;
        if (hh > 0) return String.format(Locale.ROOT, "%d:%02d:%02d", hh, m % 60, s % 60);
        return String.format(Locale.ROOT, "%d:%02d", m, s % 60);
    }
}