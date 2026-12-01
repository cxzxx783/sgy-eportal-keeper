@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 将停止面板与守护、删除开机自启任务。
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Uninstall
echo.
pause >nul
