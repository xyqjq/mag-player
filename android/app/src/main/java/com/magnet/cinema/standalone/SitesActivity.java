package com.magnet.cinema.standalone;

import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.appcompat.app.AppCompatActivity;

import java.util.ArrayList;
import java.util.List;

/** 资源库：影视站 / 字幕站两个分组，可带片名一键搜索 */
public class SitesActivity extends AppCompatActivity {

    private final List<Sites.Site> rows = new ArrayList<>();
    private BaseAdapter adapter;
    private TextView empty;
    private TextView tabMovie, tabSub;
    private EditText edKeyword;
    private String kind = "movie";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_sites);

        kind = getIntent().getStringExtra("kind");
        if (!"sub".equals(kind)) kind = "movie";
        String q = getIntent().getStringExtra("q");

        empty = findViewById(R.id.empty);
        edKeyword = findViewById(R.id.edKeyword);
        tabMovie = findViewById(R.id.tabMovie);
        tabSub = findViewById(R.id.tabSub);

        findViewById(R.id.btnBack).setOnClickListener(v -> finish());
        findViewById(R.id.btnAdd).setOnClickListener(v -> edit(null));
        findViewById(R.id.btnSearch).setOnClickListener(v -> searchCurrent());
        tabMovie.setOnClickListener(v -> switchKind("movie"));
        tabSub.setOnClickListener(v -> switchKind("sub"));

        if (q != null && !q.isEmpty()) {
            edKeyword.setText(Sites.cleanKeyword(q));
        }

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
                        : getLayoutInflater().inflate(R.layout.item_site, parent, false);
                Sites.Site s = rows.get(position);
                ((TextView) v.findViewById(R.id.sName)).setText(
                        s.name.isEmpty() ? s.url : s.name);
                ((TextView) v.findViewById(R.id.sUrl)).setText(
                        s.search == null || s.search.isEmpty() ? s.url : s.search);
                TextView note = v.findViewById(R.id.sNote);
                String hint = s.note == null ? "" : s.note;
                if (hint.isEmpty()) {
                    note.setVisibility(View.GONE);
                } else {
                    note.setVisibility(View.VISIBLE);
                    note.setText(hint);
                }
                return v;
            }
        };
        list.setAdapter(adapter);
        list.setOnItemClickListener((p, v, pos, id) -> openSite(rows.get(pos)));
        list.setOnItemLongClickListener((p, v, pos, id) -> {
            more(rows.get(pos));
            return true;
        });

        switchKind(kind);
    }

    private void switchKind(String k) {
        kind = k;
        tabMovie.setBackgroundResource("movie".equals(k) ? R.drawable.bg_pill_on : R.drawable.bg_pill);
        tabSub.setBackgroundResource("sub".equals(k) ? R.drawable.bg_pill_on : R.drawable.bg_pill);
        tabMovie.setTextColor("movie".equals(k) ? 0xFF8FC0FF : 0xFF93A6BD);
        tabSub.setTextColor("sub".equals(k) ? 0xFF8FC0FF : 0xFF93A6BD);
        load();
    }

    private void load() {
        rows.clear();
        rows.addAll(Sites.load(this, kind));
        adapter.notifyDataSetChanged();
        empty.setVisibility(rows.isEmpty() ? View.VISIBLE : View.GONE);
        empty.setText("sub".equals(kind)
                ? "还没加字幕站\n\n点右上角「+ 添加网址」，\n添加后可以拿片名一键搜索字幕"
                : "还没加影视站\n\n点右上角「+ 添加网址」，\n把常用的站点存进来，一点就进");
    }

    private void openSite(Sites.Site s) {
        String url = Sites.searchUrl(s, edKeyword.getText().toString());
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(Sites.fixUrl(url))));
            if ("sub".equals(kind)) {
                Toast.makeText(this, "下好字幕后，用「文件」或播放器里的「选择字幕」挂上去",
                        Toast.LENGTH_LONG).show();
            } else {
                Toast.makeText(this, "复制到磁力链接后，切回本 App 会自动提示一键添加",
                        Toast.LENGTH_LONG).show();
            }
        } catch (Throwable e) {
            Toast.makeText(this, "打不开这个网址：" + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private void searchCurrent() {
        String kw = edKeyword.getText().toString().trim();
        if (kw.isEmpty()) {
            Toast.makeText(this, "先在输入框写片名关键字", Toast.LENGTH_SHORT).show();
            return;
        }
        if (rows.isEmpty()) {
            Toast.makeText(this, "这个分组还没有站点", Toast.LENGTH_SHORT).show();
            return;
        }
        // 有搜索模板的站点：全部打开会太多，这里打开第一个可搜的
        for (Sites.Site s : rows) {
            if (s.search != null && !s.search.isEmpty()) {
                openSite(s);
                return;
            }
        }
        Toast.makeText(this, "这些站点没填搜索模板，可以直接点开站点进去找",
                Toast.LENGTH_LONG).show();
    }

    private void more(Sites.Site s) {
        new AlertDialog.Builder(this)
                .setTitle(s.name.isEmpty() ? s.url : s.name)
                .setItems(new String[]{"打开", "编辑", "删除"}, (d, w) -> {
                    if (w == 1) {
                        edit(s);
                    } else if (w == 2) {
                        List<Sites.Site> all = Sites.load(this);
                        all.remove(s);
                        Sites.save(this, all);
                        load();
                    } else {
                        openSite(s);
                    }
                })
                .show();
    }

    /** 新增 / 编辑站点 */
    private void edit(Sites.Site site) {
        final Sites.Site target = site == null ? new Sites.Site() : site;
        if (site == null) target.kind = kind;

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad / 2, pad, 0);

        final TextView kindBtn = new TextView(this);
        kindBtn.setPadding(pad / 2, pad / 2, pad / 2, pad / 2);
        kindBtn.setGravity(Gravity.CENTER_VERTICAL);
        kindBtn.setTextSize(13);
        final Runnable paint = () -> kindBtn.setText("movie".equals(target.kind)
                ? "类型：影视站（点这里切换成字幕站）"
                : "类型：字幕站（点这里切换成影视站）");
        paint.run();
        kindBtn.setTextColor(0xFF3D8BFD);
        kindBtn.setOnClickListener(v -> {
            target.kind = "movie".equals(target.kind) ? "sub" : "movie";
            paint.run();
        });

        final EditText edName = new EditText(this);
        edName.setHint("名称，例如：某某影视 / 字幕库");
        edName.setInputType(InputType.TYPE_CLASS_TEXT);
        final EditText edUrl = new EditText(this);
        edUrl.setHint("网址 https://...");
        edUrl.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        final EditText edSearch = new EditText(this);
        edSearch.setHint("搜索模板（可空），例如 https://站点/search?q={q}");
        edSearch.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        final EditText edNote = new EditText(this);
        edNote.setHint("备注（可选），例如：需要登录");
        edNote.setInputType(InputType.TYPE_CLASS_TEXT);

        box.addView(kindBtn);
        box.addView(edName);
        box.addView(edUrl);
        box.addView(edSearch);
        box.addView(edNote);

        edName.setText(target.name);
        edUrl.setText(target.url);
        edSearch.setText(target.search);
        edNote.setText(target.note);

        new AlertDialog.Builder(this)
                .setTitle(site == null ? "添加站点" : "编辑站点")
                .setView(box)
                .setPositiveButton("保存", (d, w) -> {
                    String url = Sites.fixUrl(edUrl.getText().toString());
                    if (url.isEmpty()) {
                        Toast.makeText(this, "网址不能为空", Toast.LENGTH_SHORT).show();
                        return;
                    }
                    target.url = url;
                    target.name = edName.getText().toString().trim();
                    target.search = edSearch.getText().toString().trim();
                    target.note = edNote.getText().toString().trim();
                    List<Sites.Site> all = Sites.load(this);
                    if (site == null) all.add(0, target);
                    Sites.save(this, all);
                    switchKind(target.kind == null ? "movie" : target.kind);
                })
                .setNegativeButton("取消", null)
                .show();
    }
}