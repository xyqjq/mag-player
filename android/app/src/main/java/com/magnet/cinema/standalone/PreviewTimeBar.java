package com.magnet.cinema.standalone;

import android.content.Context;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.util.AttributeSet;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.PopupWindow;
import android.widget.TextView;

import androidx.media3.common.C;
import androidx.media3.ui.DefaultTimeBar;
import androidx.media3.ui.TimeBar;

/**
 * 播放页进度条：在 media3 默认 DefaultTimeBar 之上加了「拖动预览」。
 * <p>
 * 拖动/点击进度条时，在进度条上方浮出一个小气泡，显示目标时间（如 12:34）以及该位置是否已经缓存：
 * 目标位置 <= 当前缓冲位置显示「已缓存」，否则显示「需下载」。
 * <p>
 * 松手才 seek 的行为由 PlayerControlView 默认实现负责（它自己也注册了 OnScrubListener，
 * 只在 onScrubStop 里 seek），这里不碰播放器，只做显示。
 */
public class PreviewTimeBar extends DefaultTimeBar implements TimeBar.OnScrubListener {

    /** 拖动预览气泡 */
    private PopupWindow previewWindow;
    private TextView previewText;

    /** 自己记录时长/缓冲位置，用于判断目标位置是否已缓存（DefaultTimeBar 没有对应 getter） */
    private long durationMs = C.TIME_UNSET;
    private long bufferedMs = C.TIME_UNSET;
    private boolean scrubbing = false;

    public PreviewTimeBar(Context context) {
        this(context, null);
    }

    public PreviewTimeBar(Context context, AttributeSet attrs) {
        this(context, attrs, 0);
    }

    public PreviewTimeBar(Context context, AttributeSet attrs, int defStyleAttr) {
        super(context, attrs, defStyleAttr);
        addListener(this);
        Diag.i("Player", "PreviewTimeBar created");
    }

    @Override
    public void setDuration(long duration) {
        durationMs = duration;
        super.setDuration(duration);
    }

    @Override
    public void setBufferedPosition(long bufferedPosition) {
        bufferedMs = bufferedPosition;
        super.setBufferedPosition(bufferedPosition);
    }

    @Override
    public void onScrubStart(TimeBar timeBar, long position) {
        scrubbing = true;
        Diag.i("Player", "time bar scrub start at " + position + "ms");
        showPreview(position);
    }

    @Override
    public void onScrubMove(TimeBar timeBar, long position) {
        if (!scrubbing) return;
        showPreview(position);
    }

    @Override
    public void onScrubStop(TimeBar timeBar, long position, boolean canceled) {
        scrubbing = false;
        Diag.i("Player", "time bar scrub stop at " + position + "ms, canceled=" + canceled);
        dismissPreview();
    }

    /** 浮出/更新目标时间气泡 */
    private void showPreview(long positionMs) {
        if (getWidth() <= 0) return;
        if (previewText == null) previewText = createPreviewText();
        if (previewWindow == null) {
            previewWindow = new PopupWindow(previewText,
                    android.view.ViewGroup.LayoutParams.WRAP_CONTENT,
                    android.view.ViewGroup.LayoutParams.WRAP_CONTENT);
            previewWindow.setFocusable(false);
            previewWindow.setTouchable(false);
            previewWindow.setOutsideTouchable(false);
            previewWindow.setClippingEnabled(false);
        }
        long target = Math.max(0, positionMs);
        boolean cached = isCached(target);
        previewText.setText(clock(target) + "  " + (cached ? "已缓存" : "需下载"));
        previewText.measure(View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED),
                View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED));
        int pw = previewText.getMeasuredWidth();
        int ph = previewText.getMeasuredHeight();
        if (pw <= 0 || ph <= 0) return;

        int[] loc = new int[2];
        getLocationOnScreen(loc);
        // 目标位置在进度条上的横向坐标：按 已播/时长 比例映射到条宽
        int barW = Math.max(1, getWidth() - getPaddingLeft() - getPaddingRight());
        float ratio = 0f;
        if (durationMs > 0) {
            ratio = Math.min(1f, Math.max(0f, target / (float) durationMs));
        }
        int px = getPaddingLeft() + (int) (barW * ratio);
        int screenW = getResources().getDisplayMetrics().widthPixels;
        int x = loc[0] + px - pw / 2;
        x = Math.max(loc[0], Math.min(x, loc[0] + getWidth() - pw));
        if (x < 0) x = 0;
        if (x + pw > screenW) x = Math.max(0, screenW - pw);
        int y = loc[1] - ph - dp(6);
        if (y < 0) y = dp(4);
        if (!previewWindow.isShowing()) {
            previewWindow.showAtLocation(this, Gravity.NO_GRAVITY, x, y);
        } else {
            previewWindow.update(x, y, -1, -1);
        }
    }

    private void dismissPreview() {
        if (previewWindow != null && previewWindow.isShowing()) {
            try {
                previewWindow.dismiss();
            } catch (Throwable ignored) {
            }
        }
    }

    private TextView createPreviewText() {
        TextView tv = new TextView(getContext());
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f);
        tv.setTextColor(Color.WHITE);
        tv.setGravity(Gravity.CENTER);
        tv.setPadding(dp(10), dp(6), dp(10), dp(6));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xE6000000);
        bg.setCornerRadius(dp(8));
        tv.setBackground(bg);
        return tv;
    }

    /** 目标位置是否已缓存：微留 1 秒余量，避免刚好卡在边界上误报「需下载」 */
    private boolean isCached(long targetMs) {
        if (bufferedMs == C.TIME_UNSET || bufferedMs <= 0) return false;
        if (durationMs > 0 && bufferedMs >= durationMs - 1000) return true;
        return targetMs <= bufferedMs + 1000;
    }

    private int dp(int v) {
        return (int) TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v,
                getResources().getDisplayMetrics());
    }

    /** 和播放页其它地方一致的时长格式：超过 1 小时是 HH:MM:SS，否则 MM:SS */
    private static String clock(long ms) {
        if (ms < 0) ms = 0;
        long total = ms / 1000;
        long h = total / 3600;
        long m = (total % 3600) / 60;
        long s = total % 60;
        if (h > 0) return String.format(java.util.Locale.ROOT, "%d:%02d:%02d", h, m, s);
        return String.format(java.util.Locale.ROOT, "%02d:%02d", m, s);
    }

    @Override
    protected void onDetachedFromWindow() {
        scrubbing = false;
        dismissPreview();
        super.onDetachedFromWindow();
    }
}
