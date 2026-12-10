#!/bin/bash
# 磁链影院 macOS 一键安装：mpv + Python 依赖
set -e
cd "$(dirname "$0")"

echo "== 磁链影院 macOS 安装 =="
if ! command -v brew >/dev/null 2>&1; then
  echo "需要先安装 Homebrew：https://brew.sh"
  echo "安装命令：/bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\""
  read -n 1 -s -r -p "按任意键关闭..."
  exit 1
fi

if ! command -v mpv >/dev/null 2>&1 && [ ! -x /opt/homebrew/bin/mpv ] && [ ! -x /usr/local/bin/mpv ]; then
  echo "正在安装 mpv（首次会下载一些依赖，约 2-5 分钟）..."
  brew install mpv
fi

PY=python3
for c in python3.12 python3.11 python3.10; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
echo "使用 Python：$("$PY" -V 2>&1)"

if [ ! -x venv-mac/bin/python ]; then
  echo "创建虚拟环境 venv-mac ..."
  "$PY" -m venv venv-mac
fi
venv-mac/bin/python -m pip install --upgrade pip
echo "安装 PySide6 / libtorrent（清华源）..."
venv-mac/bin/python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  "PySide6-Essentials>=6.5" "libtorrent>=2.0"

echo
echo "安装完成。以后双击「启动-Mac.command」即可运行。"
read -n 1 -s -r -p "按任意键关闭..."
