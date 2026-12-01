#Requires -Version 5.1
<#
    用 PyInstaller 打包成免 Python 的目录版。

    用法：powershell -ExecutionPolicy Bypass -File build_exe.ps1

    产物：dist\eportal-keeper\
    注意：
      - 用 --onedir 不用 --onefile。单文件每次启动要解压到临时目录，慢，
        而且这种「开机自启 + 改网卡 + 常驻」的行为特征更容易被杀软误报
      - 没有代码签名，用户首次运行会被 SmartScreen 拦，这是正常的
      - 冻结成 exe 后 sys.executable 不再是 python.exe，几处「用 pythonw 拉起
        子进程」的逻辑会失效（守护、开机自启守护）。所以打包版目前只保证
        面板单进程可用；要完整免安装版，需先改造 frozen 模式下的进程拉起
#>
param([switch]$Clean)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Py   = Join-Path $Root '.venv\Scripts\python.exe'

if (-not (Test-Path $Py)) { throw '先跑 scripts\首次运行.bat 把依赖装上' }

Push-Location $Root
try {
    & $Py -m pip install --quiet --disable-pip-version-check pyinstaller
    & $Py -m PyInstaller --noconfirm --onedir --noconsole `
        --name eportal-keeper `
        --icon "$Root\v4\assets\icon.ico" `
        --add-data "$Root\v4\web;v4\web" `
        --add-data "$Root\v4\assets;v4\assets" `
        --add-data "$Root\config.example.ini;." `
        --add-data "$Root\控制面板.py;." `
        --paths $Root `
        "$Root\校园网控制台.py"

    $dist = Join-Path $Root 'dist\eportal-keeper'
    if (Test-Path $dist) {
        Copy-Item -LiteralPath (Join-Path $Root 'docs') -Destination $dist -Recurse -Force
        Copy-Item -LiteralPath (Join-Path $Root 'README.md') -Destination $dist -Force
        Write-Host "打包完成: $dist" -ForegroundColor Green
    } else {
        Write-Host '打包失败：没找到 dist 目录' -ForegroundColor Red
    }
}
finally {
    Pop-Location
}
