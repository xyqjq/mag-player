package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.GridView;
import android.widget.ImageView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;

import java.io.File;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** 电影库：海报墙，收藏 / 已下载 / 下载中 / 本地 */
public class LibraryActivity extends AppCompatActivity {

    private final List<MovieLib.Item> all = new ArrayList<>();
    private final List<MovieLib.Item> shown = new ArrayList<>();
    private GridView grid;
    private TextView empty, sub;
    private String filter = "all";
    private Adapter adapter;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ExecutorService covers = Executors.newFixedThreadPool(2);

    private final ActivityResultLauncher<String[]> picker =
            registerForActivityResult(new ActivityResultContracts.OpenDocument(), uri -> {
                if (uri == null) return;
                try {
                    String p = uri.getPath();
                    MovieLib.addLocal(this, p == null ? uri.toString() : p);
                    toast("已加入电影库");
                    load();
                } catch (Throwable e) {
                    toast("添加失败：" + e.getMessage());
                }
            });

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setContentView(R.layout.activity_movie_library);
        grid = findViewById(R.id.grid);
        empty = findViewById(R.id.empty);
        sub = findViewById(R.id.subTitle);
        adapter = new Adapter();
        grid.setAdapter(adapter);
        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnAddLocal).setOnClickListener(v -> pick());
        findViewById(R.id.tabAll).setOnClickListener(v -> setFilter("all"));
        findViewById(R.id.tabDone).setOnClickListener(v -> setFilter("done"));
        findViewById(R.id.tabDoing).setOnClickListener(v -> setFilter("doing"));
        findViewById(R.id.tabLocal).setOnClickListener(v -> setFilter("local"));
        findViewById(R.id.tabFav).setOnClickListener(v -> setFilter("fav"));
        grid.setOnItemClickListener((p, v, pos, id) -> open(shown.get(pos)));
        grid.setOnItemLongClickListener((p, v, pos, id) -> {
            menu(shown.get(pos));
            return true;
        });
        load();
        askMediaPermissionIfNeeded();
    }

    // ---------- 存储权限：没授权就引导，别让用户看着空列表发愣 ----------

    private boolean hasMediaPerm() {
        if (android.os.Build.VERSION.SDK_INT < 33) {
            return checkSelfPermission(android.Manifest.permission.READ_EXTERNAL_STORAGE)
                    == android.content.pm.PackageManager.PERMISSION_GRANTED;
        }
        return checkSelfPermission("android.permission.READ_MEDIA_VIDEO")
                == android.content.pm.PackageManager.PERMISSION_GRANTED;
    }

    private void askMediaPermissionIfNeeded() {
        if (hasMediaPerm()) return;
        if (Sync.prefs(this).getBoolean("media_perm_asked", false)) {
            // 已经问过一次了，只在空列表上提示，不反复弹
            return;
        }
        new android.app.AlertDialog.Builder(this)
                .setTitle("电影库需要读取视频")
                .setMessage("要扫到手机里的片子，需要「照片和视频」权限。只读取视频文件，不会上传。")
                .setPositiveButton("去授权", (d, w) -> request())
                .setNegativeButton("以后再说", null)
                .show();
        Sync.prefs(this).edit().putBoolean("media_perm_asked", true).apply();
    }

    private void request() {
        String[] perms = android.os.Build.VERSION.SDK_INT < 33
                ? new String[]{android.Manifest.permission.READ_EXTERNAL_STORAGE}
                : new String[]{"android.permission.READ_MEDIA_VIDEO", "android.permission.READ_MEDIA_AUDIO"};
        requestPermissions(perms, 21);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] granted) {
        super.onRequestPermissionsResult(code, perms, granted);
        if (code != 21) return;
        boolean ok = granted.length > 0;
        for (int g : granted) if (g != android.content.pm.PackageManager.PERMISSION_GRANTED) ok = false;
        if (ok) {
            load();
            toast("已授权，正在扫描本地视频");
        } else {
            toast("没授权就扫不到本地视频；想开的话去系统设置里给「MagPlayer」开权限");
            try {
                startActivity(new android.content.Intent(
                        android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        android.net.Uri.parse("package:" + getPackageName())));
            } catch (Throwable ignored) {
            }
        }
    }

    private void pick() {
        try {
            picker.launch(new String[]{"video/*"});
        } catch (Throwable e) {
            toast("打不开选择器：" + e.getMessage());
        }
    }

    private void setFilter(String f) {
        filter = f;
        int[][] ids = {{R.id.tabAll}, {R.id.tabDone}, {R.id.tabDoing}, {R.id.tabLocal}, {R.id.tabFav}};
        String[] keys = {"all", "done", "doing", "local", "fav"};
        for (int i = 0; i < keys.length; i++) {
            TextView tv = findViewById(ids[i][0]);
            tv.setBackgroundResource(keys[i].equals(f) ? R.drawable.bg_primary : R.drawable.bg_btn);
        }
        apply();
    }

    private void load() {
        MovieLib.buildAsync(this, list -> {
            all.clear();
            all.addAll(list);
            apply();
        });
    }

    private void apply() {
        shown.clear();
        for (MovieLib.Item it : all) {
            if ("done".equals(filter) && !it.complete) continue;
            if ("doing".equals(filter) && (it.complete || it.localOnly)) continue;
            if ("local".equals(filter) && !it.localOnly) continue;
            if ("fav".equals(filter) && !it.fav) continue;
            shown.add(it);
        }
        adapter.notifyDataSetChanged();
        empty.setVisibility(shown.isEmpty() ? View.VISIBLE : View.GONE);
        if (shown.isEmpty() && !hasMediaPerm()) {
            empty.setText("还没有读取视频的权限\n点这里去授权，授权后会自动扫描");
            empty.setOnClickListener(v -> request());
        } else {
            empty.setOnClickListener(null);
        }
        grid.setVisibility(shown.isEmpty() ? View.GONE : View.VISIBLE);
        sub.setText(String.format(Locale.ROOT, "共 %d 部 · 已下载 %d 部 · 收藏 %d 部",
                all.size(), count(true), count(false)));
    }

    private int count(boolean done) {
        int n = 0;
        for (MovieLib.Item it : all) {
            if (done && it.complete) n++;
            if (!done && it.fav) n++;
        }
        return n;
    }

    private void open(MovieLib.Item it) {
        if (!it.fav && it.file != null && it.file.exists()) {
            Intent i = new Intent(this, PlayerActivity.class);
            if (it.localOnly || it.hash == null || it.hash.isEmpty()) {
                i.putExtra("path", it.file.getAbsolutePath());
            } else {
                i.putExtra("hash", it.hash);
                i.putExtra("idx", it.idx);
            }
            startActivity(i);
            return;
        }
        if (it.fav && it.magnet != null && it.magnet.startsWith("magnet:")) {
            Engine.get(this).add(it.magnet, err -> {
                if (err != null) toast("加入失败：" + err);
                else toast("已加入下载列表，下一点就能看了");
            });
            return;
        }
        toast("这部还没有文件，也没有可用的磁力");
    }

    private void menu(final MovieLib.Item it) {
        final List<String> ops = new ArrayList<>();
        ops.add(it.fav ? "取消收藏" : "收藏");
        if (it.magnet != null && it.magnet.startsWith("magnet:") && (it.file == null || !it.file.exists()))
            ops.add("加入下载列表");
        if (it.file != null && it.file.exists()) ops.add("复制文件名");
        if (it.localOnly) ops.add("从电影库移除");
        new AlertDialog.Builder(this)
                .setTitle(it.title)
                .setItems(ops.toArray(new String[0]), (d, which) -> {
                    String op = ops.get(which);
                    if ("收藏".equals(op) || "取消收藏".equals(op)) {
                        MovieLib.toggleFav(this, it.title, it.magnet);
                        load();
                    } else if ("加入下载列表".equals(op)) {
                        Engine.get(this).add(it.magnet, err -> {
                            if (err != null) toast("加入失败：" + err);
                            else toast("已加入下载列表");
                        });
                    } else if ("复制文件名".equals(op)) {
                        android.content.ClipboardManager cm = (android.content.ClipboardManager)
                                getSystemService(CLIPBOARD_SERVICE);
                        if (cm != null) cm.setPrimaryClip(
                                android.content.ClipData.newPlainText("name", it.file.getName()));
                        toast("文件名已复制");
                    } else if ("从电影库移除".equals(op)) {
                        MovieLib.removeLocal(this, it.file.getAbsolutePath());
                        load();
                    }
                })
                .show();
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show();
    }

    private class Adapter extends BaseAdapter {
        @Override
        public int getCount() {
            return shown.size();
        }

        @Override
        public Object getItem(int i) {
            return shown.get(i);
        }

        @Override
        public long getItemId(int i) {
            return i;
        }

        @Override
        public View getView(int pos, View v, ViewGroup parent) {
            if (v == null) v = LayoutInflater.from(LibraryActivity.this)
                    .inflate(R.layout.item_movie, parent, false);
            MovieLib.Item it = shown.get(pos);
            TextView title = v.findViewById(R.id.title);
            TextView meta = v.findViewById(R.id.meta);
            TextView badge = v.findViewById(R.id.badge);
            TextView letter = v.findViewById(R.id.letter);
            ImageView poster = v.findViewById(R.id.poster);

            title.setText(it.title);
            letter.setText(it.title.isEmpty() ? "?" : it.title.substring(0, 1));
            if (it.fav && (it.file == null || !it.file.exists())) {
                badge.setText("收藏");
                meta.setText("未下载");
            } else if (it.localOnly) {
                badge.setText("本地");
                meta.setText(MovieLib.sizeText(it.size));
            } else if (it.complete) {
                badge.setText("已下载");
                meta.setText(MovieLib.sizeText(it.size));
            } else {
                long pct = it.size > 0 ? it.done * 100 / it.size : 0;
                badge.setText(pct + "%");
                meta.setText("下载中 · " + MovieLib.sizeText(it.size));
            }

            poster.setImageBitmap(null);
            poster.setTag(it.id);
            File cv = MovieLib.coverFile(LibraryActivity.this, it);
            if (cv.exists() && cv.length() > 1024) {
                Bitmap bmp = BitmapFactory.decodeFile(cv.getAbsolutePath());
                if (bmp != null) poster.setImageBitmap(bmp);
            } else if (it.file != null && it.file.exists()) {
                covers.execute(() -> {
                    File made = MovieLib.makeCover(LibraryActivity.this, it);
                    if (made == null) return;
                    final Bitmap bmp = BitmapFactory.decodeFile(made.getAbsolutePath());
                    if (bmp == null) return;
                    ui.post(() -> {
                        if (it.id.equals(poster.getTag())) poster.setImageBitmap(bmp);
                    });
                });
            }
            return v;
        }
    }
}