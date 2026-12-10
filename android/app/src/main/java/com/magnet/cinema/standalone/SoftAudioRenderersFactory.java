package com.magnet.cinema.standalone;

import android.content.Context;
import android.os.Handler;

import androidx.annotation.Nullable;
import androidx.media3.exoplayer.DefaultRenderersFactory;
import androidx.media3.exoplayer.Renderer;
import androidx.media3.exoplayer.audio.AudioRendererEventListener;
import androidx.media3.exoplayer.audio.AudioSink;
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector;

import java.util.ArrayList;

import io.github.anilbeesetti.nextlib.media3ext.ffdecoder.FfmpegAudioRenderer;

/**
 * 在系统 MediaCodec 之后再加一个 FFmpeg 音频软解渲染器。
 *
 * <p>手机没有 AC3/EAC3/DTS/TrueHD 的硬解或系统软解时，MediaCodec 那条路会报“不支持”，
 * 音轨就会掉到这里的 FFmpeg 上，用 CPU 解成 PCM 再交给 AudioSink 出声。
 * 视频还是走 MediaCodec 硬解，不受影响。
 */
public class SoftAudioRenderersFactory extends DefaultRenderersFactory {

    public SoftAudioRenderersFactory(Context context) {
        super(context);
        // 硬解初始化失败时允许退到系统软解
        setEnableDecoderFallback(true);
    }

    @Override
    protected void buildAudioRenderers(Context context,
                                       int extensionRendererMode,
                                       MediaCodecSelector mediaCodecSelector,
                                       boolean enableDecoderFallback,
                                       @Nullable AudioSink audioSink,
                                       Handler eventHandler,
                                       AudioRendererEventListener eventListener,
                                       ArrayList<Renderer> out) {
        super.buildAudioRenderers(context, extensionRendererMode, mediaCodecSelector,
                enableDecoderFallback, audioSink, eventHandler, eventListener, out);
        try {
            out.add(new FfmpegAudioRenderer(eventHandler, eventListener));
        } catch (Throwable ignored) {
            // 某些 ABI 上没有打包 libmedia3ext.so 时静默跳过，退回原来的行为
        }
    }
}
