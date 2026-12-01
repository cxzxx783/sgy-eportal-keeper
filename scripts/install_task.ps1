#Requires -Version 5.1
<#
    eportal-keeper 开机自启任务管理

    用法：
        install_task.ps1 -Pythonw <pythonw.exe 路径> -ScriptDir <项目目录>
        install_task.ps1 -Uninstall
        install_task.ps1 -StatusOnly

    说明：
      - 用 Windows 任务计划程序，触发条件「用户登录时」，无需管理员权限
      - 动作是 pythonw.exe 跑 auto_login.py --watch，无黑窗口常驻
      - 只保留登录触发这一个入口：不要加周期触发，那会把熔断机制架空
        （守护停下 30 分钟又被拽起来，密码填错时一天能刷几百次登录）
#>
param(
    [string]$Pythonw = "",
    [string]$ScriptDir = "",
    [switch]$Uninstall,
    [switch]$StatusOnly,
    [switch]$Force          # 允许覆盖指向别处的同名任务
)

$ErrorActionPreference = 'Stop'
$TaskName = '校园网自动登录'

function Show-Status {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $t) {
        Write-Host '任务未安装' -ForegroundColor Yellow
        return $false
    }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "任务已安装: $TaskName" -ForegroundColor Green
    Write-Host "  状态      : $($t.State)"
    Write-Host "  上次运行  : $($info.LastRunTime)"
    Write-Host "  上次结果  : $($info.LastTaskResult)"
    Write-Host "  下次运行  : $($info.NextRunTime)"
    Write-Host "  动作      : $($t.Actions[0].Execute) $($t.Actions[0].Arguments)"
    return $true
}

if ($StatusOnly) { [void](Show-Status); exit 0 }

if ($Uninstall) {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "已卸载任务: $TaskName" -ForegroundColor Green
    } else {
        Write-Host '任务本来就不存在' -ForegroundColor Yellow
    }
    exit 0
}

if (-not $ScriptDir) { $ScriptDir = Split-Path -Parent $PSScriptRoot }
if (-not $Pythonw) {
    $Pythonw = Join-Path $ScriptDir '.venv\Scripts\pythonw.exe'
}

$Script = Join-Path $ScriptDir 'auto_login.py'
if (-not (Test-Path $Pythonw)) { throw "找不到 pythonw.exe: $Pythonw（先跑 install.ps1 装依赖）" }
if (-not (Test-Path $Script))  { throw "找不到脚本: $Script" }

$old = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($old) {
    $oldArgs = [string]$old.Actions[0].Arguments
    # 同名的任务如果指向别的目录，很可能是一套已经在用的安装。
    # 直接覆盖会把人家的开机自启悄悄搬走，所以先停下来说清楚。
    if ($oldArgs -and ($oldArgs -notlike "*$ScriptDir*") -and (-not $Force)) {
        Write-Host '已经有一个同名任务，指向另一个位置：' -ForegroundColor Yellow
        Write-Host "  $oldArgs"
        Write-Host '这可能是正在用的安装，没有覆盖。确实要覆盖请加 -Force。' -ForegroundColor Yellow
        exit 3
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host '已清理同名旧任务' -ForegroundColor DarkGray
}

$action = New-ScheduledTaskAction `
    -Execute $Pythonw `
    -Argument ('"{0}" --watch --quiet' -f $Script) `
    -WorkingDirectory $ScriptDir

$trigger = New-ScheduledTaskTrigger -AtLogOn

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 0
$settings.ExecutionTimeLimit = 'PT0S'

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description '登录后自动完成校园网 ePortal 认证并常驻监测掉线自动重连。' `
    | Out-Null

Write-Host ''
Write-Host '开机自启任务已注册' -ForegroundColor Green
[void](Show-Status)
