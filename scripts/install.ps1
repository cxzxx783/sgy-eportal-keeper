#Requires -Version 5.1
<#
    eportal-keeper 安装脚本

    做四件事：检查 Python -> 建虚拟环境装依赖 -> 生成配置文件 -> 注册开机自启任务。

    用法（一般由 首次运行.bat 调用，不用手敲）：
        powershell -ExecutionPolicy Bypass -File install.ps1
        powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall
#>
param(
    [switch]$Uninstall,     # 卸载：删任务、停进程
    [switch]$SkipDeps,      # 依赖已装好时跳过 pip
    [string]$Python = "",   # 手动指定 python.exe，自动找不到时用
    [string]$Preset = ""    # 学校预设名，见 presets\ 目录（如 sgy）
)

$ErrorActionPreference = 'Stop'

$Root     = Split-Path -Parent $PSScriptRoot
$TaskName = '校园网自动登录'
$Venv     = Join-Path $Root '.venv'
$PyExe    = Join-Path $Venv 'Scripts\python.exe'
$PyW      = Join-Path $Venv 'Scripts\pythonw.exe'
$Cfg      = Join-Path $Root 'config.ini'
$CfgTpl   = Join-Path $Root 'config.example.ini'
$Mirror   = 'https://pypi.tuna.tsinghua.edu.cn/simple'

function Say($msg, $color = 'Gray') { Write-Host $msg -ForegroundColor $color }

# ---------------------------------------------------------------- 选预设
$TplFile = $CfgTpl
if ($Preset -and (-not $Uninstall)) {
    $TplFile = Join-Path $Root "presets\$Preset.ini"
    if (-not (Test-Path $TplFile)) {
        $avail = (Get-ChildItem -LiteralPath (Join-Path $Root 'presets') -Filter *.ini -ErrorAction SilentlyContinue |
                  ForEach-Object { $_.BaseName }) -join ', '
        throw "没有这个预设：$Preset。可用：$avail"
    }
    Say "使用学校预设：$Preset（$TplFile）" 'Cyan'
}

# ---------------------------------------------------------------- 卸载
if ($Uninstall) {
    Say '正在停止面板与守护进程…'
    & (Join-Path $PSScriptRoot 'install_task.ps1') -Uninstall | Out-Null
    Get-CimInstance Win32_Process -Filter "Name='python.exe' or Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*$Root*" -and (
            $_.CommandLine -like '*校园网控制台.py*' -or
            $_.CommandLine -like '*auto_login.py*' -or
            $_.CommandLine -like '*开机自启守护.py*') } |
        ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force } catch {} }
    Say '已卸载。config.ini 和 logs 保留，想彻底清掉就把整个文件夹删掉。' 'Green'
    exit 0
}

# ---------------------------------------------------------------- 找 Python
function Find-Python {
    if ($Python) {
        if (-not (Test-Path $Python)) { throw "指定的 Python 不存在: $Python" }
        return $Python
    }
    $candidates = @()
    foreach ($name in @('python', 'python3', 'py')) {
        $c = Get-Command $name -ErrorAction SilentlyContinue
        if ($c) { $candidates += $c.Source }
    }
    foreach ($exe in $candidates) {
        try {
            $out = & $exe -c "import sys;print(sys.version_info[0]*100+sys.version_info[1])" 2>$null
            $ver = 0
            if ([int]::TryParse(([string]$out).Trim(), [ref]$ver) -and $ver -ge 310) {
                return $exe
            }
        } catch { }
    }
    return $null
}

if (-not $SkipDeps) {
    Say '检查 Python…'
    $pyPath = Find-Python
    if (-not $pyPath) {
        Say '' 
        Say '没找到可用的 Python。' 'Red'
        Say '请先安装 Python 3.10 或更高版本：https://www.python.org/downloads/'
        Say '安装时记得勾选 “Add python.exe to PATH”，装完重新运行本脚本。'
        exit 1
    }
    Say "找到 Python: $pyPath" 'Green'

    if (-not (Test-Path $PyExe)) {
        Say '建虚拟环境（只建一次，约 10 秒）…'
        & $pyPath -m venv $Venv
    }

    Say '安装依赖（首次约 1~3 分钟，已用国内镜像）…'
    & $PyExe -m pip install --upgrade pip --quiet --disable-pip-version-check
    $ok = $false
    try {
        & $PyExe -m pip install -r (Join-Path $Root 'requirements.txt') -i $Mirror --timeout 60 --quiet --disable-pip-version-check
        $ok = $true
    } catch {
        Say '国内镜像失败，改用官方源重试…' 'Yellow'
    }
    if (-not $ok) {
        & $PyExe -m pip install -r (Join-Path $Root 'requirements.txt') --timeout 60 --quiet --disable-pip-version-check
    }
    Say '依赖装好了。' 'Green'
}

if (-not (Test-Path $PyExe)) { throw "找不到 $PyExe，依赖没装成功" }

# ---------------------------------------------------------------- 配置文件
if (-not (Test-Path $Cfg)) {
    Copy-Item -LiteralPath $TplFile -Destination $Cfg
    Say ''
    if ($Preset) {
        Say '第一次运行：已按学校预设生成 config.ini，现在打开记事本让你填学号密码。' 'Cyan'
        Say '网关和 WiFi 名已经填好了，你只需要补 [auth] 里的 user_id 和 password。'
    } else {
        Say '第一次运行：已生成 config.ini，现在打开记事本让你填。' 'Cyan'
        Say '必填三项：host（认证网关）、[auth] 的 user_id（学号）和 password（密码）。'
    }
    Say '参数怎么找见 docs\抓认证参数.md。填完保存并关闭记事本就会继续。'
    Start-Process notepad.exe -ArgumentList $Cfg -Wait
}

# 读一下，确认关键项有没有填
$content = Get-Content -LiteralPath $Cfg -Encoding UTF8
$hasHost = ($content | Where-Object { $_ -match '^\s*host\s*=\s*http' }).Count -gt 0
$hasUid  = ($content | Where-Object { $_ -match '^\s*user_id\s*=\s*[^\s;]' }).Count -gt 0
$hasPwd  = ($content | Where-Object { $_ -match '^\s*password\s*=\s*[^\s;]' }).Count -gt 0

if (-not ($hasHost -and $hasUid -and $hasPwd)) {
    Say ''
    Say '配置还没填完整，先不启动守护（免得空账号反复试）。' 'Yellow'
    Say '填好 config.ini 后再运行 启动托盘.bat 即可。'
    exit 2
}

# ---------------------------------------------------------------- 注册开机自启
Say '注册开机自启任务…'
& (Join-Path $PSScriptRoot 'install_task.ps1') -Pythonw $PyW -ScriptDir $Root
if ($LASTEXITCODE -eq 3) {
    Say ''
    Say '开机自启没装：已经有一个同名任务指向别的位置（可能是你原来的那套）。' 'Yellow'
    Say '确认要换成本目录，就手动加 -Force 再跑一次：' 'Yellow'
    Say "  powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1 -Pythonw `"$PyW`" -ScriptDir `"$Root`" -Force"
    Say '面板照常启动，只是不会开机自启。'
}

# ---------------------------------------------------------------- 启动
Say '启动面板（托盘图标稍后出现）…'
Start-Process -FilePath $PyW -ArgumentList '校园网控制台.py' -WorkingDirectory $Root

Say ''
Say '装好了。托盘出现图标就说明面板在跑；右键图标可以打开窗口。' 'Green'
Say '日志在 logs\ 和 v4\logs\ 下。'
