@echo off
chcp 65001 >nul
cd /d "%~dp0.."
if not exist ".venv\Scripts\pythonw.exe" (
    echo 还没安装依赖。请先双击 scripts\首次运行.bat
    pause >nul
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" "校园网控制台.py" --tray
exit /b 0
