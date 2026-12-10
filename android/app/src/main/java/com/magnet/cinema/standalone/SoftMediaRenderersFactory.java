package com.magnet.cinema.standalone;

import android.content.Context;
import android.os.Handler;

import androidx.annotation.Nullable;
import androidx.media3.exoplayer.DefaultRenderersFactory;
import androidx.media3.exoplayer.Renderer;
import androidx.media3.exoplayer.audio.AudioRendererEventListener;
import androidx.media3.exoplayer.audio.AudioSink;
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector;
import androidx.media3.exoplayer.video.VideoRendererEventListener;

import java.util.ArrayList;

import io.github.anilbeesetti.nextlib.media3ext.ffdecoder.FfmpegAudioRenderer;
import io.github.anilbeesetti.nextlib.media3ext.ffdecoder.FfmpegVideoRenderer;

/**
 * 在系统 MediaCodec 之后追加 FFmpeg 渲染器：
 *
 * <ul>
 *   <li>音频：AC3/EAC3/DTS/TrueHD 这类手机没有解码器的音轨，用 CPU 解成 PCM 出声；</li>
 *   <li>视频（可关）：HEVC 10bit、MPEG-2 这类系统硬解不了的编码，用 CPU 软解出画面。</li>
 * </ul>
 *
 * 渲染器顺序很重要：MediaCodec 排在前面，能硬解就走硬解，硬解不支持/初始化失败才落到 FFmpeg，
 * 所以日常片源不会白白吃 CPU。
 */
public class SoftMediaRenderersFactory extends DefaultRenderersFactory {

    private final boolean softVideo;

    public SoftMediaRenderersFactory(Context context, boolean softVideo) {
        super(context);
        this.softVideo = softVideo;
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

    @Override
    protected void buildVideoRenderers(Context context,
                                       int extensionRendererMode,
                                       MediaCodecSelector mediaCodecSelector,
                                       boolean enableDecoderFallback,
                                       Handler eventHandler,
                                       VideoRendererEventListener eventListener,
                                       long allowedVideoJoiningTimeMs,
                                       ArrayList<Renderer> out) {
        super.buildVideoRenderers(context, extensionRendererMode, mediaCodecSelector,
                enableDecoderFallback, eventHandler, eventListener, allowedVideoJoiningTimeMs, out);
        if (!softVideo) return;
        try {
            out.add(new FfmpegVideoRenderer(allowedVideoJoiningTimeMs, eventHandler, eventListener,
                    50));
        } catch (Throwable ignored) {
        }
    }
}
