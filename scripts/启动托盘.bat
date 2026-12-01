@echo off
chcp 65001 >nul
cd /d "%~dp0.."
if not exist ".venv\Scripts\pythonw.exe" (
    echo 还没安装依赖。请先双击 scripts\首次运行.bat
    pause >nul
    exit /b 1
)
rem 用 launch.py 这个纯英文入口启动：.bat 里不出现中文路径，就不会被 cmd 的代码页解析坏
start "" ".venv\Scripts\pythonw.exe" "launch.py" --tray
exit /b 0