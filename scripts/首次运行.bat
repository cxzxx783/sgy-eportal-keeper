@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================
echo   eportal-keeper 首次运行 / 安装
echo ==========================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RC=%ERRORLEVEL%
echo.
if "%RC%"=="1" echo 没装成：先装 Python 3.10+，再运行本文件。
if "%RC%"=="2" echo 配置还没填完，填好 config.ini 后运行 启动托盘.bat。
echo 按任意键关闭窗口。
pause >nul
