#!/bin/bash
# MagPlayer macOS 启动器
cd "$(dirname "$0")"

if [ ! -x venv-mac/bin/python ]; then
  echo "还没安装运行环境，请先双击「安装-Mac.command」。"
  read -n 1 -s -r -p "按任意键关闭..."
  exit 1
fi

if [ ! -x /opt/homebrew/bin/mpv ] && [ ! -x /usr/local/bin/mpv ] && ! command -v mpv >/dev/null 2>&1; then
  echo "提示：没找到 mpv，只能下载不能播放；可在终端执行 brew install mpv"
fi

exec venv-mac/bin/python desktop/main.py
