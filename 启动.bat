@echo off
chcp 65001 >nul
title MagPlayer
cd /d "%~dp0"

rem 首次运行：建虚拟环境并安装依赖
if not exist ".venv\Scripts\python.exe" (
  echo 首次运行，正在准备运行环境...
  where py >nul 2>nul && (py -3.12 -m venv .venv) || (python -m venv .venv)
  if not exist ".venv\Scripts\python.exe" (
    echo [错误] 没找到可用的 Python，请先安装 Python 3.10 以上版本。
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  rem 首次用国内源快一些，装失败可去掉下面这行的 -i 参数
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://mirrors.huaweicloud.com/repository/pypi/simple/
)

rem 播放需要 mpv：优先用 desktop\mpv\mpv.exe，也可以装到系统 PATH
if not exist "desktop\mpv\mpv.exe" (
  echo [提示] 没找到 desktop\mpv\mpv.exe，如果系统 PATH 里也没有 mpv，将只能下载不能播放。
)

cd desktop
"..\.venv\Scripts\python.exe" main.py

echo.
echo 程序已退出。
pause
