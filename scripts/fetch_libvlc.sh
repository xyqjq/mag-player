#!/usr/bin/env bash
# 拉 libvlc AAR 并去掉它的 aar-metadata（原版声明 minCompileSdk=36，本工程 compileSdk 33）。
# 只构建时才需要，所以没进 git；dist 的源码包也不含它，体积太大。
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/android/app/libs/libvlc-all-3.7.8.aar"
VER=3.7.8
URL="https://repo1.maven.org/maven2/org/videolan/android/libvlc-all/$VER/libvlc-all-$VER.aar"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

if [ -f "$DEST" ]; then
  echo "已存在：$DEST"
  exit 0
fi

echo "下载 libvlc $VER（约 88MB）…"
curl -L --retry 3 --retry-delay 2 -o "$TMP/libvlc.aar" "$URL" || {
  echo "下载失败。可以先用 Android Studio/Gradle 解析一次 org.videolan.android:libvlc-all:$VER，"
  echo "再从 ~/.gradle/caches/modules-2/files-2.1/org.videolan.android/libvlc-all/$VER/ 里拷出 aar。"
  exit 1
}

( cd "$TMP" && mkdir x && cd x && unzip -q ../libvlc.aar \
  && rm -f META-INF/com/android/build/gradle/aar-metadata.properties \
  && zip -qr ../libvlc-nometa.aar . )
mkdir -p "$(dirname "$DEST")"
cp "$TMP/libvlc-nometa.aar" "$DEST"
echo "完成：$DEST（$(du -h "$DEST" | cut -f1)）"
