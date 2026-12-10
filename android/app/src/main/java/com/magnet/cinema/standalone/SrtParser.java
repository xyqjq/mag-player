package com.magnet.cinema.standalone;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** SRT / WebVTT 字幕解析，顺便去掉常见 HTML 标签 */
public final class SrtParser {

    public static class Cue {
        public long start;  // ms
        public long end;    // ms
        public String text = "";
    }

    private static final Pattern TIME = Pattern.compile(
            "(\\d{1,2}):(\\d{2}):(\\d{2})[,.](\\d{1,3})\\s*-->\\s*(\\d{1,2}):(\\d{2}):(\\d{2})[,.](\\d{1,3})");

    public static List<Cue> parse(String raw) {
        List<Cue> out = new ArrayList<>();
        if (raw == null) return out;
        raw = raw.replace("\r\n", "\n").replace('\r', '\n');
        if (raw.startsWith("\uFEFF")) raw = raw.substring(1);
        String[] lines = raw.split("\n");
        int i = 0;
        while (i < lines.length) {
            String line = lines[i].trim();
            Matcher m = TIME.matcher(line);
            if (!m.find()) {
                i++;
                continue;
            }
            Cue c = new Cue();
            c.start = toMs(m.group(1), m.group(2), m.group(3), m.group(4));
            c.end = toMs(m.group(5), m.group(6), m.group(7), m.group(8));
            StringBuilder sb = new StringBuilder();
            i++;
            while (i < lines.length) {
                String s = lines[i].trim();
                if (s.isEmpty()) break;
                if (TIME.matcher(s).find()) break;
                if (sb.length() > 0) sb.append('\n');
                sb.append(s);
                i++;
            }
            c.text = clean(sb.toString());
            if (c.end > c.start) out.add(c);
        }
        return out;
    }

    private static long toMs(String h, String m, String s, String ms) {
        long hh = Long.parseLong(h);
        long mm = Long.parseLong(m);
        long ss = Long.parseLong(s);
        long mmm = Long.parseLong(ms);
        if (ms.length() == 1) mmm *= 100;
        else if (ms.length() == 2) mmm *= 10;
        return ((hh * 60 + mm) * 60 + ss) * 1000 + mmm;
    }

    private static final Pattern TAG = Pattern.compile("<[^>]*>");

    private static String clean(String s) {
        if (s == null) return "";
        String r = TAG.matcher(s).replaceAll("");
        r = r.replace("{\\an8}", "").replaceAll("\\{\\\\[^}]*\\}", "");
        r = r.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">");
        return r.trim();
    }
}