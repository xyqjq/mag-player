package com.magnet.cinema.standalone;

import android.content.Context;

import java.io.File;
import java.io.RandomAccessFile;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** 崩溃日志：写进 files/crash.log，最多留 64KB，设置页「关于」里能看 */
public class CrashLog {

    private static final String FILE = "crash.log";
    private static final long MAX = 64 * 1024;

    public static void install(final Context context) {
        final Context app = context.getApplicationContext();
        final Thread.UncaughtExceptionHandler prev = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((t, e) -> {
            try {
                write(app, t, e);
            } catch (Throwable ignored) {
            }
            if (prev != null) prev.uncaughtException(t, e);
        });
    }

    private static synchronized void write(Context app, Thread t, Throwable e) {
        try {
            File f = new File(app.getFilesDir(), FILE);
            StringBuilder sb = new StringBuilder();
            sb.append("==== ").append(new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.ROOT)
                    .format(new Date())).append("  v").append(Updater.version(app)).append('\n');
            sb.append("thread: ").append(t.getName()).append('\n');
            sb.append(android.util.Log.getStackTraceString(e)).append('\n');
            Appendable out;
            if (f.length() > MAX) {
                // 太长了就只保留后半段
                byte[] all = IoUtil.readBytes(f);
                int keep = (int) (MAX / 2);
                byte[] tail = new byte[keep];
                System.arraycopy(all, Math.max(0, all.length - keep), tail, 0, keep);
                IoUtil.writeTextAtomic(f, new String(tail, "UTF-8"));
            }
            java.io.FileOutputStream fo = new java.io.FileOutputStream(f, true);
            try {
                fo.write(sb.toString().getBytes("UTF-8"));
                fo.flush();
            } finally {
                fo.close();
            }
        } catch (Throwable ignored) {
        }
    }

    /** 读最近一次崩溃记录；没有就返回 null */
    public static String read(Context c) {
        File f = new File(c.getFilesDir(), FILE);
        if (!f.exists() || f.length() == 0) return null;
        byte[] all = IoUtil.readBytes(f);
        String s = new String(all, java.nio.charset.StandardCharsets.UTF_8);
        return s.length() > 6000 ? s.substring(s.length() - 6000) : s;
    }
}
