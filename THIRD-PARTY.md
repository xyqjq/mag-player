# 第三方组件与许可

这个仓库打包进 APK 的第三方二进制和库，来源与许可如下。分发（含 Gitee Release 附件）时请保留本文件。

## FFmpeg 6.0（LGPL v3 或更高）

- 位置：`android/app/libs/nextlib-media3ext-0.5.0.aar` 内的 `jni/*/libavcodec.so`、`libavutil.so`、`libswresample.so`、`libswscale.so`
- 许可：**LGPL version 3 or later**（`libavcodec.so` 内 license 串为 `LGPL version 3 or later`；configure 带 `--enable-version3`，无 `--enable-gpl`、无 `--enable-nonfree`）
- 来源：JitPack 构建的 nextlib 预编译产物（NDK 25.2，arm64-v8a / armeabi-v7a，API 21）
- 对应源码：FFmpeg 6.0，<https://ffmpeg.org/releases/ffmpeg-6.0.tar.xz>
- 构建参数（取自 `libavutil.so` 内的 configure 串）：
  `--enable-shared --disable-static --disable-programs --disable-everything --enable-parsers --enable-demuxers --enable-swresample --enable-avformat --enable-libvpx --enable-version3 --enable-mbedtls --disable-asm`
  启用的解码器：vorbis opus flac alac pcm_mulaw pcm_alaw mp3 amr(nb/wb) aac ac3 eac3 dca mlp truehd h264 hevc mpeg2video mpegvideo libvpx_vp8 libvpx_vp9
- 义务：我们未修改 FFmpeg 源码，动态链接这些 `.so`；分发时需附带本说明与 LGPLv3 全文，并提供上述源码获取方式（或有效书面要约）。
- LGPLv3 全文：<https://www.gnu.org/licenses/lgpl-3.0.txt>

## nextlib-media3ext 0.5.0（Apache-2.0）

- 作者：anilbeesetti/nextlib，<https://github.com/anilbeesetti/nextlib>
- 作用：给 media3 提供 `FfmpegAudioRenderer` / `FfmpegLibrary` 等 Java 封装
- 许可：Apache License 2.0，<https://www.apache.org/licenses/LICENSE-2.0>

## 其他随包依赖

| 组件 | 许可 |
| --- | --- |
| AndroidX Media3 1.1.1 | Apache-2.0 |
| jlibtorrent 1.2.0.18（libtorrent-rasterbar + Boost） | BSD-3-Clause |
| libvpx（FFmpeg 内静态链接） | BSD-3-Clause |
| mbedTLS（FFmpeg 内静态链接） | Apache-2.0 |

## libvlc（org.videolan.android:libvlc-all 3.7.8）

- 位置：`android/app/libs/libvlc-all-3.7.8.aar`（原版 AAR 声明 minCompileSdk=36，本工程 compileSdk 33，
  故移除 `META-INF/com/android/build/gradle/aar-metadata.properties` 后内置）。
- 许可：**LGPLv2.1 or later**（libvlc / VLC for Android 的 libvlc 部分）。
- 源码：<https://code.videolan.org/videolan/vlc-android>、<https://code.videolan.org/videolan/vlc>
- 使用方式：动态链接、未修改其代码；仅作为内置播放器的「兼容模式」兜底。
- 注意：其内置的 FFmpeg 部分配置以 VLC 官方为准，分发时需一并遵守 LGPL 条款（提供源码地址、允许替换）。
