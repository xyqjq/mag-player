package com.magnet.cinema.standalone;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.Charset;
import java.nio.charset.CharsetDecoder;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;

/** 小工具：读写文本（避开 API 26 才有的 Files），以及字幕这类「编码不确定」的文本识别 */
public final class IoUtil {

    public static String readText(File f) {
        byte[] data = readBytes(f);
        return data == null ? null : new String(data, StandardCharsets.UTF_8);
    }

    /** 读成字节数组，读不到返回 null */
    public static byte[] readBytes(File f) {
        if (f == null || !f.exists()) return null;
        FileInputStream in = null;
        try {
            in = new FileInputStream(f);
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
            return bo.toByteArray();
        } catch (Throwable e) {
            return null;
        } finally {
            try {
                if (in != null) in.close();
            } catch (Exception ignored) {
            }
        }
    }

    /**
     * 字幕这种文本没法假定编码：先看 BOM，再按候选编码各解一遍，挑「像中文」的那个。
     * 只按顺序硬试不行 —— GB18030 几乎什么字节都能解出字来，会把 Big5 字幕糊成乱码，
     * 所以这里给每种候选打分：常用汉字/ASCII/中文标点加分，私用区、生僻扩展区、Latin 补充减分。
     */
    private static final String FREQ =
            "的了是我你他不在有这那就都说要来会着没看好对可也很个上到下中大为以子生能过时们出己成事";

    public static String decodeText(byte[] d) {
        if (d == null || d.length == 0) return "";
        int n = d.length;
        // 1) BOM 最可靠，直接按标注的编码解
        if (n >= 3 && (d[0] & 0xFF) == 0xEF && (d[1] & 0xFF) == 0xBB && (d[2] & 0xFF) == 0xBF) {
            return new String(d, 3, n - 3, StandardCharsets.UTF_8);
        }
        if (n >= 2 && (d[0] & 0xFF) == 0xFF && (d[1] & 0xFF) == 0xFE) {
            return new String(d, 2, n - 2, StandardCharsets.UTF_16LE);
        }
        if (n >= 2 && (d[0] & 0xFF) == 0xFE && (d[1] & 0xFF) == 0xFF) {
            return new String(d, 2, n - 2, StandardCharsets.UTF_16BE);
        }
        // 2) 无 BOM 的 UTF-16：一半字节是 0 就是它
        int evenZero = 0, oddZero = 0, sample = Math.min(n, 4096);
        for (int i = 0; i < sample; i++) {
            if (d[i] == 0) {
                if ((i & 1) == 0) evenZero++;
                else oddZero++;
            }
        }
        if (sample > 8 && (oddZero > sample / 4 || evenZero > sample / 4)) {
            String s = strictDecode(d, oddZero >= evenZero ? StandardCharsets.UTF_16LE
                    : StandardCharsets.UTF_16BE);
            if (s != null) return s;
        }
        // 3) 候选编码逐个严格解，按「像不像中文」打分取最高
        String best = null;
        int bestScore = Integer.MIN_VALUE;
        for (String name : new String[]{"UTF-8", "GB18030", "Big5"}) {
            String s;
            try {
                s = strictDecode(d, Charset.forName(name));
            } catch (Throwable e) {
                continue;
            }
            if (s == null) continue;
            int sc = score(s);
            if (sc > bestScore) {
                bestScore = sc;
                best = s;
            }
        }
        if (best != null && bestScore > 0) return best;
        // 4) 都不像，宽松解 GB18030，至少别崩
        try {
            return new String(d, Charset.forName("GB18030"));
        } catch (Throwable e) {
            return new String(d, StandardCharsets.UTF_8);
        }
    }

    /** 给解出来的文本打「中文可能性」分 */
    private static int score(String s) {
        int sc = 0;
        int lim = Math.min(s.length(), 200000);
        for (int i = 0; i < lim; i++) {
            char ch = s.charAt(i);
            if (ch < 0x80) {
                if (ch >= 0x20 || ch == '\n' || ch == '\r' || ch == '\t') sc += 1;
                continue;
            }
            if (FREQ.indexOf(ch) >= 0) {
                sc += 6;
            } else if (ch >= 0x4E00 && ch <= 0x9FFF) {
                sc += 2;            // 常用汉字区
            } else if (ch >= 0x3000 && ch <= 0x303F) {
                sc += 2;            // 中文标点
            } else if (ch >= 0xFF00 && ch <= 0xFF65) {
                sc += 1;            // 全角标点
            } else if (ch == 0xFFFD) {
                sc -= 20;           // 替换字符，说明解错了
            } else if (ch >= 0xE000 && ch <= 0xF8FF) {
                sc -= 10;           // 私用区
            } else if (ch >= 0x3400 && ch <= 0x4DBF) {
                sc -= 6;            // 扩展 A 生僻字，多半是解错
            } else if (ch >= 0x0080 && ch <= 0x00FF) {
                sc -= 4;            // Latin 补充，中文字幕里基本不出现
            }
        }
        return sc;
    }

    /** 严格解码：有非法/不完整字节就返回 null，用来判断「这段字节像不像这个编码」 */
    private static String strictDecode(byte[] d, Charset cs) {
        try {
            CharsetDecoder dec = cs.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT);
            CharBuffer cb = dec.decode(ByteBuffer.wrap(d));
            return cb.toString();
        } catch (Throwable e) {
            return null;
        }
    }

    public static boolean writeText(File f, String s) {
        FileOutputStream fo = null;
        try {
            fo = new FileOutputStream(f);
            fo.write(s.getBytes(StandardCharsets.UTF_8));
            return true;
        } catch (Throwable e) {
            return false;
        } finally {
            try {
                if (fo != null) fo.close();
            } catch (Exception ignored) {
            }
        }
    }

    public static void deleteRecursive(File f) {
        if (f == null || !f.exists()) return;
        File[] cs = f.listFiles();
        if (cs != null) for (File c : cs) deleteRecursive(c);
        //noinspection ResultOfMethodCallIgnored
        f.delete();
    }
}
