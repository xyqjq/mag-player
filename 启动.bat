@echo off
chcp 65001 >nul
title 磁链影院
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo 首次运行，正在准备运行环境...
  where py >nul 2>nul && (py -3.12 -m venv .venv) || (python -m venv .venv)
  if not exist ".venv\Scripts\python.exe" (
    echo [错误] 没找到可用的 Python，请先安装 Python 3.10 以上版本。
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

rem 首次用国内源快一些，装失败可去掉下面这行的 -i 参数
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q -i https://mirrors.huaweicloud.com/repository/pypi/simple/ >nul 2>nul

".venv\Scripts\python.exe" app.py

echo.
echo 服务已停止。
pause