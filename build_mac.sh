#!/bin/bash
# 打 macOS .app + dmg（需先运行 安装-Mac.command）
set -euo pipefail
cd "$(dirname "$0")"

ROOT="$(pwd)"
VENV="$ROOT/venv-mac"
PY="$VENV/bin/python"

[ -x "$PY" ] || { echo "先运行 安装-Mac.command"; exit 1; }
if ! "$PY" -c "import PyInstaller" >/dev/null 2>&1; then
  echo "安装 PyInstaller ..."
  PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    "$PY" -m pip install pyinstaller
fi
[ -f "$ROOT/desktop/icon.icns" ] || { echo "缺少 desktop/icon.icns"; exit 1; }

# 在 /tmp 构建并签名：仓库在 iCloud/Documents 下时，fileprovider 会
# 给 .app/framework 目录反复写 com.apple.FinderInfo，codesign --verify 会报
# "resource fork, Finder information, or similar detritus not allowed"。
BUILD_ROOT="${TMPDIR:-/tmp}/mag-player-mac-build"
rm -rf "$BUILD_ROOT"
mkdir -p "$BUILD_ROOT"

"$PY" -m PyInstaller --noconfirm --clean --windowed \
  --name "MagPlayer" \
  --icon "$ROOT/desktop/icon.icns" \
  --osx-bundle-identifier com.magnet.cinema \
  --add-data "$ROOT/desktop/icon.ico:." \
  --add-data "$ROOT/latest.json:." \
  --hidden-import libmpv_player \
  --paths "$ROOT/desktop" \
  --specpath "$BUILD_ROOT/spec" \
  --workpath "$BUILD_ROOT/work" \
  --distpath "$BUILD_ROOT/dist" \
  "$ROOT/desktop/main.py"

APP="$BUILD_ROOT/dist/MagPlayer.app"
# libmpv 是 ctypes 动态加载的，PyInstaller 看不到；把 Homebrew 的
# libmpv + ffmpeg/libass/libplacebo 等依赖一起收进 Frameworks。
"$PY" "$ROOT/desktop/bundle_libmpv.py" "$APP/Contents/Frameworks"

xattr -cr "$APP"
xattr -c "$APP"

# ad-hoc 签名：本机运行够用；对外分发仍需 Apple Developer 证书 + 公证
codesign --force --deep -s - "$APP"
codesign --verify --deep --strict "$APP"

hdiutil create -volname "MagPlayer" -srcfolder "$APP" \
  -ov -format UDZO "$BUILD_ROOT/MagPlayer.dmg" >/dev/null

mkdir -p "$ROOT/dist"
rm -rf "$ROOT/dist/MagPlayer.app" "$ROOT/dist/MagPlayer.dmg"
# 只交付 DMG：仓库在 iCloud/Documents 下时，fileprovider 会在拷贝后立刻
# 给 .app 目录重新写 FinderInfo，dist 里的 .app 无法通过 codesign --verify。
ditto --norsrc --noextattr "$BUILD_ROOT/MagPlayer.dmg" "$ROOT/dist/MagPlayer.dmg"

echo
echo "完成："
echo "  dist/MagPlayer.dmg（内含已签名的 MagPlayer.app，已自带 libmpv/FFmpeg）"
