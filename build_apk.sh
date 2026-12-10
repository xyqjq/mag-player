#!/usr/bin/env bash
# 一键构建安卓版：签名 APK → dist/mag-player-<版本>.apk
#
# 用法：
#   ./build_apk.sh            # 构建 release（有 keystore.properties 就自动签名）
#   ./build_apk.sh debug      # 构建 debug 包
#
# 需要：JDK 17、Android SDK（platform 33 + build-tools 34）、Gradle 8.x。
# 签名口令来自 android/keystore.properties（不入库，格式见 keystore.properties.example）。
set -euo pipefail
cd "$(dirname "$0")"

BUILD_TYPE="$(echo "${1:-release}" | tr "[:upper:]" "[:lower:]")"
VERSION="$(tr -d '[:space:]' < VERSION)"
OUT_DIR="dist"
APK_NAME="mag-player-${VERSION}.apk"

# ---- JDK 17 ----
find_jdk17() {
  if [ -n "${JAVA_HOME:-}" ] && "$JAVA_HOME/bin/java" -version 2>&1 | grep -q 'version "17'; then
    echo "$JAVA_HOME"; return
  fi
  for c in "$HOME"/android-tools/jdk-17*/Contents/Home \
           /Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home \
           /Applications/Android\ Studio.app/Contents/jbr/Contents/Home; do
    [ -x "$c/bin/java" ] || continue
    if "$c/bin/java" -version 2>&1 | grep -q 'version "17'; then echo "$c"; return; fi
  done
  if command -v /usr/libexec/java_home >/dev/null 2>&1; then
    local h; h=$(/usr/libexec/java_home -v 17 2>/dev/null || true)
    [ -n "$h" ] && echo "$h" && return
  fi
  return 1
}
JAVA_HOME="$(find_jdk17)" || { echo "找不到 JDK 17，请装 Temurin 17 或设置 JAVA_HOME"; exit 1; }
export JAVA_HOME

# ---- Android SDK ----
if [ -z "${ANDROID_HOME:-}" ]; then
  for c in "$HOME/Library/Android/sdk" "$HOME/Android/Sdk" "/usr/local/share/android-sdk"; do
    [ -d "$c/platforms" ] && ANDROID_HOME="$c" && break
  done
fi
[ -n "${ANDROID_HOME:-}" ] || { echo "找不到 Android SDK，请设置 ANDROID_HOME"; exit 1; }
export ANDROID_HOME ANDROID_SDK_ROOT="$ANDROID_HOME"

# ---- Gradle ----
if [ -x android/gradlew ]; then
  GRADLE="$(pwd)/android/gradlew"
elif command -v gradle >/dev/null 2>&1; then
  GRADLE="$(command -v gradle)"
else
  GRADLE="$(ls -d "$HOME"/android-tools/gradle-*/bin/gradle 2>/dev/null | tail -1)"
fi
[ -n "$GRADLE" ] && [ -x "$GRADLE" ] || { echo "找不到 Gradle，请装 Gradle 8.x 或设置 PATH"; exit 1; }

echo "JDK    : $JAVA_HOME"
echo "SDK    : $ANDROID_HOME"
echo "Gradle : $GRADLE"
echo "构建   : $BUILD_TYPE  版本 $VERSION"
echo

if [ "$BUILD_TYPE" = "debug" ]; then TASK=":app:assembleDebug"; else TASK=":app:assembleRelease"; fi
( cd android && "$GRADLE" --no-daemon --console=plain "$TASK" )

SRC="android/app/build/outputs/apk/${BUILD_TYPE}/app-${BUILD_TYPE}.apk"
[ -f "$SRC" ] || { echo "构建产物不存在：$SRC"; exit 1; }

mkdir -p "$OUT_DIR"
cp "$SRC" "$OUT_DIR/$APK_NAME"
SIZE="$(du -h "$OUT_DIR/$APK_NAME" | cut -f1 | tr -d ' ')"
SHA="$(shasum -a 256 "$OUT_DIR/$APK_NAME" | cut -d' ' -f1)"

echo
echo "✅ $OUT_DIR/$APK_NAME  ($SIZE)"
echo "   sha256: $SHA"
if ! "$ANDROID_HOME/build-tools/34.0.0/apksigner" verify "$OUT_DIR/$APK_NAME" >/dev/null 2>&1; then
  echo "   ⚠️  未签名或签名校验失败（检查 android/keystore.properties）"
fi
cat <<EOF

发版三步：
  1. 改 VERSION 和 android/app/build.gradle 的 versionName/versionCode，重新跑本脚本
  2. Gitee 建 Release：tag v${VERSION}，上传 $OUT_DIR/$APK_NAME
  3. 更新仓库根的 latest.json（version / apk / notes），App 下次检查更新就能装到
EOF
