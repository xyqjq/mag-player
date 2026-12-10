package com.magnet.cinema.standalone;

import android.content.Context;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * 调试日志：真机上 logcat 经常被别家的日志冲爆（拉不到自己的行），排查边下边播时
 * 关键状态写进 files/diag.log，adb run-as 直接 cat 出来看。只在 debug 包启用，最多留 128KB。
 */
public class Diag {

    private static final String FILE = "diag.log";
    private static final long MAX = 128 * 1024;
    private static Context app;
    private static boolean on = false;

    public static void init(Context c) {
        app = c.getApplicationContext();
        try {
            on = (app.getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        } catch (Throwable e) {
            on = false;
        }
        if (on) {
            try {
                new File(app.getFilesDir(), FILE).delete();
            } catch (Throwable ignored) {
            }
        }
    }

    public static boolean enabled() {
        return on;
    }

    public static void d(String tag, String msg) {
        Log.d(tag, msg);
        write(tag, msg);
    }

    public static void i(String tag, String msg) {
        Log.i(tag, msg);
        write(tag, msg);
    }

    private static synchronized void write(String tag, String msg) {
        if (!on || app == null) return;
        try {
            File f = new File(app.getFilesDir(), FILE);
            if (f.length() > MAX) f.delete();
            StringBuilder sb = new StringBuilder();
            sb.append(new SimpleDateFormat("HH:mm:ss.SSS", Locale.ROOT).format(new Date()))
                    .append(' ').append(tag).append(": ").append(msg).append('\n');
            FileOutputStream fo = new FileOutputStream(f, true);
            try {
                fo.write(sb.toString().getBytes("UTF-8"));
                fo.flush();
            } finally {
                fo.close();
            }
        } catch (Throwable ignored) {
        }
    }
}
