@echo off
setlocal
cd /d "%~dp0"

set "PY=python"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ============================================================
echo  MagPlayer 桌面端自检（Windows）
echo ============================================================
"%PY%" --version || goto :fail

echo.
echo [1/3] 环境体检（Python / Qt / libtorrent / mpv / 解码器 / 数据目录）
"%PY%" desktop\main.py --doctor
if errorlevel 1 goto :fail

echo.
echo [2/3] 格式、MIME、HTTP Range 自检（不需要图形界面）
"%PY%" desktop\test_formats.py
if errorlevel 1 goto :fail

echo.
echo [3/3] 播放链路冒烟（需要 ffmpeg；没有就跳过）
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo   未找到 ffmpeg，跳过 test_play.py
) else (
  "%PY%" desktop\test_play.py
  if errorlevel 1 goto :fail
)

echo.
echo 全部通过。
pause
exit /b 0

:fail
echo.
echo 自检失败，请把上面的输出发出来。
pause
exit /b 1
