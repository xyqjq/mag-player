#!/bin/bash
# MagPlayer macOS 一键安装：mpv + Python 依赖
set -euo pipefail
cd "$(dirname "$0")"

pause() {
  if [ -t 0 ]; then
    echo
    read -n 1 -s -r -p "按任意键关闭..."
  fi
}
fail() {
  echo
  echo "安装失败：$*"
  pause
  exit 1
}

echo "== MagPlayer macOS 安装 =="
[ "$(uname -s)" = "Darwin" ] || fail "这个脚本只适用于 macOS"

MACVER="$(sw_vers -productVersion)"
MAJOR="${MACVER%%.*}"
echo "macOS $MACVER"
if [ "${MAJOR:-0}" -lt 14 ]; then
  fail "需要 macOS 14 或更高（当前 $MACVER）。macOS 12/13 可手动安装 PySide6-Essentials==6.8.3，但未做验证。"
fi

# Homebrew（Finder 启动时 PATH 可能不全）
if [ -x /opt/homebrew/bin/brew ]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
elif [ -x /usr/local/bin/brew ]; then
  eval "$(/usr/local/bin/brew shellenv)"
fi
command -v brew >/dev/null 2>&1 || fail "没有 Homebrew，请先看 https://brew.sh"

# Python 3.10+
PY=""
for c in python3.13 python3.12 python3.11 python3.10; do
  if command -v "$c" >/dev/null 2>&1; then
    PY="$c"
    break
  fi
done
[ -n "$PY" ] || fail "需要 Python 3.10+。请先执行：brew install python@3.12"
echo "Python: $("$PY" -V 2>&1)"

# mpv
if ! command -v mpv >/dev/null 2>&1 \
   && [ ! -x /opt/homebrew/bin/mpv ] && [ ! -x /usr/local/bin/mpv ]; then
  echo "安装 mpv（优先用清华 Homebrew bottle 镜像，失败再走官方源）..."
  if ! HOMEBREW_BOTTLE_DOMAIN=https://mirrors.tuna.tsinghua.edu.cn/homebrew-bottles \
       brew install mpv; then
    echo "镜像安装失败，改用官方源重试..."
    brew install mpv
  fi
fi
command -v mpv >/dev/null 2>&1 || [ -x /opt/homebrew/bin/mpv ] || [ -x /usr/local/bin/mpv ] \
  || fail "mpv 安装后仍找不到，请手动执行 brew install mpv"

# 虚拟环境（必须是非点开头的目录：Qt 会过滤隐藏目录）
if [ ! -x venv-mac/bin/python ]; then
  echo "创建虚拟环境 venv-mac ..."
  "$PY" -m venv venv-mac
fi

echo "安装 PySide6 / libtorrent（清华 PyPI 源）..."
export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
venv-mac/bin/python -m pip install --upgrade pip
venv-mac/bin/python -m pip install "PySide6-Essentials>=6.5,<6.13" "libtorrent>=2.0"

echo
echo "安装完成，开始自检："
venv-mac/bin/python desktop/main.py --doctor || true

echo
echo "以后双击「启动-Mac.command」即可运行。"
pause
