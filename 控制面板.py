# -*- coding: utf-8 -*-
"""校园网自动登录 - 控制面板 v3（2026-11-22 FlClash 风格重做 UI）

UI 设计对齐 FlClash（Material You）：
  1. 主题系统：种子色 #3E63DD 衍生双主题色板（深色/浅色一键切换，
     记忆在 config.ini [ui] theme/glass），全部 C_* 全局色统一发放。
  2. 液态玻璃：none/standard/ultra 三档（与 FlClash 的 LiquidGlassMode 对齐）。
     tkinter 做不了系统级毛玻璃（DWM 色键穿透会点到桌面），改为程序内
     PIL 绘制「彩色柔雾 wash」：侧栏透出真 wash + 卡片表面按档位染色，
     ultra 档加斜向高光，柔雾三相位缓慢流动。
  3. 液态玻璃侧栏（GlassSidebar）：图标导航（Segoe Fluent Icons）+
     滑动指示条 + 底部主题/玻璃切换 + 在线状态。
  4. 动效：页面右滑转场、M3 药丸按钮悬停渐变/按下回弹、M3 Snackbar、
     状态圆环平滑充能+呼吸光晕、延迟曲线渐变面积+末端呼吸光点。
  5. 状态刷新：每 2.5 秒纯 Python 采集（psutil + socket，零子进程），
     重数据（计划任务/路由/SSID）每 20 秒才取一次。
  6. 重复进程告警、设置项齐全（DPAPI 加密）、WiFi/出口操作、可还原快照
     ——v2 的功能全部保留。

依赖：tkinter（标准库）+ psutil + pywin32 + PIL。
注意：v4 面板会 import 本文件（v4/core.py 按文件名加载它），
     不要改名、不要移走，否则 v4 启动直接失败。
"""

import base64
import datetime
import json
import math
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

# ---------------------------------------------------------------- 常量
APP_DIR = Path(__file__).resolve().parent
CONFIG = APP_DIR / "config.ini"
LOG_DIR = APP_DIR / "logs"
AUTO_LOGIN = APP_DIR / "auto_login.py"
TASK_NAME = "校园网自动登录"
PYW = Path(sys.executable)

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SYS32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
NETSH = str(SYS32 / "netsh.exe")
PING = str(SYS32 / "PING.EXE")
PWSH = str(SYS32 / "WindowsPowerShell" / "v1.0" / "powershell.exe")

# ---------------------------------------------------------------- 主题系统
# 设计语言对齐 FlClash（Material You）：种子色色板、连续圆角、
# 液态玻璃三档 none/standard/ultra（程序内 PIL 绘制，不碰系统窗口属性）。

def _hex2rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _rgb2hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(v))) for v in rgb)


def _mix(h1, h2, t):
    a, b = _hex2rgb(h1), _hex2rgb(h2)
    return _rgb2hex(tuple(x + (y - x) * t for x, y in zip(a, b)))


# 双主题色板（2026-11-27 重做）：中性石墨底 + 单一靛蓝强调色，
# 只用一层强调色，状态色只出现在状态点上，避免上一版「蓝紫一片糊在一起」。
_PALETTES = {
    "light": dict(
        BG="#f4f6fa", SIDE="#ffffff", CARD="#ffffff", CARD2="#f1f4fa",
        LINE="#e6eaf1", TXT="#121620", SUB="#61697a",
        OK="#0f8a5f", BAD="#c0393f", WARN="#96620a",
        ACC="#3d4ed1", ACC2="#3d4ed1", ONACC="#ffffff",
        ACCCONT="#e9ecff", ONACCCONT="#22307f",
        TONAL="#eef1f8", ONTONAL="#252c3b",
        ERRCONT="#fdeceb", ONERR="#8c1d18",
        SEL="#d8dffb", SNACK="#1b212b", SNACKTXT="#f4f6fa",
        SHADOW="#dbe1ea", GLASS="#eef1fb",
    ),
    "dark": dict(
        BG="#0e1116", SIDE="#12161c", CARD="#171c23", CARD2="#1d2328",
        LINE="#242b35", TXT="#e8ecf2", SUB="#8f99a8",
        OK="#4cc38a", BAD="#f07a7a", WARN="#e0b25c",
        ACC="#8b9cff", ACC2="#5b6be0", ONACC="#ffffff",
        ACCCONT="#1d2547", ONACCCONT="#c3cdff",
        TONAL="#1d232b", ONTONAL="#ccd3de",
        ERRCONT="#33222a", ONERR="#f2b6b8",
        SEL="#2a3352", SNACK="#e8ecf2", SNACKTXT="#12151b",
        SHADOW="#080a0d", GLASS="#1a2130",
    ),
}

# 玻璃三档（保留旧值兼容 config.ini）：只让卡片表面轻微提亮/染色，不再做彩色柔雾
_GLASS_TINT = {"none": 0.0, "standard": 0.05, "ultra": 0.09}
_GLASS_NAME = {"none": "关", "standard": "标准", "ultra": "超清"}

# 全局主题状态与 C_* 颜色常量（逻辑代码全部引用这些名字）
_THEME_NAME = "light"
_GLASS = "standard"
C_BG = C_SIDE = C_CARD = C_CARD2 = C_LINE = C_TXT = C_SUB = ""
C_OK = C_BAD = C_WARN = C_ACC = C_ACC2 = C_ONACC = ""
C_ACCCONT = C_ONACCCONT = C_TONAL = C_ONTONAL = ""
C_ERRCONT = C_ONERR = C_SEL = C_SNACK = C_SNACKTXT = C_SHADOW = ""

# 字体族（Panel.__init__ 里按本机实装情况决定）
_UI_FAM, _MONO_FAM, _ICO_FAM = "MiSans", "Consolas", "Segoe Fluent Icons"

# Segoe Fluent/MDL2 图标（FlClash 用 Material Symbols，这里是 Win11 等价物）
ICO = {"home": "\uE80F", "globe": "\uE774", "settings": "\uE713", "log": "\uE8A5",
       "info": "\uE946", "sun": "\uE706", "moon": "\uE708", "glass": "\uE790",
       "warn": "\uE7BA", "wifi": "\uE701", "check": "\uE73E", "right": "\uE76C"}


def apply_theme(mode=None, glass=None):
    """应用主题/玻璃档位：重算全部 C_* 全局色。玻璃开启时卡片表面往
    柔雾主色方向偏移，得到「半透明浮在彩雾上」的观感（tkinter 版液态玻璃）。"""
    global _THEME_NAME, _GLASS
    global C_BG, C_SIDE, C_CARD, C_CARD2, C_LINE, C_TXT, C_SUB
    global C_OK, C_BAD, C_WARN, C_ACC, C_ACC2, C_ONACC
    global C_ACCCONT, C_ONACCCONT, C_TONAL, C_ONTONAL
    global C_ERRCONT, C_ONERR, C_SEL, C_SNACK, C_SNACKTXT, C_SHADOW
    if mode:
        _THEME_NAME = mode
    if glass:
        _GLASS = glass
    p = dict(_PALETTES[_THEME_NAME])
    tint = _GLASS_TINT[_GLASS]
    if tint:
        # 只提亮表面，不整体染色：底色保持中性，卡片才有「浮起来」的层次感
        p["CARD"] = _mix(p["CARD"], p["GLASS"], tint)
        p["CARD2"] = _mix(p["CARD2"], p["GLASS"], tint * 0.7)
        p["SIDE"] = _mix(p["SIDE"], p["GLASS"], tint * 0.4)
    C_BG, C_SIDE, C_CARD, C_CARD2 = p["BG"], p["SIDE"], p["CARD"], p["CARD2"]
    C_LINE, C_TXT, C_SUB = p["LINE"], p["TXT"], p["SUB"]
    C_OK, C_BAD, C_WARN = p["OK"], p["BAD"], p["WARN"]
    C_ACC, C_ACC2, C_ONACC = p["ACC"], p["ACC2"], p["ONACC"]
    C_ACCCONT, C_ONACCCONT = p["ACCCONT"], p["ONACCCONT"]
    C_TONAL, C_ONTONAL = p["TONAL"], p["ONTONAL"]
    C_ERRCONT, C_ONERR = p["ERRCONT"], p["ONERR"]
    C_SEL, C_SNACK, C_SNACKTXT = p["SEL"], p["SNACK"], p["SNACKTXT"]
    C_SHADOW = p["SHADOW"]

SERVICES = [
    ("默认（校园内网）", "default"),
    ("中国电信", "ctc"),
    ("中国移动", "cmcc"),
    ("中国联通", "unicom"),
]

WIFI_HINTS = ("wlan", "wi-fi", "wifi", "无线")
WIRED_HINTS = ("以太网", "ethernet", "本地连接")
VIRTUAL_HINTS = ("vpn", "virtual", "vmware", "hyper-v", "loopback", "tap",
                 "tun", "radmin", "zerotier", "tailscale", "docker", "teredo",
                 "isatap", "vethernet", "*")


def nic_kind(name: str) -> str:
    n = (name or "").lower()
    if "*" in n or any(h in n for h in VIRTUAL_HINTS):
        return "virtual"
    if any(h in n for h in WIFI_HINTS):
        return "wifi"
    if any(h in n for h in WIRED_HINTS):
        return "wired"
    return "other"


# ---------------------------------------------------------------- ini 读写
def ini_read(path=CONFIG):
    if not path.exists():
        return {}, []
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    data, section = {}, None
    for line in lines:
        s = line.strip()
        if not s or s.startswith(";") or s.startswith("#"):
            continue
        m = re.match(r"^\[(.+?)\]\s*$", s)
        if m:
            section = m.group(1).strip()
            data.setdefault(section, {})
            continue
        if section and "=" in s:
            k, v = s.split("=", 1)
            data[section][k.strip()] = v.strip()
    return data, lines


def ini_write(updates, path=CONFIG):
    """原位替换 key=value，注释和顺序保留。updates: [(section, key, value)]
    新键必须落到对应段内（插入到该段最后一行的后面），而不是扔到文件末尾——
    否则 configparser 解析会把键算进错误的段（甚至报错）。"""
    _, lines = ini_read(path)
    pending = list(updates)
    out, section = [], None
    section_last_idx = {}          # section -> 在 out 中的最后位置
    for line in lines:
        s = line.strip()
        m = re.match(r"^\[(.+?)\]\s*$", s)
        if m:
            section = m.group(1).strip()
            section_last_idx[section] = len(out)
            out.append(line)
            continue
        hit = None
        if section and "=" in s and not s.startswith(";"):
            k = s.split("=", 1)[0].strip()
            for i, (sec, key, val) in enumerate(pending):
                if sec == section and key == k:
                    hit = i
                    break
        if hit is not None:
            _, key, val = pending.pop(hit)
            out.append(f"{key} = {val}")
        else:
            out.append(line)
            if section:
                section_last_idx[section] = len(out) - 1
    # 没找到的键：插到对应段末尾；段不存在就新建
    for sec, key, val in pending:
        if sec in section_last_idx:
            out.insert(section_last_idx[sec] + 1, f"{key} = {val}")
            # 后面再插入同段的键要跟着顺移
            for s2 in section_last_idx:
                if section_last_idx[s2] >= section_last_idx[sec] + 1:
                    section_last_idx[s2] += 1
        else:
            out.append(f"[{sec}]")
            out.append(f"{key} = {val}")
            section_last_idx[sec] = len(out) - 1
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def get_cfg(section, key, default=""):
    data, _ = ini_read()
    return data.get(section, {}).get(key, default)


# ---------------------------------------------------------------- 系统调用
def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
        out = decode_output(p.stdout or b"")
        err = decode_output(p.stderr or b"")
        return (out + ("\n" + err if err.strip() else "")).strip()
    except subprocess.TimeoutExpired:
        return "命令超时"
    except Exception as e:
        return f"执行失败: {e}"


def decode_output(raw: bytes) -> str:
    """智能解码：中文 Windows 下 PowerShell 脚本输出是 UTF-8，
    而 ping/netsh/reg 等原生工具是 GBK。先试 UTF-8，出现替换符就换 GBK。"""
    if not raw:
        return ""
    t = raw.decode("utf-8", errors="replace")
    if "\ufffd" in t:
        t = raw.decode("gbk", errors="replace")
    return t


def ps(script, timeout=30):
    return run([PWSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], timeout)


def ps_admin(script):
    """需要管理员权限的操作：写临时 ps1，弹 UAC 提权执行。"""
    tmp = APP_DIR / "_panel_admin.ps1"
    tmp.write_text(script, encoding="utf-8-sig")
    cmd = ("Start-Process -FilePath '{0}' -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','{1}' "
           "-Verb RunAs -Wait").format(PWSH, str(tmp))
    return run([PWSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd], timeout=300)


def decode_console(raw: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            t = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if any(k in t for k in ("Name", "名称", "State", "状态", "SSID", "SSID")):
            return t
    return raw.decode("gbk", errors="ignore")


# ---------------------------------------------------------------- 可还原性
# 原则：任何面板做的系统级修改，改之前先把原值存下来，保证能一键还原。
# 跃点 → metric_backup.json；节能注册表 → powersave_backup.json；
# config.ini 每次保存前 → config_backups/（保留最近 10 份）。
BACKUP_DIR = APP_DIR / "config_backups"


def _read_metric_snapshot():
    out = ps(r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
Get-NetIPInterface -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } |
 ForEach-Object { "{0}|{1}|{2}" -f $_.InterfaceAlias, $_.InterfaceMetric, $_.AutomaticMetric }
""", timeout=20)
    items = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3 and parts[0] in ("以太网", "WLAN"):
            items.append({"alias": parts[0], "metric": int(parts[1]),
                          "auto": parts[2].lower() == "true"})
    return items


def snapshot_metrics():
    """改跃点前拍快照。只在没有备份时记（保留最早的原始状态），
    避免连环改把备份覆盖成中间状态。"""
    try:
        f = APP_DIR / "metric_backup.json"
        if f.exists():
            return
        items = _read_metric_snapshot()
        if items:
            f.write_text(json.dumps({"time": datetime.datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"), "items": items}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _read_powersave_snapshot():
    out = ps(r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
foreach ($spec in @('WLAN|MIMOPowerSaveMode', '以太网|EnableGreenEthernet', '以太网|PowerSavingMode')) {
  $p = $spec.Split('|')
  $v = Get-NetAdapterAdvancedProperty -Name $p[0] -RegistryKeyword $p[1] -ErrorAction SilentlyContinue
  if ($v) { "{0}|{1}|{2}" -f $p[0], $p[1], ($v.RegistryValue -join ',') }
}
""", timeout=20)
    items = []
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 3:
            items.append({"iface": parts[0], "kw": parts[1], "val": parts[2]})
    return items


def snapshot_powersave():
    try:
        f = APP_DIR / "powersave_backup.json"
        if f.exists():
            return
        items = _read_powersave_snapshot()
        if items:
            f.write_text(json.dumps({"time": datetime.datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"), "items": items}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- 轻量采集
def tcp_ping_ms(host="223.5.5.5", port=53, timeout=2.0):
    """TCP 握手耗时（ms）。连不上返回 None。比 ICMP 快且不需要子进程。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        s.connect((host, port))
        return (time.perf_counter() - t0) * 1000
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def probe_net():
    """一次采集所有轻量状态（纯 Python，几十毫秒，2.5 秒一次毫无压力）。
    返回 dict：wired_up/wired_ip/wlan_up/wlan_ip/inet_ms/gateway_ok/auth_hint/log_tail"""
    r = {"wired_up": False, "wired_ip": "", "wlan_up": False, "wlan_ip": "",
         "inet_ms": None, "gateway_ok": None, "auth_hint": "", "log_tail": [],
         "gw_timeouts": 0, "hs_iface": "", "hs_rx": 0.0, "hs_tx": 0.0,
         "wired_speed": 0}
    try:
        import psutil
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
        for name, st in stats.items():
            kind = nic_kind(name)
            if kind not in ("wired", "wifi"):
                continue
            ip = ""
            for a in addrs.get(name, []):
                if a.family == socket.AF_INET and not a.address.startswith("169.254."):
                    ip = a.address
                    break
            if getattr(st, "isup", False) and ip:
                if kind == "wired":
                    r["wired_up"], r["wired_ip"] = True, ip
                    r["wired_speed"] = int(getattr(st, "speed", 0) or 0)
                else:
                    r["wlan_up"], r["wlan_ip"] = True, ip
        # 热点口实时速率：ICS 给热点网卡发 192.168.137.1。同一份流量 Windows
        # 只记在热点口或 WLAN 其中一边，两边各算一次、取较大值（不相加，免得翻倍）。
        for name, lst in addrs.items():
            if any(a.family == socket.AF_INET and a.address.startswith("192.168.137.")
                   for a in lst):
                r["hs_iface"] = name
                break
        if r["hs_iface"]:
            per = psutil.net_io_counters(pernic=True)
            c_hs, c_wl = per.get(r["hs_iface"]), per.get("WLAN")
            now = time.time()
            cur = (c_hs.bytes_recv if c_hs else None, c_hs.bytes_sent if c_hs else None,
                   c_wl.bytes_recv if c_wl else None, c_wl.bytes_sent if c_wl else None)
            prev = _HS_PREV.get("sample")
            if cur[0] is not None and cur[1] is not None:
                _flow_tick(cur[0], cur[1])       # 今日流量记账（平板到底跑了多少）
            if prev and now - prev[4] >= 0.8:
                dt = now - prev[4]
                # 每张网卡分开算（recv/sent 各取自己的上一拍），再取两队里的较大值
                for i in (0, 2):
                    if cur[i] is not None and prev[i] is not None:
                        r["hs_rx"] = max(r["hs_rx"], (cur[i] - prev[i]) / dt)
                        r["hs_tx"] = max(r["hs_tx"], (cur[i + 1] - prev[i + 1]) / dt)
            _HS_PREV["sample"] = cur + (now,)
    except Exception:
        pass
    r["inet_ms"] = tcp_ping_ms()
    host = get_cfg("portal", "host", "")
    if host:
        p = re.match(r"https?://([^/:]+)", host)
        h = p.group(1) if p else "192.168.8.1"
        r["gateway_ok"] = tcp_ping_ms(h, 80, 1.2) is not None
    r["gw_timeouts"], r["auth_hint"], r["log_tail"] = read_log_state()
    return r


STATUS_KEYS = ("已在线", "检测到未登录", "登录成功", "登录失败", "认证未通过",
               "都不可用", "检测到网线已断开", "网线链路恢复", "出口链路",
               "出口网卡", "已切到 Wi-Fi", "手动连的")


def read_log_state():
    """从今天的日志取：认证状态提示、最后 12 行、认证服务器超时次数（判断学校故障）。
    只读文件尾部：这个函数在轻量采集里每 2.5 秒跑一次，整天下来日志会越写越大，
    每次都 read_text 全文等于把整个文件反复读进内存，纯属浪费。"""
    f = LOG_DIR / f"auto_login_{datetime.date.today():%Y%m%d}.log"
    if not f.exists():
        return 0, "", []
    try:
        data = f.read_bytes()
        if len(data) > 80000:
            data = data[-80000:]
            nl = data.find(b"\n")
            if nl > 0:
                data = data[nl + 1:]      # 丢掉被截断的第一行
        lines = data.decode("utf-8", errors="replace").splitlines()[-200:]
        hint = ""
        for ln in lines:
            if any(k in ln for k in STATUS_KEYS):
                hint = ln
        timeouts = sum(1 for ln in lines if "认证服务器暂时不响应" in ln)
        tail = lines[-12:]
        return timeouts, hint, tail
    except Exception:
        return 0, "", []


def wlan_detail():
    """netsh 取 SSID / 信号 / 速率（每 20 秒一次，避免频繁调用）。"""
    try:
        out = decode_console(subprocess.run(
            [NETSH, "wlan", "show", "interfaces"], capture_output=True,
            timeout=10, creationflags=NO_WINDOW).stdout)
    except Exception:
        return {}
    d = {"iface": "", "connected": False, "ssid": "", "signal": "", "rate": ""}
    state = ""
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip().lower(), v.strip()
        if k in ("name", "名称") and not d["iface"]:
            d["iface"] = v
        elif k in ("state", "状态") and not state:
            state = v
        elif k == "ssid" and v and not d["ssid"]:
            d["ssid"] = v
        elif ("信号" in k or "signal" in k) and not d["signal"]:
            d["signal"] = v
        elif ("接收速率" in k or "receive rate" in k) and not d["rate"]:
            d["rate"] = v.split()[0] if v else ""
    low = state.lower()
    d["connected"] = low == "connected" or state in ("已连接", "已連接")
    return d


HEAVY_PS = r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Select-Object -First 3 InterfaceAlias,NextHop,InterfaceMetric
$m = Get-NetIPInterface -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } | Select-Object InterfaceAlias,InterfaceMetric,ConnectionState
$t = Get-ScheduledTask -TaskName '校园网自动登录'
$ti = Get-ScheduledTaskInfo -TaskName '校园网自动登录'
# 热点状态和重数据合并成一次 PowerShell 调用：每次少起一个进程（实测冷启动约 2.5 秒）
$hs = [ordered]@{ state=''; clients=0; ssid=''; band=''; src=''; iface=''; ip=''; devices=@(); ps_mode='' }
try {
  [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null
  $prof = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
  $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($prof)
  $ap = $mgr.GetCurrentAccessPointConfiguration()
  $hs.state = [string]$mgr.TetheringOperationalState
  $hs.clients = [int]$mgr.ClientCount
  $hs.ssid = [string]$ap.Ssid
  $hs.band = [string]$ap.Band
  $hs.src = [string]$prof.ProfileName
} catch { $hs.err = $_.Exception.Message }
$hsi = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like '192.168.137.*' } | Select-Object -First 1
if ($hsi) {
  $hs.iface = [string]$hsi.InterfaceAlias
  $hs.ip = [string]$hsi.IPAddress
  $hs.devices = @(Get-NetNeighbor -AddressFamily IPv4 -InterfaceAlias $hsi.InterfaceAlias |
    Where-Object { $_.IPAddress -like '192.168.137.*' -and $_.IPAddress -notlike '*.255' -and
                   $_.LinkLayerAddress -notlike '00-00-00-00-00-00' -and $_.State -ne 'Unreachable' } |
    Select-Object -First 8 | ForEach-Object { @{ ip=[string]$_.IPAddress; mac=[string]$_.LinkLayerAddress; st=[string]$_.State } })
}
$hs.ps_mode = [string](Get-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword 'MIMOPowerSaveMode').RegistryValue
[PSCustomObject]@{
  routes = @($route | ForEach-Object { @{ a=[string]$_.InterfaceAlias; n=[string]$_.NextHop; m=[int]$_.InterfaceMetric } })
  ifaces = @($m | ForEach-Object { @{ a=[string]$_.InterfaceAlias; m=[int]$_.InterfaceMetric; s=[string]$_.ConnectionState } })
  taskState = [string]$t.State
  lastRun = if ($ti.LastRunTime) { $ti.LastRunTime.ToString('MM-dd HH:mm') } else { '' }
  lastResult = [long]$ti.LastTaskResult
  hotspot = $hs
} | ConvertTo-Json -Depth 5 -Compress
"""


def heavy_status():
    out = ps(HEAVY_PS, timeout=30)
    try:
        return json.loads(out[out.find("{"):])
    except Exception:
        return {}


# ---------------------------------------------------------------- 平板热点
# Windows 移动热点没有命令行入口，只能走 WinRT 的 TetheringManager。
# PowerShell 7 已经把 WinRT 支持删了，所以这里必须用系统自带的 5.1（PWSH）。
HOTSPOT_PS = r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$res = [ordered]@{ state=''; clients=0; ssid=''; band=''; src=''; iface=''; ip=''; devices=@(); ps_mode='' }
try {
  [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null
  $prof = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
  $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($prof)
  $ap = $mgr.GetCurrentAccessPointConfiguration()
  $res.state = [string]$mgr.TetheringOperationalState
  $res.clients = [int]$mgr.ClientCount
  $res.ssid = [string]$ap.Ssid
  $res.band = [string]$ap.Band
  $res.src = [string]$prof.ProfileName
} catch { $res.err = $_.Exception.Message }
$hs = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
  Where-Object { $_.IPAddress -like '192.168.137.*' } | Select-Object -First 1
if ($hs) {
  $res.iface = [string]$hs.InterfaceAlias
  $res.ip = [string]$hs.IPAddress
  $res.devices = @(Get-NetNeighbor -AddressFamily IPv4 -InterfaceAlias $hs.InterfaceAlias -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -like '192.168.137.*' -and $_.IPAddress -notlike '*.255' -and
                   $_.LinkLayerAddress -notlike '00-00-00-00-00-00' -and $_.State -ne 'Unreachable' } |
    Select-Object -First 8 | ForEach-Object { @{ ip=[string]$_.IPAddress; mac=[string]$_.LinkLayerAddress; st=[string]$_.State } })
}
$res.ps_mode = [string](Get-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword 'MIMOPowerSaveMode' -ErrorAction SilentlyContinue).RegistryValue
$res | ConvertTo-Json -Depth 4 -Compress
"""


def hotspot_status():
    """热点状态：开没开、SSID、频段、共享出口、已连设备、无线省电。"""
    out = ps(HOTSPOT_PS, timeout=25)
    try:
        return json.loads(out[out.find("{"):])
    except Exception:
        return {}


def hotspot_set_script(on):
    """开/关热点，并在同一个进程里等到状态落定（不用 Python 反复起 PS 轮询）。"""
    act = "StartTetheringAsync" if on else "StopTetheringAsync"
    want = "On" if on else "Off"
    return ("$ErrorActionPreference='Stop'\n"
            "[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,"
            "Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null\n"
            "$prof=[Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()\n"
            "$mgr=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::"
            "CreateFromConnectionProfile($prof)\n"
            f"$mgr.{act}() | Out-Null\n"
            "$n=0\n"
            f"while ($mgr.TetheringOperationalState -ne '{want}' -and $n -lt 25) "
            "{ Start-Sleep -Milliseconds 800; $n++ }\n"
            "\"state=\" + $mgr.TetheringOperationalState\n")


def fmt_rate(bps):
    bps = max(0.0, float(bps or 0))
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{bps / 1048576:.1f} MB/s"


def ping_stats(text):
    """从中英文 ping 输出里取 平均/最小/最大/丢包（中文 Windows 是「平均 = 3ms」）。"""
    out = {"avg": None, "min": None, "max": None, "loss": None}
    m = re.search(r"(?:平均|Average)\s*=\s*(\d+)\s*ms", text or "")
    if m:
        out["avg"] = int(m.group(1))
    m = re.search(r"(?:最短|Minimum)\s*=\s*(\d+)\s*ms[，,]\s*(?:最长|Maximum)\s*=\s*(\d+)\s*ms",
                  text or "")
    if m:
        out["min"], out["max"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"(?:丢失|Lost)\s*=\s*(\d+)", text or "")
    if m:
        out["loss"] = int(m.group(1))
    return out


_HS_PREV = {}       # 热点口上一拍的字节计数，用来算实时速率
STAB_FILE = APP_DIR / "stability.json"
HS_FLOW_FILE = APP_DIR / "hs_traffic.json"
_HS_FLOW = {"date": "", "rx": 0, "tx": 0, "last": None, "saved": 0.0}


def fmt_bytes(n):
    n = max(0.0, float(n or 0))
    if n < 1024:
        return f"{n:.0f} B"
    if n < 1048576:
        return f"{n / 1024:.0f} KB"
    if n < 1073741824:
        return f"{n / 1048576:.1f} MB"
    return f"{n / 1073741824:.2f} GB"


def _flow_tick(rx, tx):
    """热点口累计字节 → 今日流量。相当于给平板记个账：谁把 100M 吃完了。
    网卡重启/热点重开会让计数器归零，差值变负就重新起算，别把总数清零。"""
    today = str(datetime.date.today())
    if _HS_FLOW["date"] != today:
        _HS_FLOW.update({"date": today, "rx": 0, "tx": 0, "last": (rx, tx), "saved": 0.0})
        try:
            d = json.loads(HS_FLOW_FILE.read_text(encoding="utf-8"))
            if d.get("date") == today:
                _HS_FLOW["rx"], _HS_FLOW["tx"] = int(d.get("rx") or 0), int(d.get("tx") or 0)
        except Exception:
            pass
    last = _HS_FLOW["last"]
    if last:
        dr, dt = rx - last[0], tx - last[1]
        if dr > 0:
            _HS_FLOW["rx"] += dr
        if dt > 0:
            _HS_FLOW["tx"] += dt
    _HS_FLOW["last"] = (rx, tx)
    if time.time() - _HS_FLOW["saved"] > 30:
        _HS_FLOW["saved"] = time.time()
        try:
            HS_FLOW_FILE.write_text(json.dumps(
                {"date": _HS_FLOW["date"], "rx": _HS_FLOW["rx"], "tx": _HS_FLOW["tx"]}),
                encoding="utf-8")
        except Exception:
            pass


def ping_rtts(text):
    """把 ping 输出里每次回复的 RTT 抠出来（中文「时间=45ms」/英文「time=45ms」）。"""
    return [int(x) for x in re.findall(r"(?:时间|time)[=<](\d+)ms", text or "")]


def link_quality(rtts, sent):
    """一条链路的质量：丢包 / 平均 / 抖动 / 最慢。
    抖动用「相邻两包的绝对差均值」，比标准差更接近实际体感（卡顿就是忽快忽慢）。"""
    sent = max(1, int(sent))
    got = len(rtts)
    if not got:
        return {"sent": sent, "got": 0, "loss": sent, "avg": None,
                "jitter": None, "max": None}
    avg = sum(rtts) / got
    jit = (sum(abs(rtts[i] - rtts[i - 1]) for i in range(1, got)) / (got - 1)
           if got > 1 else 0.0)
    return {"sent": sent, "got": got, "loss": sent - got, "avg": avg,
            "jitter": jit, "max": max(rtts)}


def _is_daemon_cmd(argv):
    """判断一条命令行是不是守护进程：必须真的把 auto_login.py 当脚本参数传进去，
    并且带 --watch。

    不能再用 `"auto_login.py" in 整串命令行`：编辑器、cmd 窗口、任何命令行里
    恰好提到这两个词的进程都会被算成守护——更糟的是「清理重复进程」会去结束
    人家的进程（2026-11-29 实测：一个 python -c 调试脚本因为源码里含这两个词，
    被统计成两个守护）。"""
    if not argv:
        return False
    for i, a in enumerate(argv):
        if os.path.basename(str(a)).lower() == "auto_login.py":
            return "--watch" in [str(x) for x in argv[i + 1:]]
    return False


def count_daemon_procs():
    """数正在跑的守护进程（按进程树去重）。
    注意：venv 的 pythonw.exe 是启动器壳，会拉一个真正的解释器子进程，
    两者命令行完全相同。按「父进程也是 auto_login 就不算」去重，
    否则永远显示 2 个、误报重复（2026-11-22 实测踩过这个坑）。
    另外：以管理员跑面板时 psutil 读不到普通权限进程的 cmdline
    （AccessDenied → 误报守护未运行），此时回退到 PowerShell 查询。"""
    res = []
    try:
        import psutil
        matches = {}
        denied = False
        for proc in psutil.process_iter(["pid", "ppid", "cmdline", "create_time"]):
            try:
                info = proc.info
                if not info["cmdline"]:
                    continue
                if _is_daemon_cmd(info["cmdline"]):
                    matches[info["pid"]] = info
            except psutil.AccessDenied:
                denied = True
                continue
            except (psutil.NoSuchProcess,):
                continue
        for pid, info in matches.items():
            ppid = info.get("ppid")
            if ppid in matches:
                continue          # 父进程也是守护 → 我是壳/子进程，跳过
            ts = datetime.datetime.fromtimestamp(info["create_time"]).strftime("%H:%M:%S")
            res.append((pid, ts, float(info["create_time"])))
        if not res and denied:
            res = _count_daemon_via_ps()
    except Exception:
        try:
            res = _count_daemon_via_ps()
        except Exception:
            pass
    return res


def _count_daemon_via_ps():
    """PowerShell 兜底统计（提权面板专用）。同样按进程树去重。"""
    out = ps(r"""
$ErrorActionPreference='SilentlyContinue'
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' or Name='python.exe'" |
 Where-Object { $_.CommandLine -match 'auto_login\.py\"?\s+--watch' } |
 ForEach-Object { "{0}|{1}|{2}" -f $_.ProcessId, $_.ParentProcessId,
   $_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss') }
""", timeout=20)
    items = []
    for line in (out or "").splitlines():
        parts = line.strip().split("|")
        if len(parts) != 3:
            continue
        try:
            items.append((int(parts[0]), int(parts[1]),
                          datetime.datetime.strptime(parts[2], "%Y-%m-%d %H:%M:%S").timestamp()))
        except Exception:
            continue
    byid = {pid: (pid, ts, ct) for pid, ppid, ct in items for ts in [datetime.datetime.fromtimestamp(ct).strftime("%H:%M:%S")]}
    res = []
    for pid, ppid, ct in items:
        if ppid in byid:
            continue
        res.append((pid, datetime.datetime.fromtimestamp(ct).strftime("%H:%M:%S"), ct))
    return res


def kill_daemons(exclude_pid=None):
    try:
        import psutil
        me = os.getpid()
        n = 0
        for proc in psutil.process_iter(["pid", "cmdline"]):
            try:
                info = proc.info
                if not info["cmdline"] or info["pid"] == me:
                    continue
                if _is_daemon_cmd(info["cmdline"]):
                    if exclude_pid and info["pid"] == exclude_pid:
                        continue
                    psutil.Process(info["pid"]).terminate()
                    n += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return n
    except Exception:
        return 0


# 面板单实例：启动时先抢锁，抢不到说明已有一个面板在跑——把它拉到前台
# 并退出本次启动。防止「觉得慢多点几次快捷方式」开出好几个窗口的诡异场面。
_PANEL_MUTEX = "Local\\eportal_panel_ui"

# 高分屏缩放系数（Panel.__init__ 里按真实 DPI 设置，构建 UI 时用）
_UI_SCALE = 1.0


def _activate_existing_panel():
    """把已经打开的面板窗口拉到前台。"""
    try:
        import ctypes
        u32 = ctypes.WinDLL("user32")
        hwnd = u32.FindWindowW(None, "校园网自动登录 · 控制面板")
        if hwnd:
            SW_RESTORE = 9
            u32.ShowWindow(hwnd, SW_RESTORE)
            u32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def acquire_panel_lock():
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        h = k32.CreateMutexW(None, False, _PANEL_MUTEX)
        err = ctypes.get_last_error()
        # 183=已有实例；5=被提权实例持有（同样是已有实例）
        if err in (183, 5) or not h:
            return None
        return h              # 拿到锁，句柄必须活到进程退出
    except Exception:
        return True


# ---------------------------------------------------------------- UI 基件
# 2026-11-27 视觉层重做：圆角一律走 PIL 超采样（tkinter 的 smooth 多边形边缘有锯齿），
# 卡片=中性面 + 1px 细边 + 浅色主题柔投影；按钮=小圆角；强调色只出现一次。
_IMG_CACHE = {}


def _pil_cache_put(key, img):
    if len(_IMG_CACHE) > 600:      # 拖窗口会不断产生新尺寸，定期清
        _IMG_CACHE.clear()
    _IMG_CACHE[key] = img


def _pil_round(w, h, r, fill, outline=None, ow=1):
    """超采样圆角矩形（RGBA）。返回 PIL Image，调用方自行转 PhotoImage。"""
    from PIL import Image, ImageDraw
    w, h = max(1, int(w)), max(1, int(h))
    r = max(0, int(r))
    if r * 2 > min(w, h):
        r = min(w, h) // 2
    key = ("rr", w, h, r, fill, outline, ow)
    if key in _IMG_CACHE:
        return _IMG_CACHE[key]
    # 超采样倍率按面积自适应：大卡片（1600×400 这种）用 4 倍要算 1M+ 像素，
    # 切主题重建一次几十张卡就要好几秒；大卡用 2 倍（边缘仍有 2 物理像素抗锯齿）
    ss = 4 if w * h <= 260000 else (3 if w * h <= 800000 else 2)
    big = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    d.rounded_rectangle(
        [0, 0, w * ss - 1, h * ss - 1], radius=r * ss,
        fill=_hex2rgb(fill) + (255,),
        outline=(_hex2rgb(outline) + (255,)) if outline else None,
        width=max(1, int(ow * ss)))
    img = big.resize((w, h), Image.LANCZOS)
    _pil_cache_put(key, img)
    return img


def _pil_shadow(w, h, r, spread=6, alpha=30):
    """卡片柔投影：低分辨率画圆角块再放大模糊，一张几毫秒。"""
    from PIL import Image, ImageDraw, ImageFilter
    w, h = max(1, int(w)), max(1, int(h))
    key = ("sh", w, h, r, spread, alpha)
    if key in _IMG_CACHE:
        return _IMG_CACHE[key]
    sw, sh = max(8, w // 2), max(8, h // 2)
    spread = max(1, min(spread, sw // 3, sh // 3))
    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([spread, spread, sw - spread - 1, sh - spread - 1],
                        radius=max(2, min(r // 2, (sw - 2 * spread) // 3)),
                        fill=(0, 0, 0, alpha))
    img = img.filter(ImageFilter.GaussianBlur(max(2.0, spread * 0.55)))
    img = img.resize((w, h), Image.LANCZOS)
    _pil_cache_put(key, img)
    return img


def hover(widget, normal, over):
    widget.bind("<Enter>", lambda e: widget.configure(bg=over))
    widget.bind("<Leave>", lambda e: widget.configure(bg=normal))


def _rr(c, x0, y0, x1, y1, r, fill, outline=""):
    """兼容旧调用的小圆角填充（主视觉一律走 _pil_round）。"""
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
           x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
           x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, fill=fill, outline=outline)


class RoundedCard(tk.Frame):
    """卡片：AA 圆角 + 1px 细边；浅色主题带一层极淡投影，深色主题只留描边。
    内容放进 self.inner，内边距由 pad 控制（默认 8）。"""
    def __init__(self, master, bg=None, radius=None, min_h=0, pad=None, fill=False, **kw):
        self._r = radius or int(12 * _UI_SCALE)
        self._min = min_h
        self._fill = fill       # True=内容撑满卡片（日志/输出框这类可滚区域）
        self._pad = pad if pad is not None else int(8 * _UI_SCALE)
        pbg = C_BG
        try:
            pbg = master["bg"]
        except Exception:
            pass
        self._pbg, self._cbg = pbg, bg or C_CARD
        super().__init__(master, bg=pbg, **kw)
        self.cv = tk.Canvas(self, bg=pbg, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.cv, bg=self._cbg)
        self._win = None
        self._ph = None
        self._sh = None

    def layout(self):
        """必须在 pack/grid 之后调用一次，让卡片跟随容器宽度。"""
        self.cv.bind("<Configure>", lambda e: self._draw(e.width, e.height))
        if not self._fill:
            self.inner.bind("<Configure>", lambda e: self.cv.configure(
                height=max(e.height + self._pad * 2, self._min)))
        self._draw(self.cv.winfo_width() or 200, self.cv.winfo_height() or 60)

    def _draw(self, w, h):
        from PIL import ImageTk
        c = self.cv
        c.delete("all")
        r = self._r
        w = max(w, 20)
        h = max(h, r * 2 + 2)
        if _THEME_NAME == "light":
            sh = ImageTk.PhotoImage(_pil_shadow(w, h, r))
            self._sh = sh
            c.create_image(0, int(3 * _UI_SCALE), image=sh, anchor="nw")
        img = ImageTk.PhotoImage(_pil_round(w, h, r, self._cbg, C_LINE, 1))
        self._ph = img
        c.create_image(0, 0, image=img, anchor="nw")
        self._win = c.create_window(self._pad, self._pad, window=self.inner,
                                    anchor="nw")
        c.itemconfigure(self._win, width=max(40, w - self._pad * 2))
        if self._fill:
            c.itemconfigure(self._win, height=max(20, h - self._pad * 2))


class FlatBtn(tk.Canvas):
    """按钮：accent（主操作）/ tonal（次要）/ danger 三型，小圆角 + 悬停变色。
    高度 36，字重与文字色跟着主题走，不再满屏都是蓝色药丸。"""
    def __init__(self, master, text, command, accent=False, danger=False, **kw):
        try:
            pbg = master["bg"]
        except Exception:
            pbg = C_BG
        super().__init__(master, bg=pbg, highlightthickness=0, bd=0, cursor="hand2")
        self._pbg, self._txt, self._cmd = pbg, text, command
        self._variant = "accent" if accent else ("danger" if danger else "tonal")
        self._hover = False
        self._pressed = False
        self._ph = None
        f = tkfont.Font(family=_UI_FAM, size=10)
        self._tw = f.measure(text)
        self._hh = int(36 * _UI_SCALE)
        # Canvas 默认宽 378px，不显式设置会把按钮拉成大方块（实测踩过）
        self.configure(height=self._hh, width=self._tw + int(36 * _UI_SCALE))
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)

    # -- 对外 API（替代旧 Label 的 configure）--
    def set_text(self, text):
        self._txt = text
        f = tkfont.Font(family=_UI_FAM, size=10)
        self._tw = f.measure(text)
        self.configure(width=self._tw + int(36 * _UI_SCALE))
        self._draw()

    def set_variant(self, variant):
        if self._variant != variant:
            self._variant = variant
            self._draw()

    # -- 内部 --
    def _colors(self):
        v = self._variant
        border = ""
        if v == "accent":
            base, fg = C_ACC2, C_ONACC
        elif v == "danger":
            base, fg, border = C_ERRCONT, C_ONERR, C_ERRCONT
        else:
            base, fg, border = C_TONAL, C_ONTONAL, C_LINE
        if self._pressed:
            base = _mix(base, "#ffffff" if _THEME_NAME == "dark" else "#000000", 0.12)
        elif self._hover:
            base = _mix(base, C_TXT, 0.07)
        return base, fg, border

    def _draw(self):
        w = self.winfo_width() or (self._tw + int(36 * _UI_SCALE))
        h = self.winfo_height() or self._hh
        self.delete("all")
        if w <= 4:
            self.configure(width=self._tw + int(36 * _UI_SCALE))
            return
        from PIL import ImageTk
        base, fg, border = self._colors()
        ph = ImageTk.PhotoImage(_pil_round(w, h, int(9 * _UI_SCALE),
                                          base, border or None, 1))
        self._ph = ph
        self.create_image(0, 0, image=ph, anchor="nw")
        self.create_text(w / 2, h / 2 + 1, text=self._txt, fill=fg,
                         font=(_UI_FAM, 10, "bold" if self._variant == "accent" else "normal"))

    def _enter(self, _e):
        self._hover = True
        self._draw()

    def _leave(self, _e):
        self._hover = False
        self._pressed = False
        self._draw()

    def _press(self, _e):
        self._pressed = True
        self._draw()

    def _release(self, _e):
        if not self._pressed:
            return
        self._pressed = False
        self._draw()
        self.after(60, self._cmd)


class StatusRing(tk.Canvas):
    """状态圆环：细环 + 中心图标，在线时一圈很淡的光晕（不闪）。"""
    def __init__(self, master, size=None):
        try:
            pbg = master["bg"]
        except Exception:
            pbg = C_CARD
        self._s = int(size or int(64 * _UI_SCALE))
        super().__init__(master, width=self._s, height=self._s, bg=pbg,
                         highlightthickness=0)
        self._pbg = pbg
        self._val, self._target = 0.0, 0.0
        self._level = "sub"
        self._job = None
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Destroy>", lambda e: self._stop())

    def _color(self):
        return {"ok": C_OK, "warn": C_WARN, "bad": C_BAD,
                "offline": C_BAD, "sub": C_SUB}.get(self._level, C_SUB)

    def set(self, level, ratio=1.0):
        self._level = level
        self._target = max(0.0, min(1.0, ratio))
        if self._job is None:
            self._loop()

    def _stop(self):
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
        self._job = None

    def _loop(self):
        self._job = None
        if not self.winfo_exists():
            return
        self._val += (self._target - self._val) * 0.18
        self._draw()
        if abs(self._target - self._val) > 0.004:
            self._job = self.after(28, self._loop)
        else:
            self._val = self._target

    def _draw(self):
        s = self._s
        self.delete("all")
        wmax = max(2, int(3 * _UI_SCALE))
        pad = wmax + int(5 * _UI_SCALE)
        col = self._color()
        if self._level in ("ok", "warn") and self._val > 0.8:
            self.create_oval(pad - 5, pad - 5, s - pad + 5, s - pad + 5,
                             outline=_mix(self._pbg, col, 0.16), width=1)
        self.create_arc(pad, pad, s - pad, s - pad, start=0, extent=359,
                        style="arc", outline=_mix(self._pbg, C_LINE, 0.75),
                        width=wmax)
        if self._val > 0.01:
            self.create_arc(pad, pad, s - pad, s - pad, start=90,
                            extent=-359 * self._val, style="arc",
                            outline=col, width=wmax)
        self.create_text(s / 2, s / 2, text=ICO["wifi"], fill=col,
                         font=(_ICO_FAM, -int(self._s * 0.30)))


class Stepper(tk.Canvas):
    """数字步进器：−  60  +。替代 ttk.Spinbox（clam 的箭头在高分屏上像一道划痕）。"""
    def __init__(self, master, var, lo, hi, step=1):
        try:
            pbg = master["bg"]
        except Exception:
            pbg = C_CARD
        self._cw = int(106 * _UI_SCALE)
        self._ch = int(26 * _UI_SCALE)
        super().__init__(master, bg=pbg, width=self._cw, height=self._ch,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._var, self._lo, self._hi, self._step = var, lo, hi, step
        self._ph = None
        self._hot = None
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: (setattr(self, "_hot", None), self._draw()))
        self.bind("<Configure>", lambda e: self._draw())
        try:
            var.trace_add("write", lambda *a: self._draw())
        except Exception:
            pass
        self._draw()

    def _zone(self, x):
        w = self.winfo_width() or self._cw
        return "minus" if x < w / 3 else ("plus" if x > 2 * w / 3 else None)

    def _motion(self, e):
        z = self._zone(e.x)
        if z != self._hot:
            self._hot = z
            self._draw()

    def _click(self, e):
        z = self._zone(e.x)
        try:
            cur = int(self._var.get() or 0)
        except Exception:
            cur = self._lo
        if z == "minus":
            cur -= self._step
        elif z == "plus":
            cur += self._step
        self._var.set(max(self._lo, min(self._hi, cur)))
        self._draw()

    def _draw(self):
        from PIL import ImageTk
        w = self.winfo_width() or self._cw
        h = self._ch
        self.delete("all")
        ph = ImageTk.PhotoImage(_pil_round(w, h, int(8 * _UI_SCALE),
                                          C_CARD2, C_LINE, 1))
        self._ph = ph
        self.create_image(0, 0, image=ph, anchor="nw")
        dim = _mix(C_CARD2, C_TXT, 0.18)
        self.create_text(w / 6, h / 2, text="−",
                         fill=C_TXT if self._hot == "minus" else dim,
                         font=(_UI_FAM, 12))
        self.create_text(5 * w / 6, h / 2, text="+",
                         fill=C_TXT if self._hot == "plus" else dim,
                         font=(_UI_FAM, 12))
        try:
            val = self._var.get()
        except Exception:
            val = ""
        self.create_text(w / 2, h / 2, text=str(val), fill=C_TXT,
                         font=(_MONO_FAM, 10, "bold"))


class ToggleSwitch(tk.Canvas):
    """胶囊开关：替代 ttk.Checkbutton（clam 的勾在深色高分屏上像乱码方块）。"""
    def __init__(self, master, variable, command=None, width=None):
        try:
            pbg = master["bg"]
        except Exception:
            pbg = C_CARD
        self._h = int(20 * _UI_SCALE)
        self._w = int(width or 38 * _UI_SCALE)
        super().__init__(master, bg=pbg, width=self._w, height=self._h,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._var, self._cmd, self._hover = variable, command, False
        self._ph = None
        self.bind("<Button-1>", self._toggle)
        self.bind("<Enter>", lambda e: (setattr(self, "_hover", True), self._draw()))
        self.bind("<Leave>", lambda e: (setattr(self, "_hover", False), self._draw()))
        self.bind("<Configure>", lambda e: self._draw())
        try:
            variable.trace_add("write", lambda *a: self._draw())
        except Exception:
            pass
        self._draw()

    def _toggle(self, _e):
        self._var.set(not bool(self._var.get()))
        if self._cmd:
            self._cmd()

    def _draw(self):
        from PIL import ImageTk
        w, h = self.winfo_width() or self._w, self._h
        on = bool(self._var.get())
        track = C_ACC2 if on else C_CARD2
        if self._hover:
            track = _mix(track, C_TXT, 0.06)
        border = None if on else C_LINE
        self.delete("all")
        ph = ImageTk.PhotoImage(_pil_round(w, h, h / 2, track, border, 1))
        self._ph = ph
        self.create_image(0, 0, image=ph, anchor="nw")
        pad = max(2, int(2 * _UI_SCALE))
        d = h - pad * 2
        x0 = pad if on else w - d - pad
        knob = C_ONACC if on else C_TXT
        self.create_oval(x0, pad, x0 + d, pad + d, fill=knob, outline="")


class Snackbar(tk.Canvas):
    """底部居中的提示条：升起 + 自动消失。属性名不能用 _w/_h（Tk 内部名冲突）。"""
    def __init__(self, master, text, color, level="info"):
        f = tkfont.Font(family=_UI_FAM, size=10)
        tw = f.measure(text)
        self._sw = tw + int(72 * _UI_SCALE)
        self._sh = int(38 * _UI_SCALE)
        super().__init__(master, bg=master["bg"], highlightthickness=0,
                         width=self._sw, height=self._sh)
        self._y_target = -int(50 * _UI_SCALE)
        self._y = -int(6 * _UI_SCALE)
        self.place(relx=0.5, rely=1.0, anchor="s", y=self._y)
        self._draw(text, color)
        self._slide()

    def _draw(self, text, color):
        from PIL import ImageTk
        self.delete("all")
        w, h = self._sw, self._sh
        ph = ImageTk.PhotoImage(_pil_round(w, h, int(10 * _UI_SCALE), C_SNACK))
        self._ph = ph
        self.create_image(0, 0, image=ph, anchor="nw")
        self.create_oval(18, h / 2 - 3.5, 25, h / 2 + 3.5, fill=color, outline="")
        self.create_text(36, h / 2, text=text, anchor="w", fill=C_SNACKTXT,
                         font=(_UI_FAM, 10))

    def _slide(self):
        self._y += (self._y_target - self._y) * 0.25
        self.place_configure(y=int(self._y))
        if abs(self._y - self._y_target) > 0.6:
            self.after(16, self._slide)


class GlassEngine:
    """侧栏底图：一层极淡的竖直渐变 + 左上角很轻的强调色柔光，静态渲染一次。
    旧版彩色柔雾三相位动画已去掉（既糊又费 CPU，2026-11-27 用户反馈难看）。"""

    def __init__(self):
        self._key = None
        self._frames = []

    def render(self, w, h, force_key=None):
        key = (w, h, _THEME_NAME, _GLASS) if force_key is None else force_key
        if self._key == key and self._frames:
            return self._frames
        try:
            from PIL import Image, ImageDraw, ImageFilter, ImageTk
        except Exception:
            self._frames = []
            return []
        try:
            sw, sh = max(4, w // 4), max(4, h // 4)
            top = _hex2rgb(C_SIDE)
            bot = _hex2rgb(_mix(C_SIDE, C_BG, 0.55))
            base = Image.new("RGB", (sw, sh))
            d = ImageDraw.Draw(base)
            for y in range(sh):
                t = y / max(1, sh - 1)
                d.line([(0, y), (sw, y)],
                       fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bot)))
            glow = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            gd = ImageDraw.Draw(glow)
            r = int(min(sw, sh) * 0.55)
            gd.ellipse([-r * 0.5, -r * 0.6, r * 0.9, r * 0.7],
                       fill=_hex2rgb(C_ACC) + (26 if _THEME_NAME == "dark" else 12,))
            glow = glow.filter(ImageFilter.GaussianBlur(int(min(sw, sh) * 0.10)))
            base = Image.alpha_composite(base.convert("RGBA"), glow).convert("RGB")
            img = base.resize((w, h), Image.LANCZOS)
            self._frames = [ImageTk.PhotoImage(img)]
        except Exception:
            return self._frames or []
        self._key = key
        return self._frames


class GlassSidebar(tk.Canvas):
    """左侧导航栏：品牌区 + 图标导航 + 底部主题/质感开关 + 在线状态。
    窄窗口收成纯图标栏（NavigationRail 的自适应，但视觉更克制）。"""
    NAV = [("总览", "home"), ("网络操作", "globe"), ("设置", "settings"),
           ("日志", "log"), ("说明", "info")]

    def __init__(self, master, panel, width):
        self._panel = panel
        self._side_w = width    # 不能叫 _w：和 tkinter 控件路径名冲突
        super().__init__(master, bg=C_SIDE, width=width, height=400,
                         highlightthickness=0, bd=0)
        self.pack(side="left", fill="y")
        self.pack_propagate(False)
        self._active = 0
        self._hover = None
        self._hover_kind = None
        self._compact = False
        self._status = ("", C_SUB)
        self._bg = None
        self._key = None
        self._cfg_job = None
        self._imgs = []        # PhotoImage 必须留引用，否则被 GC 变空白
        self.bind("<Configure>", lambda e: self._schedule_relayout())
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda e: self._set_hover(None, None))
        self.bind("<Button-1>", self._on_click)
        self.bind("<Destroy>", self._stop_jobs)
        self._nav_geo = []
        self._layout_geo()

    # ---- 布局常量 ----
    def _item_h(self):
        return int(40 * _UI_SCALE)

    def _gap(self):
        return int(3 * _UI_SCALE)

    def _nav_top(self):
        return int(94 * _UI_SCALE)

    def _schedule_relayout(self):
        if self._cfg_job:
            return
        self._cfg_job = self.after(200, self._do_relayout)

    def _do_relayout(self):
        self._cfg_job = None
        if self.winfo_exists():
            self._relayout()

    def _relayout(self):
        self._ensure_bg()
        self._layout_geo()
        self._draw()

    def _ensure_bg(self):
        eng = getattr(self._panel, "glass", None)
        if eng is None:
            self._bg = None
            return
        w, h = max(self.winfo_width(), 10), max(self.winfo_height(), 10)
        frames = eng.render(w, h, force_key=self._key)
        self._bg = frames[0] if frames else None

    def _layout_geo(self):
        top = self._nav_top()
        ih = self._item_h()
        g = self._gap()
        self._nav_geo = [(top + i * (ih + g), top + i * (ih + g) + ih)
                         for i in range(len(self.NAV))]

    # ---- 交互 ----
    def _hit(self, y):
        for i, (y0, y1) in enumerate(self._nav_geo):
            if y0 <= y <= y1:
                return ("nav", i)
        h = self.winfo_height()
        S = _UI_SCALE
        if h - int(112 * S) <= y <= h - int(82 * S):
            return ("glass", None)
        if h - int(80 * S) <= y <= h - int(50 * S):
            return ("theme", None)
        return (None, None)

    def _on_motion(self, e):
        kind, idx = self._hit(e.y)
        new = idx if kind == "nav" else (0 if kind in ("glass", "theme") else None)
        if new != self._hover or kind != self._hover_kind:
            self._hover = new
            self._hover_kind = kind
            self._draw()

    def _set_hover(self, v, kind=None):
        if self._hover != v or self._hover_kind != kind:
            self._hover = v
            self._hover_kind = kind
            self._draw()

    def _on_click(self, e):
        kind, idx = self._hit(e.y)
        if kind == "nav":
            self._panel.switch(idx)
        elif kind == "glass":
            self._panel.cycle_glass()
        elif kind == "theme":
            self._panel.toggle_theme()

    def set_active(self, idx):
        self._active = idx
        self._draw()

    def set_status(self, text, color):
        self._status = (text, color)
        self._draw()

    def set_compact(self, compact):
        if getattr(self, "_compact", False) == compact:
            return
        self._compact = compact
        self.configure(width=int((68 if compact else 208) * _UI_SCALE))
        self._bg = None
        self._key = None
        self._schedule_relayout()

    def _stop_jobs(self, _e=None):
        if self._cfg_job:
            try:
                self.after_cancel(self._cfg_job)
            except Exception:
                pass
            self._cfg_job = None

    def _start_wash_loop(self):
        """保留旧接口：底图现在是静态的，不再每 2.4 秒重画一次。"""
        return

    def _keep(self, ph):
        self._imgs.append(ph)
        return ph

    # ---- 绘制 ----
    def _draw(self):
        from PIL import ImageTk
        self.delete("all")
        self._imgs = []
        w = self.winfo_width() or self._side_w
        h = self.winfo_height() or 400
        S = _UI_SCALE
        compact = getattr(self, "_compact", False)
        if self._bg is not None:
            self.create_image(0, 0, image=self._bg, anchor="nw")
        self.create_line(w - 1, 0, w - 1, h, fill=C_LINE)
        pad = int(10 * S)
        logo_sz = int(30 * S)
        # ---- 品牌区
        if compact:
            ph = self._keep(ImageTk.PhotoImage(_pil_round(logo_sz, logo_sz, int(8 * S), C_ACCCONT)))
            x = (w - logo_sz) / 2
            self.create_image(x, int(24 * S), image=ph, anchor="nw")
            self.create_text(x + logo_sz / 2, int(24 * S) + logo_sz / 2,
                             text=ICO["wifi"], fill=C_ACC, font=(_ICO_FAM, -int(14 * S)))
        else:
            ph = self._keep(ImageTk.PhotoImage(_pil_round(logo_sz, logo_sz, int(8 * S), C_ACCCONT)))
            x0 = pad + int(2 * S)
            self.create_image(x0, int(22 * S), image=ph, anchor="nw")
            self.create_text(x0 + logo_sz / 2, int(22 * S) + logo_sz / 2,
                             text=ICO["wifi"], fill=C_ACC, font=(_ICO_FAM, -int(14 * S)))
            tx = x0 + logo_sz + int(10 * S)
            self.create_text(tx, int(24 * S), text="校园网控制台", anchor="nw",
                             fill=C_TXT, font=(_UI_FAM, 13, "bold"))
            self.create_text(tx, int(45 * S), text="ePortal 自动登录", anchor="nw",
                             fill=C_SUB, font=(_UI_FAM, 9))
        # ---- 导航项
        for i, (y0, y1) in enumerate(self._nav_geo):
            name, ico = self.NAV[i]
            active = i == self._active
            x0, x1 = pad, w - pad
            if active:
                ph = self._keep(ImageTk.PhotoImage(_pil_round(x1 - x0, y1 - y0, int(9 * S), C_ACCCONT)))
                self.create_image(x0, y0, image=ph, anchor="nw")
            elif self._hover == i:
                ph = self._keep(ImageTk.PhotoImage(_pil_round(
                    x1 - x0, y1 - y0, int(9 * S), _mix(C_SIDE, C_TXT, 0.05))))
                self.create_image(x0, y0, image=ph, anchor="nw")
            fg = C_ONACCCONT if active else C_SUB
            cy = (y0 + y1) / 2
            if compact:
                self.create_text(w / 2, cy, text=ICO[ico],
                                 fill=C_ACC if active else fg,
                                 font=(_ICO_FAM, -int(15 * S)))
            else:
                self.create_text(x0 + int(17 * S), cy, text=ICO[ico],
                                 fill=C_ACC if active else fg,
                                 font=(_ICO_FAM, -int(14 * S)))
                self.create_text(x0 + int(37 * S), cy, text=name, anchor="w",
                                 fill=fg, font=(_UI_FAM, 10, "bold" if active else "normal"))
        # ---- 底部：质感 / 主题 / 状态
        bx = pad + int(4 * S)
        rows = ((h - int(102 * S), "glass", ICO["glass"],
                 f"质感 · {_GLASS_NAME.get(_GLASS, _GLASS)}"),
                (h - int(72 * S), "theme",
                 ICO["sun"] if _THEME_NAME == "dark" else ICO["moon"],
                 "浅色模式" if _THEME_NAME == "dark" else "深色模式"))
        for yy, kind, ico, label in rows:
            if self._hover_kind == kind:
                ph = self._keep(ImageTk.PhotoImage(_pil_round(
                    w - pad * 2, int(24 * S), int(7 * S), _mix(C_SIDE, C_TXT, 0.05))))
                self.create_image(pad, yy - int(5 * S), image=ph, anchor="nw")
            ix = w / 2 if compact else bx + int(6 * S)
            cy = yy + int(6 * S)
            self.create_text(ix, cy, text=ico, fill=C_SUB,
                             font=(_ICO_FAM, -int(13 * S)))
            if not compact:
                self.create_text(bx + int(26 * S), cy, anchor="w", text=label,
                                 fill=C_SUB, font=(_UI_FAM, 9))
        # 底部状态（紧凑模式只有图标：圆点 + 延迟，往上收一点别贴窗口底边）
        txt, col = self._status
        if txt:
            if compact:
                parts = txt.split()
                ms = next((x for x in reversed(parts)
                           if any(ch.isdigit() for ch in x)), "")
                self.create_oval(w / 2 - 3 * S, h - int(46 * S),
                                 w / 2 + 4 * S, h - int(38 * S), fill=col, outline="")
                if ms:
                    self.create_text(w / 2, h - int(26 * S), text=ms, fill=col,
                                     font=(_UI_FAM, 8))
            else:
                ph = self._keep(ImageTk.PhotoImage(_pil_round(
                    w - pad * 2, int(26 * S), int(8 * S), _mix(C_SIDE, C_TXT, 0.035))))
                self.create_image(pad, h - int(38 * S), image=ph, anchor="nw")
                self.create_oval(pad + int(10 * S), h - int(27 * S),
                                 pad + int(16 * S), h - int(21 * S), fill=col, outline="")
                self.create_text(pad + int(22 * S), h - int(24 * S), anchor="w",
                                 text=txt, fill=col, font=(_UI_FAM, 9))

# ---------------------------------------------------------------- 主面板
class Panel(tk.Tk):
    def __init__(self, start_minimized=False):
        super().__init__()
        # ---- 高分屏适配（之前漏了：高缩放屏上窗口小得离谱、比例奇怪）
        self._scale = 1.0
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
            dpi = ctypes.windll.user32.GetDpiForSystem()
            self._scale = dpi / 96.0
            # tk 字体按"磅"渲染，必须告知真实 DPI，否则字全是小的
            self.tk.call("tk", "scaling", dpi / 72.0)
        except Exception:
            pass
        S = self._scale
        global _UI_SCALE
        _UI_SCALE = S
        # ---- 主题偏好（FlClash 式：深浅主题 + 液态玻璃三档，记忆在 config.ini）
        global _UI_FAM, _MONO_FAM, _ICO_FAM
        try:
            fams = set(tkfont.families(self))
            _UI_FAM = "MiSans" if "MiSans" in fams else "Microsoft YaHei UI"
            _MONO_FAM = ("JetBrains Mono" if "JetBrains Mono" in fams
                         else ("Cascadia Mono" if "Cascadia Mono" in fams else "Consolas"))
            _ICO_FAM = ("Segoe Fluent Icons" if "Segoe Fluent Icons" in fams
                        else "Segoe MDL2 Assets")
        except Exception:
            pass
        apply_theme(get_cfg("ui", "theme", "light") or "light",
                    get_cfg("ui", "glass", "standard") or "standard")
        self.title("校园网自动登录 · 控制面板")
        self._set_window_icon()
        # 记住上次的窗口位置/大小（拖到半屏、调好大小后关掉，下次原样恢复）
        last = get_cfg("ui", "last_geometry", "")
        if re.match(r"^\d+x\d+[+-]\d+[+-]\d+$", last):
            self.geometry(last)
        else:
            self.geometry(f"{int(1060 * S)}x{int(730 * S)}")
        # 最小尺寸要能缩到半屏（之前写死 960 逻辑宽，175% 缩放下 1680 物理
        # 像素 > 半屏 1280，用户根本拖不成半屏——2026-11-22 用户反馈）
        self.minsize(int(560 * S), int(440 * S))
        self.configure(bg=C_BG)

        self.q = queue.Queue()
        self._boot_ts = time.time()     # 开机首帧时刻，托盘用它判断「要不要先显示检测中」
        self.latency_hist = []          # 最近 120 次外网延迟
        self.light = {}                 # 轻量状态缓存
        self.heavy = {}                 # 重状态缓存
        self.wlan = {}                  # WiFi 详情缓存
        self.hs = {}                    # 热点状态缓存（开关/频段/设备/省电）
        self.stab = []                  # (时间, 延迟|None) 近 10 分钟采样，算在线率/抖动
        self.down_since = None          # 这一轮断流从什么时候开始
        self._down_toast_at = 0.0       # 断流提示限流
        self._wake_at = 0.0             # 上次踢守护的时间（限流 45 秒）
        self.stab_today = self._load_stab_today()
        self._auth_check_ts = 0.0
        self._orig_pwd = get_cfg("auth", "password")
        self._procs_hint = []
        self._procs_ready = False      # 首轮重采集完成前，卡片显示「检测中」而不是「未运行」
        self.auth_json = None
        self._daemon_wanted = True      # 用户没有主动停守护时，允许自动拉起
        self._last_auto_start = 0.0

        self._build_style()
        self._build_shell()
        builders = (self._build_overview, self._build_network,
                    self._build_settings, self._build_logs, self._build_about)
        for build, page in zip(builders, self.pages):
            build(page)

        self._page_idx = 0
        self.sidebar.set_active(0)
        self.pages[0].place(x=0, y=0, relwidth=1, relheight=1)
        self.sidebar._start_wash_loop()

        self.after(150, self._drain)
        self.after(300, self._light_tick)
        self.after(1500, self._heavy_tick)
        self.after(6000, self._ensure_daemon_at_launch)
        self.after(2500, self.refresh_mode_label)
        self.after(60000, self._auth_check_tick)
        self.after(1100, self._spark_pulse)
        self.after(80, self._apply_native_chrome)
        self._setup_tray()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if start_minimized:
            # 开机托盘常驻模式：不弹窗口，只留托盘图标（点开零等待）
            self.after(200, self.withdraw)
        else:
            # 打开时弹到最前面：否则藏在浏览器后面，体感就是"打不开"
            self.after(100, self._bring_to_front)

    def _bring_to_front(self):
        try:
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.after(400, lambda: self.attributes("-topmost", False))
            self.focus_force()
        except Exception:
            pass

    # ---------------- 原生窗口外观
    def _set_window_icon(self):
        """自己画一个应用图标（默认那只 Tk 羽毛太出戏）。"""
        try:
            from PIL import Image, ImageDraw, ImageTk
            s = 64
            img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.rounded_rectangle([2, 2, s - 3, s - 3], radius=14,
                                fill=_hex2rgb("#2f3a52") + (255,))
            col = _hex2rgb("#8b9cff") + (255,)
            for i, rr in enumerate((20, 13, 6)):
                d.arc([32 - rr, 32 - rr, 32 + rr, 32 + rr], start=205, end=335,
                      fill=col, width=3)
            d.ellipse([29, 40, 35, 46], fill=col)
            self._app_icon = ImageTk.PhotoImage(img)
            self.iconphoto(True, self._app_icon)
        except Exception:
            pass

    def _apply_native_chrome(self):
        """把原生标题栏刷成和界面同色（Win11），去掉那条惨白横条。"""
        try:
            import ctypes
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            dwm = ctypes.windll.dwmapi

            def cref(hexs):
                r, g, b = _hex2rgb(hexs)
                return r | (g << 8) | (b << 16)

            dark = ctypes.c_int(1 if _THEME_NAME == "dark" else 0)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            for attr, color in ((35, C_BG), (34, C_LINE)):
                val = ctypes.c_int(cref(color))
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val),
                                          ctypes.sizeof(val))
        except Exception:
            pass

    # ---------------- 托盘常驻
    def _setup_tray(self):
        """托盘图标：颜色随在线状态变化；关窗=缩到托盘，双击图标恢复。
        pystray 延迟到这一刻才导入——别拖慢窗口首帧。装了 pystray 才启用。
        2026-11-27：初始态改为「未知/灰」，不再一开机先挂个红的。"""
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception:
            self._tray = None
            return

        def make_img(color, ring=None):
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            if ring:
                d.ellipse([4, 4, 59, 59], fill=ring)
            d.ellipse([12, 12, 51, 51], fill=color)
            d.ellipse([26, 24, 38, 40], fill=(255, 255, 255, 60))
            return img

        self._tray_img = {
            "ok": make_img("#2fbf71"),      # 在线
            "bad": make_img("#e05a5a"),     # 外网不通
            "off": make_img("#8b93a3"),     # 还没测出来（启动头几秒）
        }
        self._tray_state = None
        menu = pystray.Menu(
            pystray.MenuItem("显示面板", lambda: self.post(self._show_from_tray),
                             default=True),
            pystray.MenuItem("一键自救", lambda: self.post(self.self_heal)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出程序", lambda: self.post(self._quit_app)),
        )
        self._tray = pystray.Icon("campus_panel", self._tray_img["off"],
                                  "校园网控制台 · 检测中", menu)
        threading.Thread(target=self._tray.run_detached, daemon=True).start()

    def _update_tray(self, online, ms=None):
        """online: True=在线 / False=不通 / None=未知。
        只在状态真的变了才 update_icon，避免每 2.5 秒刷新一次托盘。
        开机头 20 秒即使探测到「不通」也先显示灰色的检测中——那会儿往往只是
        守护还在登录，一开机就挂个红的会让人以为坏了。"""
        tray = getattr(self, "_tray", None)
        if not tray:
            return
        if online is False and time.time() - getattr(self, "_boot_ts", 0) < 20:
            online = None
        state = "ok" if online is True else ("bad" if online is False else "off")
        title = {"ok": "校园网控制台 · 在线", "bad": "校园网控制台 · 外网不通",
                 "off": "校园网控制台 · 检测中"}[state]
        if ms:
            title += f" · {int(ms)} ms"
        if state == getattr(self, "_tray_state", None):
            try:
                tray.title = title
            except Exception:
                pass
            return
        self._tray_state = state
        try:
            tray.title = title
            tray.icon = self._tray_img[state]
            tray.update_icon()
        except Exception:
            pass

    def _save_geometry(self):
        try:
            if self.state() == "normal":
                ini_write([("ui", "last_geometry", self.geometry())])
        except Exception:
            pass

    def _on_close(self):
        """点关闭 = 缩到托盘继续看状态（守护本来就在后台，面板只是仪表盘）。"""
        self._save_geometry()
        self.toast("已缩到托盘，双击托盘图标恢复；彻底退出在托盘右键")
        self.after(50, self.withdraw)

    def _show_from_tray(self):
        self.deiconify()
        self.lift()
        self.focus_force()
        # 回到窗口立刻补一次重数据，别让用户看到托盘期间的旧状态
        self.after(300, self._heavy_tick_force)

    def _quit_app(self):
        self._save_geometry()
        tray = getattr(self, "_tray", None)
        if tray:
            try:
                tray.stop()
            except Exception:
                pass
        self.destroy()

    # ---------------- 样式
    def _build_style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=C_CARD, foreground=C_TXT, bordercolor=C_LINE)
        st.configure("TCombobox", fieldbackground=C_CARD2, background=C_CARD2,
                     foreground=C_TXT, arrowcolor=C_SUB, bordercolor=C_LINE,
                     lightcolor=C_CARD2, darkcolor=C_CARD2)
        st.map("TCombobox", fieldbackground=[("readonly", C_CARD2)],
               foreground=[("readonly", C_TXT)])
        self.option_add("*TCombobox*Listbox.background", C_CARD2)
        self.option_add("*TCombobox*Listbox.foreground", C_TXT)
        self.option_add("*TCombobox*Listbox.selectBackground", C_SEL)
        st.configure("TSpinbox", fieldbackground=C_CARD2, background=C_CARD2,
                     foreground=C_TXT, arrowcolor=C_SUB, bordercolor=C_LINE,
                     lightcolor=C_CARD2, darkcolor=C_CARD2)
        st.configure("TEntry", fieldbackground=C_CARD2, foreground=C_TXT,
                     bordercolor=C_LINE, lightcolor=C_CARD2, darkcolor=C_CARD2,
                     insertcolor=C_TXT)
        st.configure("TCheckbutton", background=C_CARD, foreground=C_TXT,
                     focuscolor=C_CARD)
        st.map("TCheckbutton",
               background=[("active", C_CARD)],
               indicatorcolor=[("selected", C_ACC2), ("!selected", C_CARD2)])
        st.configure("TEntry", padding=(8, 5), fieldbackground=C_CARD2,
                     foreground=C_TXT, bordercolor=C_LINE,
                     lightcolor=C_LINE, darkcolor=C_LINE, insertcolor=C_TXT,
                     borderwidth=1, relief="flat")
        st.configure("TCombobox", padding=(8, 4), fieldbackground=C_CARD2,
                     background=C_CARD2, foreground=C_TXT,
                     bordercolor=C_LINE, arrowcolor=C_SUB, arrowsize=13)
        st.map("TCombobox", fieldbackground=[("readonly", C_CARD2)],
               foreground=[("readonly", C_TXT)], selectbackground=[("readonly", C_CARD2)],
               selectforeground=[("readonly", C_TXT)])
        try:
            st.configure("TSpinbox", padding=(8, 4), fieldbackground=C_CARD2,
                         foreground=C_TXT, bordercolor=C_LINE, arrowcolor=C_SUB,
                         arrowsize=13)
        except Exception:
            pass
        st.configure("Vertical.TScrollbar", background=C_CARD2, troughcolor=C_BG,
                     bordercolor=C_BG, arrowcolor=C_SUB, gripcount=0,
                     relief="flat")
        st.map("Vertical.TScrollbar",
               background=[("active", C_SEL), ("!active", C_CARD2)])
        st.configure("Horizontal.TScrollbar", background=C_CARD2, troughcolor=C_BG,
                     bordercolor=C_BG, arrowcolor=C_SUB, gripcount=0,
                     relief="flat")
        # 去掉上下箭头（clam 默认那两个小箭头在高分屏上像两道划痕）
        for orient in ("Vertical", "Horizontal"):
            try:
                st.layout(f"{orient}.TScrollbar", [
                    (f"{orient}.Scrollbar.trough", {
                        "sticky": "ns" if orient == "Vertical" else "ew",
                        "children": [(f"{orient}.Scrollbar.thumb", {
                            "expand": "1",
                            "sticky": "nswe" if orient == "Vertical" else "ew"})]})])
            except Exception:
                pass

    # ---------------- 骨架：液态玻璃侧栏 + 页面容器
    def _build_shell(self):
        # 防重复调用：先拆掉旧骨架，绝不叠出第二条状态栏
        for w in ("sidebar", "body", "_foot", "_foot_line"):
            try:
                getattr(self, w).destroy()
            except Exception:
                pass
        self.pages = []
        self._scrolls = []      # (画布, 内层窗口 id, 重钉宽度函数)：托盘恢复时兜底重排
        if not getattr(self, "_map_bound", False):
            # 子控件 Map 也会冒泡到顶层，所以里面做了防抖（60ms 只跑一次）
            self.bind("<Map>", self._on_map_refit, add="+")
            self._map_bound = True
        self.navs = []          # 兼容旧引用（现为侧栏代理，不再单独建按钮）
        self.glass = GlassEngine()

        self.sidebar = GlassSidebar(self, self, int(208 * self._scale))

        # 底部状态栏先占位，body 后 pack 才不会被挤成一条缝（旧版顺序反了）
        self._foot_line = tk.Frame(self, bg=C_LINE, height=1)
        self._foot = tk.Frame(self, bg=C_CARD, height=int(32 * self._scale))
        self._foot.pack(side="bottom", fill="x")
        self._foot.pack_propagate(False)
        self._foot_line.pack(side="bottom", fill="x", before=self._foot)

        self.body = tk.Frame(self, bg=C_BG)
        self.body.pack(side="left", fill="both", expand=True)
        # 窄窗口时导航栏自动收成纯图标（FlClash NavigationRail 同款自适应）。
        # 必须按整窗宽度判断：按 body 宽度会和侧栏宽度形成反馈回路无限
        # 振荡，事件风暴能直接把 Tk 干崩（实测踩过，进程无日志静默死亡）。
        self.body.bind("<Configure>", lambda e: self._fit_sidebar())
        for _ in self.sidebar.NAV:
            p = tk.Frame(self.body, bg=C_BG)
            self.pages.append(p)

        self.foot = tk.Label(self._foot, text="就绪", bg=C_CARD, fg=C_SUB,
                             font=(_UI_FAM, 9), anchor="w")
        self.foot.pack(side="left", padx=14)
        tk.Label(self._foot, text=f"配置：{CONFIG.name}", bg=C_CARD, fg=C_SUB,
                 font=(_UI_FAM, 9)).pack(side="right", padx=14)

    def _on_map_refit(self, _e=None):
        """窗口从托盘重新显示时，按当前宽度重钉每个滚动页的内层宽度。

        只靠画布 <Configure> 不够：withdrawn 期间内容曾按极窄宽度排过一次，
        内层窗口项的宽度会停在旧值（实测 2064 vs 画布 1473），恢复后右列被切。
        """
        if getattr(self, "_refit_job", None):
            return
        def run():
            self._refit_job = None
            for wrap, win, fit in getattr(self, "_scrolls", []):
                try:
                    if wrap.winfo_exists():
                        fit()
                except Exception:
                    pass
            self._schedule_ov_cols()
        self._refit_job = self.after(60, run)

    def _fit_sidebar(self):
        """窄窗口时导航栏自动收成纯图标。必须按整窗宽度判断：按 body 宽度
        会和侧栏宽度形成反馈回路无限振荡（实测踩过，能把 Tk 干崩）。"""
        W = self.winfo_width() / max(self._scale, 0.1)   # 逻辑宽
        compact = W < 700 if getattr(self.sidebar, "_compact", False) else W < 660
        self.sidebar.set_compact(compact)

    def switch(self, idx, animate=True):
        """切页：place 管理 + FlClash 式右滑入场动画。"""
        self._page_idx = idx
        self.sidebar.set_active(idx)
        for i, p in enumerate(self.pages):
            if i != idx:
                try:
                    if p.winfo_ismapped():
                        p.place_forget()
                except Exception:
                    pass
        p = self.pages[idx]
        if not p.winfo_ismapped():
            if animate:
                p.place(x=int(22 * self._scale), y=0, relwidth=1, relheight=1)
                self._slide_in(p, int(22 * self._scale))
            else:
                p.place(x=0, y=0, relwidth=1, relheight=1)
        else:
            p.place_configure(x=0)
        # 快速连点切页会打断滑入动画，页面可能停在中间、右边被窗口裁掉。
        # 兜底：260ms 后无论动画走没走完都强制归位。
        # 切主题会整层重建页面，这里的 p 那时可能已被销毁，必须判存在——
        # 否则这个回调抛 TclError，在 pythonw 下直接写进崩溃日志，看着像真崩了。
        self.after(260, lambda: self._settle_page(p))
        if idx == 1:
            self.refresh_mode_label()
            self.refresh_tray_autostart()   # 注册表查询放打开设置页时做，启动路径零负担
        if idx == 2:
            self.refresh_task_autostart()
        if idx == 3:
            self.load_log()

    def _settle_page(self, p):
        """切页动画的兜底归位：页面可能已被重建销毁，异常一律吞掉。"""
        try:
            if p.winfo_exists() and p.winfo_ismapped():
                p.place_configure(x=0)
        except Exception:
            pass

    def _slide_in(self, widget, x0, steps=9):
        """ease-out 滑入动画（FlClash 页面转场的手感）。"""
        if not widget.winfo_exists():
            return
        t = 1.0 - x0 / max(x0, 1) if x0 else 1.0
        nxt = max(0, x0 - int(x0 * 0.34) - 1)
        widget.place_configure(x=nxt)
        if nxt > 0:
            self.after(16, lambda: self._slide_in(widget, nxt, steps))
        else:
            widget.place_configure(x=0)

    def _schedule_ov_cols(self):
        """窗口变窄时把 6 张状态卡从 3 列改 2 列（防抖 120ms，避免拖窗口时反复重排）。"""
        if getattr(self, "_ov_job", None):
            return
        self._ov_job = self.after(120, self._layout_ov_cards)

    def _layout_ov_cards(self):
        self._ov_job = None
        grid = getattr(self, "_ov_grid", None)
        if not grid or not getattr(self, "ov_cards", None):
            return
        try:
            if not grid.winfo_exists():
                return
            w_logical = grid.winfo_width() / max(self._scale, 0.1)
        except Exception:
            return
        cols = 3 if w_logical >= 700 else 2
        if cols == self._ov_cols:
            return
        self._ov_cols = cols
        for c in self.ov_cards:
            c.grid_forget()
        for i, c in enumerate(self.ov_cards):
            r, cc = divmod(i, cols)
            c.grid(row=r, column=cc, sticky="nsew", padx=5, pady=5)
        for c in range(3):
            grid.columnconfigure(c, weight=1 if c < cols else 0,
                                 uniform="c" if c < cols else "")

    def _page_head(self, page, title, sub=""):
        bar = tk.Frame(page, bg=C_BG)
        bar.pack(fill="x", padx=24, pady=(18, 10))
        tk.Label(bar, text=title, bg=C_BG, fg=C_TXT,
                 font=(_UI_FAM, 19, "bold")).pack(side="left")
        if sub:
            tk.Label(bar, text="   " + sub, bg=C_BG, fg=C_SUB,
                     font=(_UI_FAM, 10)).pack(side="left", pady=(7, 0))
        return bar

    def _card(self, parent, title=None, side="top", **pack):
        card = RoundedCard(parent)
        if side == "top":
            card.pack(fill="x", padx=26, pady=6, **pack)
        card.layout()
        inner = card.inner
        if title:
            tk.Label(inner, text=title, bg=C_CARD, fg=C_SUB,
                     font=(_UI_FAM, 9, "bold"), anchor="w").pack(
                fill="x", padx=16, pady=(12, 4))
        return inner

    def toast(self, msg, level="info"):
        color = {"info": C_SUB, "ok": C_OK, "warn": C_WARN, "bad": C_BAD}[level]
        self.foot.configure(text=msg, fg=color)
        self._popup(msg, color)

    def _popup(self, msg, color):
        """M3 Snackbar：底部升起的通知，3.2 秒后自动消失。"""
        try:
            if getattr(self, "_snack", None) and self._snack.winfo_exists():
                self._snack.destroy()
        except Exception:
            pass
        self._snack = Snackbar(self, msg, color)
        self.after(3200, self._fade_popup)

    def _fade_popup(self):
        try:
            if getattr(self, "_snack", None) and self._snack.winfo_exists():
                self._snack.destroy()
        except Exception:
            pass
        self._snack = None

    def toggle_theme(self):
        new = "dark" if _THEME_NAME == "light" else "light"
        self._apply_theme_change(mode=new)

    def cycle_glass(self):
        order = ["none", "standard", "ultra"]
        nxt = order[(order.index(_GLASS) + 1) % 3]
        self._apply_theme_change(glass=nxt)
        self.toast(f"液态玻璃：{_GLASS_NAME[nxt]}", "ok")

    def _apply_theme_change(self, mode=None, glass=None):
        apply_theme(mode, glass)
        try:
            ini_write([("ui", "theme", _THEME_NAME), ("ui", "glass", _GLASS)])
        except Exception:
            pass
        self.rebuild_ui()

    def rebuild_ui(self):
        """主题/玻璃切换后整体重建 UI（逻辑与状态缓存不动，重建后立刻回填）。"""
        idx = getattr(self, "_page_idx", 0)
        for w in ("sidebar", "body", "_foot", "_foot_line"):
            try:
                getattr(self, w).destroy()
            except Exception:
                pass
        self._build_style()
        self._build_shell()
        builders = (self._build_overview, self._build_network,
                    self._build_settings, self._build_logs, self._build_about)
        for build, page in zip(builders, self.pages):
            build(page)
        self._page_idx = idx
        self.sidebar.set_active(idx)
        self.pages[idx].place(x=0, y=0, relwidth=1, relheight=1)
        self.sidebar._start_wash_loop()
        self._set_window_icon()
        self.after(60, self._apply_native_chrome)
        # 回填缓存状态，不等下一轮采集
        if self.light:
            try:
                self._apply_light(self.light)
            except Exception:
                pass
        if self.heavy or self._procs_hint:
            try:
                self._apply_heavy(self.heavy or {}, self.wlan or {},
                                  self._procs_hint or [], self.hs or {})
            except Exception:
                pass

    # ================= 总览 =================
    def _build_overview(self, page):
        # 窄窗（980×770 这种）下总览内容比窗口高，底部按钮和日志卡会被裁掉。
        # 整页套滚动容器，内容再多也能滚到，不再靠压高度硬塞。
        page = self._scroll_body(page, padx=0)
        self._page_head(page, "总览", "一眼看清现在走哪条网、通不通")

        # 顶部：状态大卡 + 延迟曲线（两卡等高）
        top = tk.Frame(page, bg=C_BG)
        top.pack(fill="x", padx=26, pady=(6, 2))
        top.columnconfigure(0, weight=3, uniform="top")
        top.columnconfigure(1, weight=2, uniform="top")

        hero = RoundedCard(top, min_h=150)
        hero.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        hero.layout()
        hb = hero.inner
        # FlClash 仪表盘同款状态圆环（必须先于 expand 的文字列 pack，
        # 否则空间被文字列吃光、圆环被挤成 0 宽——实测踩过）
        ringbox = tk.Frame(hb, bg=C_CARD)
        ringbox.pack(side="right", fill="y", padx=(0, 22), pady=12)
        self.ring = StatusRing(ringbox)
        self.ring.pack()
        hcol = tk.Frame(hb, bg=C_CARD)
        hcol.pack(side="left", fill="both", expand=True, padx=(20, 0), pady=16)
        tk.Label(hcol, text="当前网络状态", bg=C_CARD, fg=C_SUB,
                 font=(_UI_FAM, 9, "bold"), anchor="w").pack(anchor="w")
        self.hero_line = tk.Label(hcol, text="读取中…", bg=C_CARD, fg=C_TXT,
                                  font=(_UI_FAM, 19, "bold"), anchor="w",
                                  justify="left")
        self.hero_line.pack(anchor="w", pady=(3, 0), fill="x")
        self.hero_sub = tk.Label(hcol, text="", bg=C_CARD, fg=C_SUB,
                                 font=(_UI_FAM, 10), anchor="w", justify="left")
        self.hero_sub.pack(anchor="w", pady=(5, 0), fill="x")
        self.hero_hint = tk.Label(hcol, text="", bg=C_CARD, fg=C_ACC,
                                  font=(_UI_FAM, 9), anchor="w", justify="left")
        self.hero_hint.pack(anchor="w", pady=(2, 0), fill="x")
        # 文字换行宽度跟随卡片实际宽度（写死会裁字——实测踩过）
        # 初始必须先给一个小的 wraplength：否则 Label 按整句文本请求超宽，
        # 会把右边延迟卡挤出窗口（半屏下实测）。绑定改到 hcol 的实际宽度上。
        for lbl in (self.hero_line, self.hero_sub, self.hero_hint):
            lbl.configure(wraplength=int(230 * self._scale))
        hcol.bind(
            "<Configure>",
            lambda e: tuple(
                lbl.configure(wraplength=max(120, e.width - 2))
                for lbl in (self.hero_line, self.hero_sub, self.hero_hint)))

        chart = RoundedCard(top, min_h=150)
        chart.grid(row=0, column=1, sticky="nsew")
        chart.layout()
        cb = chart.inner
        ch_head = tk.Frame(cb, bg=C_CARD)
        ch_head.pack(fill="x", padx=(16, 22), pady=(12, 0))
        tk.Label(ch_head, text="外网延迟", bg=C_CARD, fg=C_SUB,
                 font=(_UI_FAM, 9, "bold")).pack(side="left")
        self.lat_val = tk.Label(ch_head, text="—", bg=C_CARD, fg=C_TXT,
                                font=(_MONO_FAM, 12, "bold"))
        self.lat_val.pack(side="right")
        self.spark = tk.Canvas(cb, bg=C_CARD, height=104, highlightthickness=0)
        self.spark.pack(fill="both", expand=True, padx=12, pady=(2, 2))
        self.stab_lbl = tk.Label(cb, text="稳定性  采样中…", bg=C_CARD, fg=C_SUB,
                                 font=(_UI_FAM, 8), anchor="w", justify="left")
        self.stab_lbl.pack(fill="x", padx=14, pady=(0, 10))
        self.stab_lbl.configure(wraplength=int(180 * self._scale))
        self.stab_lbl.bind("<Configure>",
                           lambda e: e.widget.configure(wraplength=max(80, e.width - 4)))
        self._sp_ph = 0.0

        # 横幅（重复进程告警等）：默认隐藏，有告警才显示（否则残留红条）
        self.banner = tk.Frame(page, bg=C_BG)
        self.banner.pack(fill="x", padx=26, pady=0)
        self.banner_card = RoundedCard(self.banner, bg=C_ERRCONT, radius=12)
        self.banner_ico = tk.Label(self.banner_card.inner, text=ICO["warn"],
                                   bg=C_ERRCONT, fg=C_ONERR,
                                   font=(_ICO_FAM, -14))
        self.banner_lbl = tk.Label(self.banner_card.inner, text="", bg=C_ERRCONT,
                                   fg=C_ONERR, font=(_UI_FAM, 9), anchor="w")
        self.banner_btn = FlatBtn(self.banner_card.inner, " 一键清理 ",
                                  self.fix_dupes, danger=True)
        self._banner_visible = False

        # 六张状态卡（等高等宽；窄窗自动从 3 列变 2 列，不然字被挤成两行）
        grid = tk.Frame(page, bg=C_BG)
        grid.pack(fill="x", padx=24, pady=(12, 2))
        for i in range(3):
            grid.columnconfigure(i, weight=1, uniform="c")
        for r in range(2):
            grid.rowconfigure(r, weight=1, uniform="r")
        self.cards = {}
        self._ov_grid = grid
        self.ov_cards = []
        self._ov_cols = 3
        for i, (key, title) in enumerate([
            ("wired", "有线网卡"), ("wlan", "无线网卡"), ("auth", "校园网认证"),
            ("exit", "默认出口"), ("daemon", "守护进程"), ("gateway", "认证网关"),
        ]):
            r, c = divmod(i, 3)
            card = RoundedCard(grid, min_h=96)
            card.grid(row=r, column=c, sticky="nsew", padx=5, pady=5)
            card.layout()
            self.ov_cards.append(card)
            inner = card.inner
            tk.Label(inner, text=title, bg=C_CARD, fg=C_SUB,
                     font=(_UI_FAM, 10)).pack(anchor="w", padx=16, pady=(12, 0))
            val = tk.Label(inner, text="—", bg=C_CARD, fg=C_TXT,
                           font=(_UI_FAM, 15, "bold"), anchor="w", justify="left")
            val.pack(anchor="w", padx=16, pady=(2, 0), fill="x")
            sub = tk.Label(inner, text="", bg=C_CARD, fg=C_SUB,
                           font=(_UI_FAM, 9), anchor="w", justify="left")
            sub.pack(anchor="w", padx=16, pady=(1, 10), fill="x")
            # 卡片文字跟随实际宽度换行：窄窗下长文案不再顶出卡片被裁
            for lbl in (val, sub):
                lbl.configure(wraplength=int(150 * self._scale))
                lbl.bind("<Configure>",
                         lambda e: e.widget.configure(
                             wraplength=max(80, e.width - 4)))
            self.cards[key] = (val, sub)
        grid.bind("<Configure>", lambda e: self._schedule_ov_cols())

        # 操作按钮：第一行只留三个高频动作 + 「更多」，低频操作默认收起，
        # 避免总览一上来就摆八个按钮劝退（2026-11-22 评审结论）
        acts = tk.Frame(page, bg=C_BG)
        acts.pack(fill="x", padx=26, pady=(6, 0))
        for i in range(4):
            acts.columnconfigure(i, weight=1, uniform="a")
        for i, (text, cmd, kw) in enumerate([
            ("一键自救", self.self_heal, {"accent": True}),
            ("立即登录", lambda: self.run_script("--login", "正在登录…"), {}),
            ("复制诊断", self.copy_diag, {}),
        ]):
            FlatBtn(acts, text, cmd, **kw).grid(row=0, column=i, sticky="ew", padx=5, pady=4)

        more_row = tk.Frame(acts, bg=C_BG)
        for i in range(4):
            more_row.columnconfigure(i, weight=1, uniform="b")
        more_open = {"v": False}

        def toggle_more():
            more_open["v"] = not more_open["v"]
            if more_open["v"]:
                more_row.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(0, 2))
                more_btn.set_text("收起操作 ▴")
            else:
                more_row.grid_remove()
                more_btn.set_text("更多操作 ▾")

        more_btn = FlatBtn(acts, "更多操作 ▾", lambda: None)
        more_btn._cmd = toggle_more
        more_btn.grid(row=0, column=3, sticky="ew", padx=5, pady=4)

        for i, (text, cmd, kw) in enumerate([
            ("立即检测", lambda: self.run_script("--check", "正在检测登录状态…"), {}),
            ("打开日志目录", lambda: os.startfile(str(LOG_DIR)), {}),
            ("启动守护", self.start_daemon, {}),
            ("停止守护", self.stop_daemon, {"danger": True}),
            ("网络模式设置", lambda: self.switch(1), {}),
        ]):
            r, c = divmod(i, 4)
            FlatBtn(more_row, text, cmd, **kw).grid(row=r, column=c, sticky="ew", padx=5, pady=4)
        more_row.grid(row=1, column=0, columnspan=4, sticky="ew")
        more_row.grid_remove()

        # 最近日志
        logcard = RoundedCard(page, min_h=176, fill=True)
        logcard.pack(fill="both", expand=True, padx=24, pady=(10, 16))
        logcard.layout()
        lb = logcard.inner
        lg_head = tk.Frame(lb, bg=C_CARD)
        lg_head.pack(fill="x", padx=16, pady=(12, 2))
        tk.Label(lg_head, text="最近日志", bg=C_CARD, fg=C_TXT,
                 font=(_UI_FAM, 10, "bold")).pack(side="left")
        more = tk.Label(lg_head, text="查看全部 ›", bg=C_CARD, fg=C_ACC,
                        font=(_UI_FAM, 9), cursor="hand2")
        more.pack(side="right")
        more.bind("<Button-1>", lambda e: self.switch(3))
        self.overview_log = tk.Text(lb, height=7, relief="flat", bd=0,
                                    bg=C_CARD, fg=C_TXT,
                                    font=(_MONO_FAM, 9), wrap="none",
                                    spacing1=1, spacing3=2,
                                    insertbackground=C_TXT,
                                    selectbackground=C_SEL)
        self.overview_log.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.overview_log.configure(state="disabled")

    def _spark_pulse(self):
        """延迟曲线末端光点呼吸循环。"""
        self._sp_ph = (self._sp_ph + 0.14) % (2 * math.pi)
        try:
            if self.spark.winfo_ismapped() and self.state() != "withdrawn":
                self.draw_spark()
        except Exception:
            pass
        self.after(110, self._spark_pulse)

    def draw_spark(self):
        c = self.spark
        c.delete("all")
        w = c.winfo_width() or 200
        h = c.winfo_height() or 62
        hist = self.latency_hist[-120:]
        if len(hist) < 2:
            c.create_text(w / 2, h / 2, text="暂无延迟数据", fill=C_SUB,
                          font=(_UI_FAM, 9))
            return
        vals = [v for v in hist if v is not None]
        mx = max(60, max(vals) * 1.2) if vals else 60
        pts, prev = [], None
        last_pt = None
        for i, v in enumerate(hist):
            x = 4 + (w - 8) * i / (len(hist) - 1)
            if v is None:
                prev = None
                c.create_line(x, 4, x, h - 4, fill=_mix(C_CARD, C_BAD, 0.35))
                continue
            y = h - 6 - (h - 12) * min(v, mx) / mx
            last_pt = (x, y)
            if prev:
                pts.append((prev, (x, y)))
            prev = (x, y)
        # 渐变面积填充（FlClash 流量图同款：曲线下方彩色渐隐）
        for p0, p1 in pts:
            ym = max(p0[1], p1[1])
            color = C_OK if ym < h * 0.6 else (C_WARN if ym < h * 0.85 else C_BAD)
            for k in range(1, 5):
                yy = ym + (h - 4 - ym) * k / 5
                c.create_line(p0[0], yy, p1[0], yy,
                              fill=_mix(C_CARD, color, 0.30 * (1 - k / 5)))
        for p0, p1 in pts:
            ym = max(p0[1], p1[1])
            color = C_OK if ym < h * 0.6 else (C_WARN if ym < h * 0.85 else C_BAD)
            c.create_line(p0[0], p0[1], p1[0], p1[1], fill=color,
                          width=1.8, smooth=True)
        # 末端呼吸光点
        if last_pt:
            r = 2.5 + 1.5 * math.sin(self._sp_ph)
            x, y = last_pt
            v = hist[-1]
            col = C_OK if (v or 0) < 50 else (C_WARN if (v or 0) < 120 else C_BAD)
            c.create_oval(x - r * 2.2, y - r * 2.2, x + r * 2.2, y + r * 2.2,
                          fill=_mix(C_CARD, col, 0.25), outline="")
            c.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="")

    # ================= 网络操作 =================
    # ---------------- 网络模式
    MODE_NAMES = {"smart": "智能模式", "hotspot": "热点模式", "wired": "网线模式",
                  "dual": "双通道模式"}

    def refresh_mode_label(self):
        def work():
            freeze = get_cfg("portal", "wifi_freeze", "0") == "1"
            dual = get_cfg("portal", "dual_link", "0") == "1"
            items = _read_metric_snapshot()
            auto = all(it["auto"] for it in items) if items else True
            if dual:
                mode = "dual"
            elif freeze:
                mode = "hotspot"
            elif not auto:
                eth = next((it for it in items if it["alias"] == "以太网"), None)
                mode = "wired" if eth and not eth["auto"] and eth["metric"] <= 30 else "custom"
            else:
                mode = "smart"
            text = {"smart": "当前：智能模式（自动跃点 + 全自动守护）",
                    "hotspot": "当前：热点模式（守护绝不碰 WiFi）",
                    "wired": "当前：网线模式（有线优先）",
                    "dual": "当前：双通道模式（有线 + 校园 WiFi 同时在线，热点常开）",
                    "custom": "当前：自定义跃点（可在下面手动调）"}[mode]
            # tkinter 控件只能在主线程改：包成 lambda 走队列回主线程
            def apply():
                self.mode_lbl.configure(text=text)
                for m2, btn in self.mode_btns.items():
                    btn.set_variant("accent" if m2 == mode else "tonal")
            self.post(apply)
        threading.Thread(target=work, daemon=True).start()

    def set_mode(self, mode):
        """三档模式一键切换：写配置 + 改跃点 + 自动重启守护 + 刷新标识。"""
        # 点击立即高亮（后台还在切换，别让按钮慢半拍）
        for m2, btn in self.mode_btns.items():
            btn.set_variant("accent" if m2 == mode else "tonal")
        self.toast(f"正在切换到{self.MODE_NAMES[mode]}（会弹管理员确认）…")

        def work():
            prev_dual = get_cfg("portal", "dual_link", "0") == "1"
            snapshot_metrics()                      # 可还原保险
            # 双通道为了强制连校园网会把「尊重手动」关掉；离开双通道时要还回去，
            # 否则以后你手动连热点，守护就不再尊重你的选择了。
            if prev_dual and mode != "dual":
                ini_write([("portal", "wifi_respect_manual", "1")])
            if mode == "smart":
                ini_write([("portal", "wifi_freeze", "0"), ("portal", "dual_link", "0")])
                res = ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
foreach ($n in '以太网','WLAN') {
  try { Set-NetIPInterface -InterfaceAlias $n -AddressFamily IPv4 -AutomaticMetric Enabled -ErrorAction Stop; $out += "$n 自动跃点" }
  catch { $out += "$n 失败: " + $_.Exception.Message }
}
$out -join "`n"
""")
            elif mode == "hotspot":
                ini_write([("portal", "wifi_freeze", "1"), ("portal", "dual_link", "0")])
                res = ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
try { Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 40 -ErrorAction Stop; $out += 'WLAN 跃点 40' } catch { $out += 'WLAN 失败: ' + $_.Exception.Message }
try { Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 120 -ErrorAction Stop; $out += '以太网 跃点 120' } catch { $out += '以太网 失败: ' + $_.Exception.Message }
$out -join "`n"
""")
            elif mode == "dual":
                # 双通道（特殊模式）：有线做主出口，校园 WiFi 并行在线，热点常开。
                # 同时把「尊重手动」关掉——否则你连过别的 WiFi，守护就不去连校园网了。
                ini_write([("portal", "wifi_freeze", "0"),
                           ("portal", "dual_link", "1"),
                           ("portal", "wifi_respect_manual", "0")])
                res = ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
try { Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 5 -ErrorAction Stop; $out += '以太网 跃点 5' } catch { $out += '以太网 失败: ' + $_.Exception.Message }
try { Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 60 -ErrorAction Stop; $out += 'WLAN 跃点 60' } catch { $out += 'WLAN 失败: ' + $_.Exception.Message }
$out -join "`n"
""")
            else:  # wired
                ini_write([("portal", "wifi_freeze", "0"), ("portal", "dual_link", "0")])
                ip = self._eth_ip()
                ok = False
                if ip:
                    out = run([PING, "223.5.5.5", "-n", "4", "-w", "2000", "-S", ip], timeout=25)
                    ok = out.count("TTL=") >= 2
                if not ok and not (self.light or {}).get("wired_up"):
                    self.post(self.toast,
                              "网线没插好/没通，切网线模式会断网，已保持原模式", "warn")
                    self.post(self.refresh_mode_label)
                    return
                res = ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
try { Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 5 -ErrorAction Stop; $out += '以太网 跃点 5' } catch { $out += '以太网 失败: ' + $_.Exception.Message }
try { Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 60 -ErrorAction Stop; $out += 'WLAN 跃点 60' } catch { $out += 'WLAN 失败: ' + $_.Exception.Message }
$out -join "`n"
""")
            # 自动重启守护，让新配置立即生效
            ps(f"Stop-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
            kill_daemons()
            time.sleep(1)
            ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
            # 双通道：切完立刻把校园 WiFi 连上、热点开起来，不用干等守护下一轮
            if mode == "dual":
                ssid = (get_cfg("portal", "wifi_ssid", "").split(",") or [""])[0].strip()
                if ssid:
                    ps(f"netsh wlan connect name='{ssid}' interface='WLAN'", timeout=25)
                time.sleep(2)
                hot = ps(hotspot_set_script(True), timeout=60)
                if "state=On" in hot:
                    self.post(self.toast, "已切到双通道：有线 + WiFi 同时在线，热点已开", "ok")
                else:
                    self.post(self.toast,
                              "已切到双通道，但热点没开起来（可到热点卡手动开一次）", "warn")
            else:
                # 离开双通道顺手把热点收掉，别留个没人管的热点。
                # 但切到「热点保护」时例外——用户就是要用热点，关掉等于打脸。
                if prev_dual and mode != "hotspot":
                    ps(hotspot_set_script(False), timeout=60)
                self.post(self.toast, f"已切换到{self.MODE_NAMES[mode]}，守护已自动重启", "ok")
            self.post(self.refresh_mode_label)
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def _build_network(self, page):
        page = self._scroll_body(page, padx=0)   # 高级区展开后比窗口高，整页可滚
        self._page_head(page, "网络操作", "日常只用选一个模式，其余交给后台")

        # ---- 网络模式：唯一的明面功能（四选一 + 点击立即高亮）
        card0 = self._card(page, "网络模式（四选一，切换后自动重启后台）")
        row0 = tk.Frame(card0, bg=C_CARD)
        row0.pack(fill="x", padx=16, pady=(0, 4))
        for i in range(4):
            row0.columnconfigure(i, weight=1, uniform="m")
        self.mode_btns = {}
        for i, (label, mode) in enumerate([("智能（推荐）", "smart"),
                                           ("热点保护", "hotspot"), ("强制有线", "wired"),
                                           ("双通道", "dual")]):
            b = FlatBtn(row0, label, lambda m=mode: self.set_mode(m))
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 8), pady=4)
            self.mode_btns[mode] = b
        self.mode_lbl = tk.Label(card0, text="", bg=C_CARD, fg=C_ACC,
                                 font=(_UI_FAM, 9, "bold"), anchor="w")
        self.mode_lbl.pack(anchor="w", padx=16, pady=(0, 10))
        tk.Label(card0, text="智能：自动判断上网走哪条，后台全自动（日常用这个）\n"
                            "热点保护：后台绝不碰 WiFi，手机热点怎么连都不会被掐断\n"
                            "强制有线：优先走网线，切换前先实测能不能上网，不通不切\n"
                            "双通道：有线 + 校园 WiFi 同时在线，并自动开热点（带宽不叠加，\n"
                            "        两条共用同一个账号的出口限速，买的是冗余不是提速）",
                 bg=C_CARD, fg=C_SUB, font=(_UI_FAM, 8),
                 justify="left").pack(anchor="w", padx=16, pady=(0, 10))

        # ---- 平板热点：开关 / 频段 / 已连设备 / 实时流量 / 保畅体检
        # Windows 的移动热点只能从设置里开，这里包一层 WinRT 接口直接开，
        # 并把「平板能不能跑顺」的关键指标（频段、出口、省电、速率）摆在一张卡上。
        cardh = self._card(page, "平板热点（平板、手机连本机热点）")
        hrow = tk.Frame(cardh, bg=C_CARD)
        hrow.pack(fill="x", padx=16, pady=(0, 2))
        self.hs_badge = tk.Label(hrow, text="读取中…", bg=C_CARD, fg=C_SUB,
                                 font=(_UI_FAM, 10, "bold"), anchor="w")
        self.hs_badge.pack(side="left")
        self.hs_meta = tk.Label(cardh, text="", bg=C_CARD, fg=C_SUB,
                                font=(_UI_FAM, 9), anchor="w", justify="left")
        self.hs_meta.pack(fill="x", padx=16, pady=(2, 0))
        self.hs_rate = tk.Label(cardh, text="实时  ↓ —  ↑ —", bg=C_CARD, fg=C_TXT,
                                font=(_MONO_FAM, 10), anchor="w", justify="left")
        self.hs_rate.pack(fill="x", padx=16, pady=(2, 0))
        self.hs_dev = tk.Label(cardh, text="", bg=C_CARD, fg=C_SUB,
                               font=(_UI_FAM, 8), anchor="w", justify="left")
        self.hs_dev.pack(fill="x", padx=16, pady=(2, 0))
        self.hs_hint = tk.Label(cardh, text="首轮采集还没回来，稍等一下…", bg=C_CARD,
                                fg=C_SUB, font=(_UI_FAM, 8), anchor="w", justify="left")
        for lbl in (self.hs_meta, self.hs_rate, self.hs_dev, self.hs_hint):
            lbl.configure(wraplength=int(430 * self._scale))
            lbl.bind("<Configure>",
                     lambda e: e.widget.configure(wraplength=max(120, e.width - 4)))
        hbtns = tk.Frame(cardh, bg=C_CARD)
        hbtns.pack(fill="x", padx=16, pady=(2, 4))
        for i in range(6):
            hbtns.columnconfigure(i, weight=1, uniform="h")
        for i, (text, cmd, kw) in enumerate([
            ("开热点", lambda: self.hs_switch(True), {"accent": True}),
            ("关热点", lambda: self.hs_switch(False), {}),
            ("热点设置", self.hs_open_settings, {}),
        ]):
            FlatBtn(hbtns, text, cmd, **kw).grid(row=0, column=i * 2, columnspan=2,
                                                 sticky="ew", padx=3, pady=3)
        for i, (text, cmd, kw) in enumerate([
            ("保畅体检", self.hs_check, {}),
            ("一键保畅", self.hs_boost, {}),
        ]):
            FlatBtn(hbtns, text, cmd, **kw).grid(row=1, column=i * 3, columnspan=3,
                                                 sticky="ew", padx=3, pady=3)
        self.hs_hint.pack(fill="x", padx=16, pady=(0, 12))

        # ---- 高级选项：出口优先级 / WiFi 管理 / 诊断修复（默认折叠）
        # 这些都是极客操作：改跃点、手动连 WiFi 平时直接用 Windows 设置就行。
        self.net_adv_open = False
        adv_head = tk.Frame(page, bg=C_BG)
        adv_head.pack(fill="x", padx=26, pady=(4, 0))
        self.net_adv_toggle = FlatBtn(adv_head, "高级选项 ▸  出口优先级 / WiFi 管理 / 诊断修复",
                                      self.toggle_net_advanced)
        self.net_adv_toggle.pack(side="left")
        self.net_adv_wrap = tk.Frame(page, bg=C_BG)

        card = self._card(self.net_adv_wrap, "出口优先级（改系统跃点，管理员权限）")
        row = tk.Frame(card, bg=C_CARD)
        row.pack(fill="x", padx=16, pady=(0, 12))
        for i in range(3):
            row.columnconfigure(i, weight=1, uniform="p")
        tk.Label(card, text="日常推荐用「智能模式」，这里的跃点开关一般用不上：\n"
                            "插网线自动走有线；拔线后要不要切校园 WiFi 由 config 的\n"
                            "wifi_auto 决定（=0 表示不切）。\n"
                            "认证永远走网线（源地址绑定），刷网页走哪条由跃点决定。",
                 bg=C_CARD, fg=C_SUB, font=(_UI_FAM, 8),
                 justify="left").pack(anchor="w", padx=16, pady=(0, 8))
        for i, (text, cmd, kw) in enumerate([
            ("恢复自动跃点", self.restore_auto_metric, {"accent": True}),
            ("有线优先", lambda: self.set_priority("eth"), {}),
            ("无线优先", lambda: self.set_priority("wifi"), {}),
            ("还原跃点修改", self.restore_metric_backup, {}),
            ("查看当前跃点", self.show_metrics, {}),
        ]):
            r, c = divmod(i, 3)
            FlatBtn(row, text, cmd, **kw).grid(row=r, column=c, sticky="ew",
                                               padx=3, pady=3)

        card2 = self._card(self.net_adv_wrap, "WiFi 管理（一般直接用 Windows 的 WiFi 设置更顺手）")
        wifi_row = tk.Frame(card2, bg=C_CARD)
        wifi_row.pack(fill="x", padx=16, pady=(0, 4))
        wifi_row.columnconfigure(0, weight=1)
        self.cb_ssid = ttk.Combobox(wifi_row, state="readonly",
                                    postcommand=self.scan_wifi)
        self.cb_ssid.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=6)
        FlatBtn(wifi_row, "连接", self.connect_wifi, accent=True).grid(row=0, column=1, padx=(0, 6), pady=4)
        FlatBtn(wifi_row, "断开", self.disconnect_wifi, danger=True).grid(row=0, column=2, pady=4)
        tk.Label(card2, text="连热点：先在手机开热点，下拉框会自动扫描，选中点连接。"
                            "程序检测到你手动连了非校园网，会自动让路、不断你网。",
                 bg=C_CARD, fg=C_SUB, font=(_UI_FAM, 8),
                 justify="left").pack(anchor="w", padx=16, pady=(0, 10))

        card3 = self._card(self.net_adv_wrap, "诊断与修复")
        box = tk.Frame(card3, bg=C_CARD)
        box.pack(fill="x", padx=16, pady=(0, 12))
        for i in range(4):
            box.columnconfigure(i, weight=1, uniform="d")
        for i, (text, cmd, kw) in enumerate([
            ("一键体检", self.diagnose, {}),
            ("稳定性压测", self.ping_test, {}),
            ("清 DNS 缓存", self.flush_dns, {}),
            ("重启无线网卡", lambda: self.restart_adapter("WLAN"), {}),
            ("重启有线网卡", lambda: self.restart_adapter("以太网"), {}),
            ("关闭网卡节能", self.disable_powersave, {}),
            ("还原节能设置", self.restore_powersave, {}),
        ]):
            r, c = divmod(i, 4)
            FlatBtn(box, text, cmd, **kw).grid(row=r, column=c, sticky="ew",
                                               padx=3, pady=3)

        outcard = RoundedCard(page, min_h=200)
        self._net_out_card = outcard
        outcard.pack(fill="x", padx=24, pady=(10, 16))
        outcard.layout()
        ob = outcard.inner
        oh = tk.Frame(ob, bg=C_CARD)
        oh.pack(fill="x", padx=16, pady=(12, 4))
        tk.Label(oh, text="操作输出", bg=C_CARD, fg=C_TXT,
                 font=(_UI_FAM, 10, "bold")).pack(side="left")
        tk.Label(oh, text="按钮跑完的结果都落在这里", bg=C_CARD, fg=C_SUB,
                 font=(_UI_FAM, 9)).pack(side="right")
        self.net_out = tk.Text(ob, height=7, relief="flat", bd=0, bg=C_CARD,
                               fg=C_TXT, font=(_MONO_FAM, 10), wrap="word",
                               spacing1=2, spacing3=3, insertbackground=C_TXT,
                               selectbackground=C_SEL)
        self.net_out.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self.net_out.configure(state="disabled")
        self._net_print("点上面的按钮开始操作，结果显示在这里。")

    def toggle_net_advanced(self):
        """网络操作页高级选项折叠/展开。"""
        self.net_adv_open = not self.net_adv_open
        if self.net_adv_open:
            self.net_adv_wrap.pack(fill="both", expand=True,
                                   before=getattr(self, "_net_out_card", None))
            self.net_adv_toggle.set_text("收起高级选项 ▴")
        else:
            self.net_adv_wrap.pack_forget()
            self.net_adv_toggle.set_text("高级选项 ▸  出口优先级 / WiFi 管理 / 诊断修复")

    def _net_print(self, text):
        self.net_out.configure(state="normal")
        self.net_out.delete("1.0", "end")
        self.net_out.insert("1.0", text)
        self.net_out.configure(state="disabled")

    def _net_append(self, text):
        self.net_out.configure(state="normal")
        self.net_out.insert("end", "\n" + text)
        self.net_out.see("end")
        self.net_out.configure(state="disabled")

    def _eth_ip(self):
        return self.light.get("wired_ip") or ""

    # ---------------- 平板热点
    def _hs_labels_ok(self):
        try:
            return bool(self.hs_badge.winfo_exists())
        except Exception:
            return False

    def _hs_band_text(self):
        b = (self.hs or {}).get("band") or ""
        return {"FiveGigahertz": "5GHz", "TwoPointFourGigahertz": "2.4GHz",
                "Auto": "自动", "Unknown": "未知"}.get(b, b or "—")

    def _render_wlan_card(self, r):
        """总览「无线网卡」卡：热点开着就说热点，否则说 WiFi 连接。
        双通道模式下这枚网卡是「既连校园 AP、又当热点」两个身份，要一起说清楚。"""
        v, s = self.cards["wlan"]
        hs = self.hs or {}
        if hs.get("state") == "On":
            try:
                n = int(hs.get("clients") or 0)
            except Exception:
                n = 0
            dual = get_cfg("portal", "dual_link", "0") == "1"
            if dual and r.get("wlan_up") and self.wlan.get("ssid"):
                v.configure(text="校园WiFi + 热点", fg=C_OK)
                s.configure(text=f"{self.wlan.get('ssid')} · 热点{self._hs_band_text()} {n} 台 · "
                                 f"出口 {hs.get('src') or '—'}")
            else:
                v.configure(text="热点共享", fg=C_OK)
                s.configure(text=f"{self._hs_band_text()} · {n} 台设备 · 出口 {hs.get('src') or '—'}")
            return
        v.configure(text="已连接" if r["wlan_up"] else "断开", fg=C_OK if r["wlan_up"] else C_BAD)
        s.configure(text=f"{self.wlan.get('ssid') or ''} {self.wlan.get('signal') or ''}".strip() or "未连接")

    def _apply_hotspot(self, info):
        """把热点状态画到卡片上。热点关着也照常显示，方便直接从面板开。"""
        prev_ips = {d.get("ip") for d in (self.hs or {}).get("devices") or [] if d.get("ip")}
        self.hs = info or {}
        if not self._hs_labels_ok():
            return                      # 主题切换把页面重建了，等下一轮
        h = self.hs
        if not h:
            self.hs_badge.configure(text="热点状态读不到", fg=C_WARN)
            self.hs_meta.configure(text="WinRT 查询失败；点「热点设置」看系统里到底是什么状态。")
            self.hs_dev.configure(text="")
            self.hs_hint.configure(text="命令行查询偶尔会被安全软件拦一下，重开面板或点「保畅体检」再试。")
            return
        on = h.get("state") == "On"
        band = self._hs_band_text()
        try:
            n = int(h.get("clients") or 0)
        except Exception:
            n = 0
        self.hs_badge.configure(text=("热点已开 · " if on else "热点已关 · ") + band,
                                fg=C_OK if on else C_SUB)
        self.hs_meta.configure(
            text=f"名称 {h.get('ssid') or '—'} ｜ 出口 {h.get('src') or '—'} ｜ "
                 f"在线 {n} 台 ｜ 本机 {h.get('ip') or '192.168.137.1'}")
        devs = h.get("devices") or []
        if on and devs:
            self.hs_dev.configure(text="已连：" + "、".join(
                f"{d.get('ip')}（{d.get('mac')}）" for d in devs[:4]))
            new = [d for d in devs if d.get("ip") and d.get("ip") not in prev_ips]
            if prev_ips and new:
                self.toast(f"设备已连上：{new[0].get('ip')}", "ok")
        elif on:
            self.hs_dev.configure(text="已连：暂无设备")
        else:
            self.hs_dev.configure(text="已连：—")
        if not on:
            self.hs_hint.configure(text="点「开热点」直接开，不用去 Windows 设置里翻。"
                                        "平板搜到「%s」输入密码即可。" % (h.get("ssid") or "热点名"))
            return
        tips = []
        if h.get("band") == "TwoPointFourGigahertz":
            tips.append("现在是 2.4GHz：干扰大、跑不快，点「热点设置」把频段改成 5GHz。")
        src = h.get("src") or ""
        if src and "以太网" not in src:
            tips.append(f"共享出口是「{src}」：电脑用无线同时发热点，同一张网卡分时，速度至少减半；插网线再发热点才快。")
        if h.get("ps_mode") not in ("", "0", None):
            tips.append("无线网卡省电没关，掉速断流时点「关闭网卡节能」。")
        if get_cfg("portal", "wifi_freeze", "0") != "1":
            tips.append("模式不是「热点保护」：认证掉线会把热点顶掉，点「一键保畅」自动切。")
        if not tips:
            tips.append("配置没问题：5GHz + 有线出口。平板卡就点「保畅体检」。")
        self.hs_hint.configure(text=" ".join(tips))

    def hs_switch(self, on):
        if on:
            ssid = (self.wlan or {}).get("ssid") or ""
            if (self.wlan or {}).get("connected") and ssid:
                self.toast(f"正在开热点（会断开当前 WiFi「{ssid}」）…")
            else:
                self.toast("正在开热点…")
        else:
            self.toast("正在关热点…")
        if self._hs_labels_ok():
            self.hs_badge.configure(text="热点切换中…", fg=C_WARN)

        def work():
            res = ps(hotspot_set_script(on), timeout=60)
            ok = ("state=" + ("On" if on else "Off")) in res
            info = hotspot_status()
            self.post(self._apply_hotspot, info)
            msg = ("热点已开" if ok else "热点没开起来，去「热点设置」手动开") if on else \
                  ("热点已关" if ok else "热点没关掉，去「热点设置」手动关")
            self.post(self.toast, msg, "ok" if ok else "warn")
            self.post(self._net_append, res)
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def hs_boost(self):
        """一键保畅：切「热点保护」+ 关无线省电，合并成一次 UAC。"""
        if (self.hs or {}).get("state") != "On":
            self.toast("热点还没开，先点「开热点」", "warn")
            return
        need_freeze = get_cfg("portal", "wifi_freeze", "0") != "1"
        pm = (self.hs or {}).get("ps_mode")
        need_ps = pm not in ("0", "", None)
        if not need_freeze and not need_ps:
            self.toast("已经是保畅配置：热点保护 + 省电已关", "ok")
            return
        self.toast("正在保畅（会弹一次管理员确认）…")

        def work():
            snapshot_metrics()
            snapshot_powersave()
            lines = ["$ErrorActionPreference='Continue'", "$out = @()"]
            if need_freeze:
                lines += [
                    "try { Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 "
                    "-InterfaceMetric 40 -ErrorAction Stop; $out += 'WLAN 跃点 40' } "
                    "catch { $out += 'WLAN: ' + $_.Exception.Message }",
                    "try { Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 "
                    "-InterfaceMetric 120 -ErrorAction Stop; $out += '以太网 跃点 120' } "
                    "catch { $out += '以太网: ' + $_.Exception.Message }",
                ]
            if need_ps:
                lines.append(
                    "try { Set-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword "
                    "'MIMOPowerSaveMode' -RegistryValue 0 -ErrorAction Stop; "
                    "$out += '无线 MIMO 省电已关' } "
                    "catch { $out += '省电: ' + $_.Exception.Message }")
            lines.append('$out -join "`n"')
            res = ps_admin("\n".join(lines))
            if need_freeze:
                # 保畅要的是「守护别碰 WiFi」，和双通道互斥，顺手关掉双通道
                ini_write([("portal", "wifi_freeze", "1"), ("portal", "dual_link", "0")])
                ps(f"Stop-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
                kill_daemons()
                time.sleep(1)
                ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
            done = ([("已切热点保护") if need_freeze else ""] +
                    [("已关无线省电") if need_ps else ""])
            done = [d for d in done if d]
            self.post(self._net_print, "保畅已应用：" + "，".join(done) + "\n" + res)
            self.post(self.toast, "、".join(done) +
                      ("（守护已重启）" if need_freeze else ""), "ok")
            self.post(self.refresh_mode_label)
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def hs_open_settings(self):
        try:
            os.startfile("ms-settings:network-mobilehotspot")
        except Exception:
            self.toast("打不开系统设置：Win+R 输入 ms-settings:network-mobilehotspot", "warn")

    def hs_check(self):
        """保畅体检：频段 / 出口 / 守护模式 / 网卡省电 / 平板与本机延迟丢包 / 抢网程序。"""
        self._net_print("正在体检热点（约 10 秒，会 ping 平板和外网各 10 包）…")

        def work():
            h = hotspot_status()
            lines = []
            on = h.get("state") == "On"
            band = {"FiveGigahertz": "5GHz", "TwoPointFourGigahertz": "2.4GHz",
                    "Auto": "自动"}.get(h.get("band") or "", h.get("band") or "—")
            lines.append(f"热点：{'已开' if on else '未开'}｜名称 {h.get('ssid') or '—'}｜"
                         f"频段 {band}｜在线 {int(h.get('clients') or 0)} 台")
            src = h.get("src") or "—"
            lines.append("① 共享出口：" + src +
                         (" ✅ 有线出口，不和热点抢射频" if "以太网" in src else
                          " ⚠ 不是有线：同一张无线网卡既连网又发热点会分时，速度至少减半"))
            lines.append("② 频段：" + ("5GHz ✅ 干扰少、速率高" if h.get("band") == "FiveGigahertz"
                                       else "不是 5GHz ❌ 点「热点设置」把网络频段改成 5GHz"))
            lines.append("③ 守护模式：" + ("热点保护 ✅ 守护不会去连校园 WiFi"
                                          if get_cfg("portal", "wifi_freeze", "0") == "1"
                                          else "未开热点保护 ⚠ 认证掉线时守护可能切 WiFi、把热点顶掉"))
            pm = h.get("ps_mode")
            lines.append("④ 无线省电：" + ("已关 ✅" if pm in ("0",) else
                                          ("读不到，跳过" if pm in ("", None) else
                                           f"MIMO 省电={pm} ⚠ 点「关闭网卡节能」")))
            # 平板 ↔ 本机、本机 ↔ 外网 两路并行 ping，各 10 包，总耗时减半
            devs = h.get("devices") or []
            target = (devs[0].get("ip") if devs else "") or h.get("ip") or "192.168.137.1"
            res = {}

            def _p(key, host):
                res[key] = ping_stats(run([PING, host, "-n", "10", "-w", "1500"], timeout=25))

            t1 = threading.Thread(target=_p, args=("lan", target), daemon=True)
            t2 = threading.Thread(target=_p, args=("wan", "223.5.5.5"), daemon=True)
            t1.start()
            t2.start()
            t1.join(20)
            t2.join(20)
            st = res.get("lan") or ping_stats("")
            if not on:
                lines.append("⑤ 内网链路：热点没开，跳过")
            elif st["avg"] is None:
                lines.append(f"⑤ 内网链路：ping {target} 无响应 ⚠ 平板可能休眠或已断开")
            else:
                jit = (st["max"] - st["min"]) if (st["min"] is not None and st["max"] is not None) else None
                lines.append(f"⑤ 内网链路：ping {target} 平均 {st['avg']}ms"
                             + (f"（{st['min']}~{st['max']}ms，抖动 {jit}ms）" if jit is not None else "")
                             + f"，丢包 {st['loss'] if st['loss'] is not None else '?'}/10"
                             + (" ✅" if (st["loss"] in (0, None) and st["avg"] <= 30) else
                                " ⚠ 抖动/丢包偏大，优先查距离、频段、平板省电"))
            # 本机出口抖动：平板上网的瓶颈通常在这一段
            w = res.get("wan") or ping_stats("")
            if w["avg"] is None:
                lines.append("⑥ 外网：ping 不通（校园网掉线或代理拦截）")
            else:
                jit = (w["max"] - w["min"]) if (w["min"] is not None and w["max"] is not None) else None
                lines.append(f"⑥ 外网：平均 {w['avg']}ms"
                             + (f"（抖动 {jit}ms）" if jit is not None else "")
                             + f"，丢包 {w['loss'] if w['loss'] is not None else '?'}/10"
                             + (" ✅" if (w["loss"] in (0, None) and w["avg"] <= 100) else
                                " ⚠ 外网本身在抖，平板卡不是热点的问题"))
            # 抢网大户：只查最常见的下载源，不猜、不杀进程
            hogs = []
            try:
                import psutil
                names = {"OneDrive.exe": "OneDrive 同步", "steam.exe": "Steam 下载",
                         "Thunder.exe": "迅雷", "ThunderPlatform.exe": "迅雷",
                         "baidunetdisk.exe": "百度网盘", "qBittorrent.exe": "qBittorrent",
                         "utorrent.exe": "uTorrent", "BCDownloader.exe": "比特彗星"}
                for p in psutil.process_iter(["name"]):
                    nm = p.info.get("name") or ""
                    if nm in names and names[nm] not in hogs:
                        hogs.append(names[nm])
                for svc, label in (("wuauserv", "Windows 更新"), ("DoSvc", "传递优化下载")):
                    try:
                        if psutil.win_service_get(svc).status() == "running":
                            hogs.append(label)
                    except Exception:
                        pass
            except Exception:
                pass
            lines.append("⑦ 可能抢网的本机程序：" +
                         ("、".join(hogs) + "（正在跑，可能在下大文件；平板卡时先暂停它们）"
                          if hogs else "没发现常见下载源 ✅"))
            # 结论
            bad = []
            if h.get("band") == "TwoPointFourGigahertz":
                bad.append("频段改 5GHz")
            if "以太网" not in src:
                bad.append("改有线共享")
            if get_cfg("portal", "wifi_freeze", "0") != "1":
                bad.append("切热点保护模式")
            if pm not in ("0", "", None):
                bad.append("关网卡节能")
            lines.append("\n结论：" + (("先改这几项，不改平板会卡或热点被顶掉：" + "、".join(bad))
                                       if bad else "热点配置没问题；平板仍卡就按⑦暂停抢网程序"))
            self.post(self._net_print, "\n".join(lines))
            self.post(self._apply_hotspot, h)
        threading.Thread(target=work, daemon=True).start()

    def restore_metric_backup(self):
        """把跃点还原到本面板第一次修改前的状态（快照在首次修改时拍下）。"""
        f = APP_DIR / "metric_backup.json"
        if not f.exists():
            self._net_print("没有找到跃点备份——说明面板还没改过跃点，或者已经是原始状态。")
            self.toast("无可还原的跃点备份", "warn")
            return
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            self._net_print("跃点备份文件损坏，无法还原。")
            return
        lines = ["$ErrorActionPreference='Continue'", "$out = @()"]
        for it in data.get("items", []):
            alias, metric, auto = it["alias"], it["metric"], it["auto"]
            if auto:
                lines.append(
                    f"try {{ Set-NetIPInterface -InterfaceAlias '{alias}' -AddressFamily IPv4 "
                    f"-AutomaticMetric Enabled -ErrorAction Stop; $out += '{alias} 已还原自动跃点' }} "
                    f"catch {{ $out += '{alias} 还原失败: ' + $_.Exception.Message }}")
            else:
                lines.append(
                    f"try {{ Set-NetIPInterface -InterfaceAlias '{alias}' -AddressFamily IPv4 "
                    f"-InterfaceMetric {metric} -AutomaticMetric Disabled -ErrorAction Stop; "
                    f"$out += '{alias} 已还原为固定跃点 {metric}' }} "
                    f"catch {{ $out += '{alias} 还原失败: ' + $_.Exception.Message }}")
        lines.append("$out -join \"`n\"")
        snap_time = data.get("time", "?")
        self.toast("正在还原跃点（弹管理员确认）…")

        def work():
            res = ps_admin("\n".join(lines))
            self.post(self._net_print, f"已还原到 {snap_time} 拍快照时的状态：\n{res}")
            self.post(self.toast, "跃点已还原", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def restore_powersave(self):
        """把节能相关注册表还原到面板修改前的值。"""
        f = APP_DIR / "powersave_backup.json"
        if not f.exists():
            self._net_print("没有节能设置备份——说明面板还没改过节能，无需还原。")
            self.toast("无可还原的节能备份", "warn")
            return
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            self._net_print("节能备份文件损坏，无法还原。")
            return
        lines = ["$ErrorActionPreference='Continue'", "$out = @()"]
        for it in data.get("items", []):
            iface, kw, val = it["iface"], it["kw"], it["val"]
            lines.append(
                f"try {{ Set-NetAdapterAdvancedProperty -Name '{iface}' -RegistryKeyword '{kw}' "
                f"-RegistryValue {val} -ErrorAction Stop; $out += '{iface}.{kw} 已还原为 {val}' }} "
                f"catch {{ $out += '{iface}.{kw} 还原失败: ' + $_.Exception.Message }}")
        lines.append("$out -join \"`n\"")
        snap_time = data.get("time", "?")
        self.toast("正在还原节能设置（弹管理员确认）…")

        def work():
            res = ps_admin("\n".join(lines))
            self.post(self._net_print, f"已还原到 {snap_time} 拍快照时的状态：\n{res}")
            self.post(self.toast, "节能设置已还原", "ok")
        threading.Thread(target=work, daemon=True).start()

    def restore_auto_metric(self):
        """恢复 Windows 自动跃点 = 智能模式。
        自动跃点下系统自己权衡：插网线走有线（以太网自动跃点比 WiFi 低），
        拔网线自动走 WiFi/热点，双向都不用手动干预，也不会出现
        「切到一条没认证的线导致整机断网」的人为事故。"""
        self.toast("正在恢复自动跃点（弹管理员确认）…")

        def work():
            snapshot_metrics()      # 智能模式也先留快照，想回到手动设置随时可还原
            res = ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
foreach ($n in '以太网','WLAN') {
  try { Set-NetIPInterface -InterfaceAlias $n -AddressFamily IPv4 -AutomaticMetric Enabled -ErrorAction Stop; $out += "$n 已恢复自动跃点" }
  catch { $out += "$n 恢复失败: " + $_.Exception.Message }
}
$out -join "`n"
""")
            self.post(self._net_print, "智能模式已开启\n" + res +
                      "\n\n之后：插网线自动走有线，拔网线自动走 WiFi/热点。")
            self.post(self.toast, "智能模式已开启", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def set_priority(self, mode):
        self._net_print("先验证有线链路…")
        ip = self._eth_ip()
        ok = False
        if ip:
            out = run([PING, "223.5.5.5", "-n", "4", "-w", "2000", "-S", ip], timeout=25)
            ok = out.count("TTL=") >= 2
        if mode == "eth" and not ok:
            self._net_print("有线链路验证失败，没有切换。\n\n"
                            "原因：网线没插好 / 网口没起来 / 有线还没通过校园网认证。\n"
                            "先让守护任务在有线上登录成功，再回来点「有线优先」。")
            self.toast("有线验证未通过，未切换（避免断网）", "warn")
            return
        if mode == "wifi":
            script = ("Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 40\n"
                      "Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 120\n"
                      "Write-Output '已设为无线优先'")
        else:
            script = ("Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 5\n"
                      "Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 60\n"
                      "Write-Output '已设为有线优先'")
        snapshot_metrics()          # 改前拍快照，保证可一键还原
        self.toast("正在切换（会弹一次管理员确认）…")
        threading.Thread(target=lambda: self._do_priority(mode, script), daemon=True).start()

    def _do_priority(self, mode, script):
        res = ps_admin(script)
        self.post(self._net_print, f"{'有线验证通过，' if mode == 'eth' else ''}{res}")
        self.post(self.toast, "切换完成", "ok")
        self.post(self._heavy_tick_force)

    def scan_wifi(self):
        def work():
            out = decode_console(run_cmd_bytes([NETSH, "wlan", "show", "networks"]))
            ssids = re.findall(r"SSID \d+ : (.+)", out)
            ssids = [s.strip() for s in ssids if s.strip()]
            # Panel.post 只接受位置参数：用 lambda 包一层，否则 kwargs 会
            # 在线程里抛 TypeError、扫描结果永远回不到界面（实测踩过）
            self.post(lambda: self.cb_ssid.configure(values=ssids))
            if ssids:
                self.post(self.cb_ssid.set, ssids[0])
        threading.Thread(target=work, daemon=True).start()

    def connect_wifi(self):
        ssid = self.cb_ssid.get().strip()
        if not ssid:
            self.toast("先扫描并选择一个 WiFi", "warn")
            return
        self.toast(f"正在连接 {ssid} …")

        def work():
            run_cmd_bytes([NETSH, "wlan", "connect", f"name={ssid}", f"ssid={ssid}"])
            ok = ""
            for _ in range(15):
                time.sleep(1)
                d = wlan_detail()
                if d.get("connected") and d.get("ssid") == ssid:
                    ok = f"已连接 {ssid}"
                    break
            if not ok:
                ok = f"15 秒内没连上 {ssid}（密码不对或信号弱？在 Windows 网络设置里输一次密码后重试）"
            self.post(self._net_print, ok)
            self.post(self.toast, ok, "ok" if "已连接" in ok else "warn")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def disconnect_wifi(self):
        def work():
            run_cmd_bytes([NETSH, "wlan", "disconnect"])
            self.post(self._net_print, "已断开 WiFi")
            self.post(self.toast, "WiFi 已断开", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def diagnose(self):
        self._net_print("正在体检…")

        def work():
            lines = []
            out = ps(r"""
$e = Get-NetAdapter -Name '以太网' -ErrorAction SilentlyContinue
$w = Get-NetAdapter -Name 'WLAN' -ErrorAction SilentlyContinue
"有线: {0}  {1}" -f $e.Status, $e.LinkSpeed
"无线: {0}  {1}" -f $w.Status, $w.LinkSpeed
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } | ForEach-Object { "IP: {0} = {1}" -f $_.InterfaceAlias,$_.IPAddress }
Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } | ForEach-Object { "DNS: {0} = {1}" -f $_.InterfaceAlias, ($_.ServerAddresses -join ',') }
""", timeout=25)
            lines.append(out)
            ms = tcp_ping_ms()
            lines.append(f"外网连通: {'%.0f ms' % ms if ms else '不通'}")
            try:
                import psutil
                spd = int(psutil.net_if_stats().get("以太网").speed or 0)
            except Exception:
                spd = 0
            if spd:
                tip = ("（百兆跑满也就 11 MB/s；多半是网线只有 4 芯或学校端口限速，"
                       "不是网卡问题）" if spd <= 100 else "")
                lines.append(f"有线协商速率: {spd} Mbps{tip}")
            eth_ip = self._eth_ip()
            if eth_ip:
                out = run([PING, "223.5.5.5", "-n", "4", "-w", "2000", "-S", eth_ip], timeout=25)
                ok = out.count("TTL=") >= 2
                lines.append("有线直连外网: " + ("可以" if ok else "不行（多半没认证或链路问题）"))
            else:
                lines.append("有线直连外网: 网线没插好或网口没起来")
            ev = ps(r"""
$c = (Get-WinEvent -LogName System -MaxEvents 300 -ErrorAction SilentlyContinue |
  Where-Object { $_.TimeCreated -gt (Get-Date).AddHours(-2) -and $_.LevelDisplayName -eq '错误' } | Measure-Object).Count
"近2小时系统错误事件: $c 条"
""", timeout=25)
            lines.append(ev)
            self.post(self._net_print, "\n".join(lines))
        threading.Thread(target=work, daemon=True).start()

    def ping_test(self):
        """稳定性压测：认证网关和外网各 30 包并行打，分清「你这边」还是「学校那边」丢。
        单打外网只能知道"卡"，两跳一比才知道卡在哪一段。"""
        host = get_cfg("portal", "host", "")
        p = re.match(r"https?://([^/:]+)", host)
        gw = p.group(1) if p else "192.168.8.1"
        self._net_print(f"正在压测（{gw} 和 223.5.5.5 各 30 包，并行，约 30 秒）…")

        def work():
            res = {}

            def shot(target):
                res[target] = run([PING, target, "-n", "30", "-l", "32", "-w", "2000"],
                                  timeout=90)

            ts = [threading.Thread(target=shot, args=(t,), daemon=True)
                  for t in (gw, "223.5.5.5")]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            qgw = link_quality(ping_rtts(res.get(gw, "")), 30)
            qnet = link_quality(ping_rtts(res.get("223.5.5.5", "")), 30)

            def fmt(name, q):
                if not q["got"]:
                    return f"{name}：30 包全丢"
                return (f"{name}：丢 {q['loss']}/30 · 平均 {q['avg']:.0f} ms · "
                        f"抖动 ±{q['jitter']:.0f} ms · 最慢 {q['max']} ms")

            lines = [fmt("认证网关", qgw), fmt("外网 223.5.5.5", qnet)]
            if not qgw["got"] and not qnet["got"]:
                verdict = "两跳全丢：网线/网口/认证都没起来，先看总览的「有线网卡」"
            elif not qgw["got"]:
                verdict = "到认证网关就丢：本机网线、交换机口或学校入口这一段，换根线/换个口试"
            elif qgw["loss"] >= 3:
                verdict = "到认证网关就丢包：优先怀疑网线、水晶头、交换机口"
            elif qnet["loss"] >= 3:
                verdict = "网关很干净、外网在丢：这是学校出口那一段的问题，本机改不了，只能等"
            elif (qnet["jitter"] or 0) >= 40 or (qnet["max"] or 0) >= 300:
                verdict = "不丢包但抖动大：忽快忽慢多为链路拥塞，下载/在线会议会明显卡"
            else:
                verdict = "两跳都干净：丢包抖动都在正常范围，卡的话先怀疑对端服务或本地占用"
            lines.append("结论：" + verdict)
            self.post(self._net_print, "\n".join(lines))
        threading.Thread(target=work, daemon=True).start()

    def flush_dns(self):
        self.toast("正在清 DNS 缓存…")

        def work():
            res = ps_admin("ipconfig /flushdns | Out-Null; Write-Output 'DNS 缓存已清空'")
            self.post(self._net_print, res)
            self.post(self.toast, "DNS 已清", "ok")
        threading.Thread(target=work, daemon=True).start()

    def restart_adapter(self, name):
        self.toast(f"正在重启 {name}（弹管理员确认）…")

        def work():
            res = ps_admin(f"Restart-NetAdapter -Name '{name}' -Confirm:$false; "
                           f"Start-Sleep 3; (Get-NetAdapter -Name '{name}').Status")
            self.post(self._net_print, res)
            self.post(self.toast, f"{name} 已重启", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def set_task_enabled(self, enable):
        word = "Enable-ScheduledTask" if enable else "Disable-ScheduledTask"
        self.toast("正在修改开机自启（弹管理员确认）…")

        def work():
            res = ps_admin(f"{word} -TaskName '{TASK_NAME}' | Out-Null; "
                           f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}'; "
                           f"Write-Output ('开机自启: ' + $t.State)")
            self.post(self._net_print, res)
            self.post(self.toast, "开机自启已" + ("开启" if enable else "关闭"), "ok")
        threading.Thread(target=work, daemon=True).start()

    def disable_powersave(self):
        self.toast("正在关节能（弹管理员确认）…")

        def work():
            snapshot_powersave()    # 改注册表前存原值，可还原
            res = ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
try { Set-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword 'MIMOPowerSaveMode' -RegistryValue 0 -ErrorAction Stop; $out += '无线 MIMO 省电已关闭' } catch { $out += '无线省电设置失败: ' + $_.Exception.Message }
try { Set-NetAdapterAdvancedProperty -Name '以太网' -RegistryKeyword 'EnableGreenEthernet' -RegistryValue 0 -ErrorAction Stop; $out += '有线环保节能已关闭' } catch { $out += '有线节能设置失败: ' + $_.Exception.Message }
try { Set-NetAdapterAdvancedProperty -Name '以太网' -RegistryKeyword 'PowerSavingMode' -RegistryValue 0 -ErrorAction Stop; $out += '有线省电模式已关闭' } catch {}
$out -join "`n"
""")
            self.post(self._net_print, res)
            self.post(self.toast, "节能设置完成", "ok")
        threading.Thread(target=work, daemon=True).start()

    def show_metrics(self):
        def work():
            out = ps(r"""
Get-NetIPInterface -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } |
 ForEach-Object { "{0}: 跃点={1} 状态={2}" -f $_.InterfaceAlias,$_.InterfaceMetric,$_.ConnectionState }
Get-NetRoute -DestinationPrefix '0.0.0.0/0' | ForEach-Object { "默认路由: {0} -> {1} (跃点 {2})" -f $_.InterfaceAlias,$_.NextHop,$_.InterfaceMetric }
""")
            self.post(self._net_print, "当前接口跃点\n" + out)
        threading.Thread(target=work, daemon=True).start()

    # ================= 设置 =================
    def _build_settings(self, page):
        self._page_head(page, "设置", "改完保存 → 点「重启守护」生效")

        inner = self._scroll_body(page)

        def field(parent, row, label, note=""):
            tk.Label(parent, text=label, bg=C_CARD, fg=C_TXT,
                     font=(_UI_FAM, 9)).grid(row=row, column=0, sticky="w", pady=4)
            if note:
                tk.Label(parent, text=note, bg=C_CARD, fg=C_SUB,
                         font=(_UI_FAM, 8)).grid(row=row, column=2, sticky="w", padx=10)

        # 账号：改成左右两栏。旧版把「保存时自动加密」这类提示甩到卡片最右边，
        # 1855 宽窗下中间空掉一大片，看着像没做完；现在左边只放要改的三项，
        # 右边用一块说明把宽度吃掉，信息量也对得上。
        c1 = self._card(inner, "账号与认证")
        b = tk.Frame(c1, bg=C_CARD)
        b.pack(fill="x", padx=16, pady=(2, 14))
        b.columnconfigure(2, weight=1)

        lf = tk.Frame(b, bg=C_CARD)
        lf.grid(row=0, column=0, sticky="nw")

        div = tk.Frame(b, bg=C_LINE, width=1)
        div.grid(row=0, column=1, sticky="ns", padx=(30, 30))

        def flabel(parent, text, note=""):
            tk.Label(parent, text=text, bg=C_CARD, fg=C_TXT,
                     font=(_UI_FAM, 9, "bold"), anchor="w").pack(anchor="w", pady=(8, 3))
            if note:
                tk.Label(parent, text=note, bg=C_CARD, fg=C_SUB,
                         font=(_UI_FAM, 8), anchor="w").pack(anchor="w", pady=(2, 0))

        flabel(lf, "学号")
        self.e_uid = ttk.Entry(lf, width=30)
        self.e_uid.pack(anchor="w")

        flabel(lf, "密码")
        self.e_pwd = ttk.Entry(lf, width=30, show="•")
        self.e_pwd.pack(anchor="w")
        self.pwd_state = tk.Label(lf, text="", bg=C_CARD, fg=C_SUB,
                                  font=(_UI_FAM, 8), anchor="w")
        self.pwd_state.pack(anchor="w", pady=(3, 0))

        flabel(lf, "认证服务商")
        self.v_service = tk.StringVar()
        self.cb_service = ttk.Combobox(lf, textvariable=self.v_service, state="readonly",
                                       values=[s[0] for s in SERVICES], width=24)
        self.cb_service.pack(anchor="w")
        tk.Label(lf, text="登不上或提示服务不匹配时换一个", bg=C_CARD, fg=C_SUB,
                 font=(_UI_FAM, 8), anchor="w").pack(anchor="w", pady=(3, 0))

        ri = tk.Frame(b, bg=C_CARD)
        ri.grid(row=0, column=2, sticky="nsew")
        tk.Label(ri, text="改完怎么生效", bg=C_CARD, fg=C_TXT,
                 font=(_UI_FAM, 9, "bold"), anchor="w").pack(anchor="w")
        for line in ("① 保存只写 config.ini，守护下一轮轮询读到才生效（最长 60 秒）",
                     "② 想马上生效：点下面的「重启守护」，秒级完成",
                     "③ 密码用 Windows 凭据加密（DPAPI）存在本机，换台电脑要重输一次",
                     "④ 学号填错不会报错，只会一直认证失败——看不懂就点总览「复制诊断」"):
            _lbl = tk.Label(ri, text=line, bg=C_CARD, fg=C_SUB, font=(_UI_FAM, 8),
                            justify="left", anchor="w")
            _lbl.pack(anchor="w", fill="x", pady=(6, 0))
            _lbl.configure(wraplength=int(420 * self._scale))
            _lbl.bind("<Configure>",
                      lambda e: e.widget.configure(
                          wraplength=min(int(420 * self._scale), max(160, e.width - 4))))

        # 窄窗（半屏 980 那种）两栏会被压成一条缝：右边说明整块掉到下面去，
        # 跟左边表单同一列，读起来才不挤。
        _reflow = {"narrow": None}

        def _account_reflow(_e=None):
            try:
                w = b.winfo_width()
            except Exception:
                return
            narrow = w < int(760 * self._scale)
            if narrow == _reflow["narrow"]:
                return
            _reflow["narrow"] = narrow
            try:
                if narrow:
                    div.grid_remove()
                    ri.grid_configure(row=1, column=0, columnspan=3, sticky="ew",
                                      pady=(12, 0))
                else:
                    div.grid()
                    ri.grid_configure(row=0, column=2, columnspan=1, sticky="nsew",
                                      pady=(0, 0))
            except Exception:
                pass
        b.bind("<Configure>", lambda e: _account_reflow())
        self.after(30, _account_reflow)

        # 高级选项（默认折叠）：连接策略 / 运行参数 / 认证网关 / 配置备份
        # 常用的只有账号密码；极客参数不挤在眼前（FlClash 的分组思路）
        self.v_adv_open = False
        adv_head = tk.Frame(inner, bg=C_BG)
        adv_head.pack(fill="x", padx=26, pady=(10, 0))
        self.adv_toggle = FlatBtn(adv_head,
                                  "高级选项 ▸  连接策略 / 运行参数 / 认证网关 / 配置备份",
                                  self.toggle_advanced)
        self.adv_toggle.pack(side="left")
        self.adv_wrap = tk.Frame(inner, bg=C_BG)

        # 连接策略（高级）
        c2 = self._card(self.adv_wrap, "连接策略")
        b2 = tk.Frame(c2, bg=C_CARD)
        b2.pack(fill="x", padx=16, pady=(0, 12))
        b2.columnconfigure(1, weight=1)
        self.e_ssid = ttk.Entry(b2, width=30)
        field(b2, 0, "校园 WiFi 名称", "多个用英文逗号分隔")
        self.e_ssid.grid(row=0, column=1, sticky="w", pady=4)
        self.v_wifi_auto = tk.BooleanVar()
        self.v_respect = tk.BooleanVar()
        for i, (var, text, note) in enumerate([
            (self.v_wifi_auto, "有线断了自动连校园 WiFi", "关掉后只走有线"),
            (self.v_respect, "尊重我手动连的 WiFi/热点", "开着就不会抢你正在用的网络"),
        ], start=1):
            row = tk.Frame(b2, bg=C_CARD)
            row.grid(row=i, column=0, sticky="w", pady=4)
            ToggleSwitch(row, var).pack(side="left")
            tk.Label(row, text=text, bg=C_CARD, fg=C_TXT,
                     font=(_UI_FAM, 10)).pack(side="left", padx=(9, 0))
            tk.Label(b2, text=note, bg=C_CARD, fg=C_SUB,
                     font=(_UI_FAM, 9)).grid(row=i, column=2, sticky="w", padx=10)

        # 运行参数（高级）
        c3 = self._card(self.adv_wrap, "运行参数")
        b3 = tk.Frame(c3, bg=C_CARD)
        b3.pack(fill="x", padx=16, pady=(0, 12))
        self.v_interval, self.v_retry = tk.IntVar(), tk.IntVar()
        self.v_sticky, self.v_keep = tk.IntVar(), tk.IntVar()
        for i, (label, var, lo, hi, note) in enumerate([
            ("检查间隔（秒）", self.v_interval, 10, 600, "守护多久查一次，越低越灵敏但更费请求"),
            ("失败重试次数", self.v_retry, 1, 10, "单次登录最多试几次"),
            ("有线等待（秒）", self.v_sticky, 0, 600, "网线在但网关抖动时，等这么久才切 WiFi"),
            ("日志保留（天）", self.v_keep, 1, 90, "超过自动清理"),
        ]):
            tk.Label(b3, text=label, bg=C_CARD, fg=C_TXT,
                     font=(_UI_FAM, 9)).grid(row=i, column=0, sticky="w", pady=4)
            Stepper(b3, var, lo, hi).grid(row=i, column=1, sticky="w", pady=4)
            tk.Label(b3, text=note, bg=C_CARD, fg=C_SUB,
                     font=(_UI_FAM, 9)).grid(row=i, column=2, sticky="w", padx=10)

        # 认证网关等兜底参数（高级，紧跟运行参数之后）
        adv_c = RoundedCard(self.adv_wrap)
        adv_c.pack(fill="x", padx=26, pady=6)
        adv_c.layout()
        ab = tk.Frame(adv_c.inner, bg=C_CARD)
        ab.pack(fill="x", padx=16, pady=(12, 12))
        ab.columnconfigure(1, weight=1)
        self.e_host = ttk.Entry(ab, width=30)
        field(ab, 0, "认证网关", "学校换网关才改")
        self.e_host.grid(row=0, column=1, sticky="w", pady=4)
        self.e_bind = ttk.Entry(ab, width=30)
        field(ab, 1, "绑定网卡 IP", "留空自动选")
        self.e_bind.grid(row=1, column=1, sticky="w", pady=4)
        tk.Label(ab, text="认证页参数（程序自动抓，这里只兜底）", bg=C_CARD, fg=C_SUB,
                 font=(_UI_FAM, 8), anchor="w").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.t_query = tk.Text(ab, height=4, relief="flat", bg=C_CARD2, fg=C_TXT,
                               font=(_MONO_FAM, 8), wrap="word")
        self.t_query.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(2, 4))

        # 保存行
        save = tk.Frame(inner, bg=C_BG)
        self._save_frame = save
        save.pack(fill="x", padx=26, pady=8)
        FlatBtn(save, "保存设置", self.save_settings, accent=True).pack(side="left")
        FlatBtn(save, "还原改动", self.load_settings).pack(side="left", padx=8)
        FlatBtn(save, "重启守护", self.restart_daemon).pack(side="left", padx=8)

        # 开机自启
        c5 = self._card(inner, "守护任务开机自启")
        b5 = tk.Frame(c5, bg=C_CARD)
        b5.pack(fill="x", padx=16, pady=(0, 4))
        FlatBtn(b5, "开启开机自启", lambda: self.set_task_enabled(True)).pack(side="left", padx=(0, 8))
        FlatBtn(b5, "关闭开机自启", lambda: self.set_task_enabled(False), danger=True).pack(side="left", padx=(0, 8))
        self.task_auto_lbl = tk.Label(b5, text="", bg=C_CARD, fg=C_SUB,
                                      font=(_UI_FAM, 8))
        self.task_auto_lbl.pack(side="left", padx=6)
        tk.Label(c5, text="关掉后开机不自动守护，要手动点「启动守护」",
                 bg=C_CARD, fg=C_SUB, font=(_UI_FAM, 8)).pack(anchor="w", padx=16, pady=(0, 10))

        # 面板托盘常驻自启
        c7 = self._card(inner, "面板开机托盘常驻（推荐开启）")
        b7 = tk.Frame(c7, bg=C_CARD)
        b7.pack(fill="x", padx=16, pady=(0, 4))
        FlatBtn(b7, "开启（开机静默驻留托盘）", lambda: self.set_tray_autostart(True),
                accent=True).pack(side="left", padx=(0, 8))
        FlatBtn(b7, "关闭", lambda: self.set_tray_autostart(False)).pack(side="left", padx=(0, 8))
        self.tray_auto_lbl = tk.Label(b7, text="", bg=C_CARD, fg=C_SUB,
                                      font=(_UI_FAM, 8))
        self.tray_auto_lbl.pack(side="left", padx=6)
        tk.Label(c7, text="开启后开机面板就挂在托盘里（不弹窗、不弹窗干扰你），点图标秒开，彻底告别启动等待",
                 bg=C_CARD, fg=C_SUB, font=(_UI_FAM, 8)).pack(anchor="w", padx=16, pady=(0, 10))

        # 配置备份还原（高级）
        c6 = self._card(self.adv_wrap, "配置备份（每次保存前自动留一份，可还原）")
        b6 = tk.Frame(c6, bg=C_CARD)
        b6.pack(fill="x", padx=16, pady=(0, 12))
        self.cb_backup = ttk.Combobox(b6, width=28, state="readonly")
        self.cb_backup.pack(side="left", padx=(0, 8), pady=4)
        FlatBtn(b6, "还原选中备份", self.restore_config_backup).pack(side="left", padx=(0, 8), pady=4)
        FlatBtn(b6, "刷新列表", self.refresh_backups).pack(side="left", padx=(0, 8), pady=4)
        FlatBtn(b6, "打开备份目录", lambda: os.startfile(str(BACKUP_DIR)) if BACKUP_DIR.exists()
                else self.toast("还没有任何备份", "warn")).pack(side="left", pady=4)
        self.load_settings()

    def toggle_advanced(self):
        """高级选项折叠/展开（FlClash 式分组：常用的留明面，其余收起）。"""
        self.v_adv_open = not self.v_adv_open
        if self.v_adv_open:
            self.adv_wrap.pack(fill="x", padx=0, pady=0,
                               before=self._save_frame)
            self.adv_toggle.set_text("收起高级选项 ▴")
        else:
            self.adv_wrap.pack_forget()
            self.adv_toggle.set_text("高级选项 ▸  连接策略 / 运行参数 / 认证网关 / 配置备份")
        try:
            inner_wrap = self.adv_wrap.master
            inner_wrap.update_idletasks()
        except Exception:
            pass

    def refresh_task_autostart(self):
        def work():
            out = ps(f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}'; "
                     f"Write-Output $t.State", timeout=20)
            state = (out or "").strip()
            on = state and state != "Disabled"
            def apply():
                self.task_auto_lbl.configure(
                    text=f"当前：{'已开启' if on else '已关闭'}",
                    fg=C_OK if on else C_BAD)
            self.post(apply)
        threading.Thread(target=work, daemon=True).start()

    def set_tray_autostart(self, enable):
        def work():
            ok = tray_autostart(enable)
            if ok:
                self.post(self.toast, "面板托盘常驻已" + ("开启，下次开机自动驻留" if enable else "关闭"), "ok")
            else:
                self.post(self.toast, "设置失败，可稍后重试", "bad")
            self.post(self.refresh_tray_autostart)
        threading.Thread(target=work, daemon=True).start()

    def refresh_tray_autostart(self):
        def work():
            on = tray_autostart_enabled()
            def apply():
                self.tray_auto_lbl.configure(
                    text="当前：已开启" if on else "当前：未开启",
                    fg=C_OK if on else C_SUB)
            self.post(apply)
        threading.Thread(target=work, daemon=True).start()

    def refresh_backups(self):
        files = sorted(BACKUP_DIR.glob("config_*.ini"), reverse=True) if BACKUP_DIR.exists() else []
        names = [p.stem.replace("config_", "") for p in files]
        self.cb_backup.configure(values=names)
        if names:
            self.cb_backup.set(names[0])
        else:
            self.cb_backup.set("")

    def restore_config_backup(self):
        name = self.cb_backup.get().strip()
        if not name:
            self.toast("还没有可选的备份", "warn")
            return
        src = BACKUP_DIR / f"config_{name}.ini"
        if not src.exists():
            self.toast("备份文件不存在", "bad")
            return
        # 还原前先把当前配置也留一份，万一还原错了还能再翻回来
        try:
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            if CONFIG.exists():
                (BACKUP_DIR / f"config_{stamp}_还原前自动留档.ini").write_text(
                    CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
            CONFIG.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception as e:
            self.toast(f"还原失败: {e}", "bad")
            return
        self.load_settings()
        self.toast(f"已还原 {name} 的配置，点「重启守护」生效", "ok")

    def load_settings(self):
        self.e_uid.delete(0, "end"); self.e_uid.insert(0, get_cfg("auth", "user_id"))
        pwd = get_cfg("auth", "password")
        self._orig_pwd = pwd
        self.e_pwd.delete(0, "end")
        self.e_pwd.insert(0, "" if pwd.startswith("enc:") else pwd)
        self.pwd_state.configure(text="已加密存储，重输可改" if pwd.startswith("enc:") else "明文，保存时加密")
        svc = get_cfg("auth", "service", "ctc")
        self.v_service.set(next((s[0] for s in SERVICES if s[1] == svc), SERVICES[0][0]))
        self.e_host.delete(0, "end"); self.e_host.insert(0, get_cfg("portal", "host"))
        self.e_ssid.delete(0, "end"); self.e_ssid.insert(0, get_cfg("portal", "wifi_ssid", ""))
        self.e_bind.delete(0, "end"); self.e_bind.insert(0, get_cfg("portal", "bind_ip"))
        self.v_wifi_auto.set(get_cfg("portal", "wifi_auto", "0") == "1")
        self.v_respect.set(get_cfg("portal", "wifi_respect_manual", "1") == "1")
        for var, key, sec, dflt in [
            (self.v_interval, "check_interval", "behavior", "60"),
            (self.v_retry, "max_retry", "behavior", "3"),
            (self.v_sticky, "wired_sticky_seconds", "behavior", "120"),
            (self.v_keep, "keep_days", "logging", "14"),
        ]:
            try:
                var.set(int(get_cfg(sec, key, dflt) or dflt))
            except Exception:
                var.set(int(dflt))
        self.t_query.delete("1.0", "end")
        self.t_query.insert("1.0", get_cfg("portal", "query"))

    def save_settings(self):
        pwd = self.e_pwd.get().strip()
        if pwd:
            try:
                import win32crypt
                blob = win32crypt.CryptProtectData(pwd.encode("utf-8"), "eportal", None, None, None, 0)
                pwd_stored = "enc:" + base64.b64encode(blob).decode()
                self._orig_pwd = pwd_stored
                self.pwd_state.configure(text="已加密存储")
            except Exception as e:
                self.toast(f"加密失败，按明文保存: {e}", "warn")
                pwd_stored = pwd
        else:
            pwd_stored = self._orig_pwd      # 没重输就沿用原值（包括 enc: 串）
        svc = dict((s[0], s[1]) for s in SERVICES).get(self.v_service.get(), "default")
        updates = [
            ("auth", "user_id", self.e_uid.get().strip()),
            ("auth", "password", pwd_stored),
            ("auth", "service", svc),
            ("portal", "host", self.e_host.get().strip()),
            ("portal", "wifi_ssid", self.e_ssid.get().strip()),
            ("portal", "bind_ip", self.e_bind.get().strip()),
            ("portal", "wifi_auto", "1" if self.v_wifi_auto.get() else "0"),
            ("portal", "wifi_respect_manual", "1" if self.v_respect.get() else "0"),
            ("behavior", "check_interval", str(max(10, int(self.v_interval.get() or 60)))),
            ("behavior", "max_retry", str(int(self.v_retry.get() or 3))),
            ("behavior", "wired_sticky_seconds", str(int(self.v_sticky.get() or 120))),
            ("logging", "keep_days", str(int(self.v_keep.get() or 14))),
            ("portal", "query", self.t_query.get("1.0", "end").strip()),
        ]
        try:
            # 保存前先快照当前配置：改坏了随时可以还原（保留最近 10 份）
            try:
                BACKUP_DIR.mkdir(exist_ok=True)
                if CONFIG.exists():
                    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    (BACKUP_DIR / f"config_{stamp}.ini").write_text(
                        CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
                    olds = sorted(BACKUP_DIR.glob("config_*.ini"))
                    for p in olds[:-10]:
                        p.unlink(missing_ok=True)
            except Exception:
                pass
            ini_write(updates)
            self.toast("已保存到 config.ini", "ok")
            # 保存后熔断指纹会变，自动清掉旧熔断状态
            cb = APP_DIR / "circuit_breaker.json"
            if cb.exists():
                try:
                    cb.unlink()
                except OSError:
                    pass
        except Exception as e:
            self.toast(f"保存失败: {e}", "bad")

    # ================= 日志 =================
    def _build_logs(self, page):
        self._page_head(page, "日志", "守护每一步都写在这里")
        card = RoundedCard(page, min_h=360, fill=True)
        card.pack(fill="both", expand=True, padx=24, pady=(0, 16))
        card.layout()
        inner = card.inner
        top = tk.Frame(inner, bg=C_CARD)
        top.pack(fill="x", padx=16, pady=(12, 8))
        files = sorted(LOG_DIR.glob("auto_login_*.log")) if LOG_DIR.exists() else []
        dates = [re.findall(r"(\d{8})", p.name)[0] for p in files] or \
                [datetime.date.today().strftime("%Y%m%d")]
        self.v_logdate = tk.StringVar(value=dates[-1])
        self.cb_logdate = ttk.Combobox(top, textvariable=self.v_logdate, values=dates,
                                       width=12, state="readonly")
        self.cb_logdate.pack(side="left")
        self.cb_logdate.bind("<<ComboboxSelected>>", lambda e: self.load_log())
        FlatBtn(top, "刷新", self.load_log).pack(side="left", padx=8)
        FlatBtn(top, "打开文件夹", lambda: os.startfile(str(LOG_DIR))).pack(side="left")
        self.v_follow = tk.BooleanVar(value=True)
        self.follow_btn = FlatBtn(top, "实时跟随 · 开", self.toggle_follow, accent=True)
        self.follow_btn.pack(side="right", padx=6)

        self.log_text = tk.Text(inner, relief="flat", bd=0, bg=C_CARD, fg=C_TXT,
                                font=(_MONO_FAM, 10), wrap="char",
                                width=1, height=1, spacing1=2, spacing3=3,
                                insertbackground=C_TXT, selectbackground=C_SEL)
        self.log_text.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        self.load_log()

    def toggle_follow(self):
        """日志跟随开关：用按钮代替 ttk 复选框（深色下复选框的勾看着像乱码）。"""
        on = not self.v_follow.get()
        self.v_follow.set(on)
        try:
            self.follow_btn.set_variant("accent" if on else "tonal")
            self.follow_btn.set_text("实时跟随 · 开" if on else "实时跟随 · 关")
        except Exception:
            pass
        self.load_log()

    def load_log(self):
        d = self.v_logdate.get().strip()
        f = LOG_DIR / f"auto_login_{d}.log"
        self.log_text.delete("1.0", "end")
        if f.exists():
            try:
                self.log_text.insert("end", f.read_text(encoding="utf-8", errors="replace"))
                if self.v_follow.get():
                    self.log_text.see("end")
            except Exception as e:
                self.log_text.insert("end", f"读取失败: {e}")
        else:
            self.log_text.insert("end", "这一天没有日志")

    # ================= 说明 =================
    def _scroll_body(self, page, padx=26):
        """页面内滚动容器：内容再长也不会把窗口撑高、也不会裁右边。"""
        wrap = tk.Canvas(page, bg=C_BG, highlightthickness=0)
        vs = ttk.Scrollbar(page, orient="vertical", command=wrap.yview)
        wrap.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y", padx=(0, 4))
        wrap.pack(side="left", fill="both", expand=True, padx=(padx, 0))
        inner = tk.Frame(wrap, bg=C_BG)
        win = wrap.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda e: wrap.configure(scrollregion=wrap.bbox("all")))
        # 宽度跟随容器：原来设置页写死 820，窄窗下右边被裁。
        # 托盘模式有个坑：窗口 withdrawn 时画布一度只剩 1px，卡片把请求宽度记成
        # 每列 662，恢复显示后画布明明只有 1473，内层却停在 2064，把第三列顶出窗口
        # （实测：恢复显示后总览右半列被切）。所以除了 Configure，还要在窗口每次
        # 重新映射后按画布「当前」宽度再钉一遍内层宽度。
        def _fit(_e=None):
            try:
                w = wrap.winfo_width()
                if w > 60:
                    wrap.itemconfigure(win, width=max(200, w - 6))
            except Exception:
                pass
        wrap.bind("<Configure>", lambda e: _fit())
        self._scrolls.append((wrap, win, _fit))
        return inner

    def _build_about(self, page):
        """说明页：长文本按主题折叠，默认只展开第一组，不再糊一整面。"""
        self._page_head(page, "说明", "点标题展开 / 收起")
        inner = self._scroll_body(page)

        groups = [
            ("它是怎么跑的", f"""一共两样东西，各干各的。
1. auto_login.py（守护进程）：开机由 Windows 计划任务「{TASK_NAME}」自动拉起，常驻后台。它每 60 秒做一轮检查：网线能用就走网线 → 能上外网就什么都不做 → 外网不通就向学校认证网关（192.168.8.1）提交你的学号密码完成认证。网线断了自动切校园 WiFi；你手动连了手机热点它会让路不抢。
2. 控制面板（本程序）：不参与登录，只负责「看状态 + 改配置 + 发指令」。每次改动都是写同目录的 config.ini，守护下次轮询读到新值。
面板的状态不是问守护要的，而是直接看系统（网卡、路由、日志文件），所以是实时的（2.5 秒刷新一次）。唯一的延迟在「改设置」：保存后要等守护下一轮轮询（最长 60 秒）才生效，点「重启守护」立即生效。"""),
            ("三种网络模式怎么选", """网络操作页顶部一键切换。
· 智能模式（日常推荐）：系统自动跃点 + 守护全自动。插网线走有线，拔网线走 WiFi/热点，切换全部自动。
· 热点模式：守护绝不碰无线（配置 wifi_freeze=1，从机制上杜绝「守护掐热点」）。用手机热点想完全不被打扰时用这个。
· 网线模式：强制有线优先，切换前先实测有线能上外网，不通就不切，避免整机断网。"""),
            ("常见场景它会怎么处理", """场景 A：只插网线。守护检测到有线能到认证网关 → 绑定有线 IP 完成认证 → 每 60 秒守护。网关偶发抖动会先等 120 秒（可调）确认真断才切 WiFi，不误切。你插上网线就行。
场景 B：网线 + 手机热点同时在线。认证请求永远绑定有线网卡发出，不会被热点抢走；热点绝不会被断开——守护只断「它自己连的校园 WiFi」，手动连的一律不碰。刷网页走哪条由系统跃点决定，网络操作页「智能模式」恢复自动跃点后可自动走有线。
场景 C：只连热点或只连校园 WiFi。连热点：守护识别出不是校园网，完全放手不干预；热点断了自动去连校园 WiFi。连校园 WiFi：网线不行时用它完成认证，不会抢切。
场景 D：不在校园网（放假回家 / 校外）。守护识别后自动放手、暂停认证尝试（指数退避，不会疯狂发请求），回学校插网线或连校园 WiFi 自动恢复。
场景 E：睡眠唤醒 / 长时间待机。唤醒后 IP 可能变了、链路可能断了。守护每轮都用「当时实际拿到的 IP」做认证（不写死地址），最多等一个检查周期（60 秒）自动恢复，不用重启任何东西。"""),
            ("网线总断怎么办", """网卡状态显示 Disconnected = 链路根本没起来，通常是物理问题：换一根 Cat5e 以上的网线 → 换墙上另一个口 → 看水晶头有没有歪。
如果是「间歇性掉」，面板「关闭网卡节能」+ 更新 Realtek 驱动能压一部分。这部分软件管不了。"""),
            ("按错了能还原吗", """能。面板的设计原则是所有操作都可还原：
· 改跃点前自动拍快照 →「还原上次跃点修改」一键回原状
· 关网卡节能前存注册表原值 →「还原节能设置」一键回原状
· 每次保存设置前自动备份 config.ini（保留最近 10 份）→ 设置页「还原选中备份」
· 连 WiFi / 断 WiFi / 启停守护本身就是可逆操作
换句话说：面板里任何按钮按错了都能翻回来，放心点。"""),
            ("出问题先点「一键自救」", """它按顺序做四件事：检查守护进程（没跑就自动拉起）→ 校验登录状态（没认证就登录，已在线不会重复认证）→ 实测外网延迟 → 给出结论和建议。大部分「断网了怎么办」的情况，点它就行。
另有「复制诊断报告」按钮：一键生成完整状态文本到剪贴板，求助时直接粘贴。
面板可以缩到系统托盘：点右上角 × 只是收进托盘（图标颜色=在线状态，绿=在线红=断），双击图标恢复；要彻底退出在托盘图标上右键。
守护也有「即时响应」：插拔网线 5 秒内就会处理，不用等满 60 秒检查周期。"""),
            ("文件都在哪", f"""面板：{Path(__file__).resolve()}
守护：{AUTO_LOGIN}
配置：{CONFIG}
日志：{LOG_DIR}"""),
        ]
        self._about_toggles = []
        for title, body in groups:
            card = RoundedCard(inner, radius=14)
            card.pack(fill="x", pady=5)
            card.layout()
            head = tk.Frame(card.inner, bg=C_CARD, cursor="hand2")
            head.pack(fill="x", padx=16, pady=(11, 9))
            arrow = tk.Label(head, text="▸", bg=C_CARD, fg=C_ACC,
                             font=(_UI_FAM, 11, "bold"), cursor="hand2")
            arrow.pack(side="left")
            tl = tk.Label(head, text=title, bg=C_CARD, fg=C_TXT,
                          font=(_UI_FAM, 10, "bold"), anchor="w", cursor="hand2")
            tl.pack(side="left", padx=(8, 0))
            body_lbl = tk.Label(card.inner, text=body, bg=C_CARD, fg=C_SUB,
                                font=(_UI_FAM, 9), justify="left", anchor="w",
                                wraplength=int(360 * self._scale))
            state = {"open": False}

            def toggle(_e=None, s=state, b=body_lbl, a=arrow):
                s["open"] = not s["open"]
                if s["open"]:
                    b.pack(fill="x", padx=16, pady=(0, 12))
                    a.configure(text="▾")
                else:
                    b.pack_forget()
                    a.configure(text="▸")

            for w in (head, arrow, tl):
                w.bind("<Button-1>", toggle)
            body_lbl.bind("<Configure>",
                          lambda e: e.widget.configure(
                              wraplength=max(200, min(e.width - 4,
                                                       int(560 * self._scale)))))
            self._about_toggles.append(toggle)
        # 默认全部收起：窄窗下七张标题一屏能看全，点哪条展开哪条

    # ================= 动作 =================
    def copy_diag(self):
        """生成完整诊断报告并复制到剪贴板——贴给 AI 或同学帮忙看时一键搞定。"""
        def work():
            L = []
            L.append(f"=== 校园网诊断报告  {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===")
            r = self.light or {}
            L.append(f"有线: {'在线 ' + (r.get('wired_ip') or '') if r.get('wired_up') else '断开'}")
            L.append(f"无线: {'在线 ' + (r.get('wlan_ip') or '') if r.get('wlan_up') else '断开'}"
                     f"  SSID={ (self.wlan or {}).get('ssid') or '-' } 信号={(self.wlan or {}).get('signal') or '-'}")
            ms = r.get("inet_ms")
            L.append(f"外网延迟: {'%.0f ms' % ms if ms else '不通'}   "
                     f"认证网关: {'可达' if r.get('gateway_ok') else '不可达'}")
            L.append(f"当前模式: {self.mode_lbl['text'] if hasattr(self, 'mode_lbl') else '-'}")
            procs = self._procs_hint or []
            L.append(f"守护进程: {len(procs)} 个 " +
                     (" ".join(f"(PID {p}, {t}启动)" for p, t in procs) if procs else "(未运行)"))
            a = getattr(self, "auth_json", None)
            if isinstance(a, dict):
                L.append(f"认证: online={a.get('online')} user={a.get('userName')} "
                         f"service={a.get('service')} ip={a.get('userIp')}")
            L.append(f"今日认证服务器超时次数: {r.get('gw_timeouts') or 0}")
            L.append("--- 最近日志 ---")
            L.extend(r.get("log_tail") or [])
            text = "\n".join(L)

            def apply():
                self.clipboard_clear()
                self.clipboard_append(text)
                self.toast("诊断报告已复制到剪贴板，可直接粘贴", "ok")
            self.post(apply)
        threading.Thread(target=work, daemon=True).start()

    def self_heal(self):
        """一键自救：按顺序把能自动修的都修一遍，出报告。
        1) 守护没跑 → 启动  2) 没认证 → 登录  3) 汇报结果和建议。"""
        self.toast("一键自救中，请稍候…")

        def work():
            steps = []
            # 1. 守护
            procs = count_daemon_procs()
            if not procs:
                ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
                time.sleep(3)
                procs = count_daemon_procs()
                steps.append("守护进程没在跑 → 已自动启动" if procs else "守护进程启动失败，请手动点「启动守护」")
            else:
                steps.append(f"守护进程正常（{len(procs)} 个）")
            # 1.5 守护在跑但外网不通：多半正在退避（失败越多等越久，最长 15 分钟），
            # 重启一次直接回到 3 秒一轮的探测节奏，比干等快得多。
            if procs and tcp_ping_ms() is None:
                ps(f"Stop-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
                kill_daemons()
                time.sleep(1)
                ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
                time.sleep(3)
                procs = count_daemon_procs()
                steps.append("守护在退避等待 → 已重启，回到 3 秒一轮探测" if procs
                             else "守护重启失败，请手动点「启动守护」")
            # 2. 登录（--login 内部会先校验在线，已在线直接返回，不会重复认证）
            out = run([str(PYW), str(AUTO_LOGIN), "--login", "--quiet"], timeout=240)
            try:
                data = json.loads(out[out.find("{"):])
            except Exception:
                data = None
            if isinstance(data, dict):
                if data.get("online") is True:
                    ms = tcp_ping_ms()
                    steps.append(f"认证状态：已在线（{data.get('userName') or ''} / {data.get('service') or ''}）"
                                 + (f"，外网 {ms:.0f} ms 正常" if ms else "，外网暂时不通"))
                elif data.get("internet") is True:
                    steps.append("认证接口没查到在线记录，但外网是通的 → 网络可用，无需处理")
                else:
                    steps.append("认证与外网均未通过：看下面报告，按建议处理")
            else:
                steps.append("登录脚本无输出（可能超时），可稍后再试一次")
            # 3. 总结建议
            ms = tcp_ping_ms()
            if ms:
                steps.append("结论：网络正常 ✅")
            else:
                hint, _ = self._smart_hint(self.light, None)
                steps.append(f"结论：外网不通 → {hint}")
            report = "一键自救报告\n" + "-" * 40 + "\n" + "\n".join(steps)
            self.post(self._show_script_out, "一键自救", report)
        threading.Thread(target=work, daemon=True).start()

    def run_script(self, flag, hint):
        self.toast(hint)

        def work():
            out = run([str(PYW), str(AUTO_LOGIN), flag, "--quiet"], timeout=180)
            self.post(self._show_script_out, flag, out)
        threading.Thread(target=work, daemon=True).start()

    def _show_script_out(self, flag, out):
        self.switch(0)
        self.overview_log.configure(state="normal")
        self.overview_log.delete("1.0", "end")
        self.overview_log.insert("1.0", out or "没有输出")
        self.overview_log.configure(state="disabled")
        self.toast(f"{flag} 执行完成", "ok")

    # ---------------- 守护自愈（不需要管理员权限）
    def _try_start_task_async(self, ok_msg, fail_msg):
        def work():
            ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=25)
            time.sleep(2)
            procs = count_daemon_procs()
            if procs:
                self.post(self.toast, ok_msg, "ok")
            else:
                self.post(self.toast, fail_msg, "warn")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def _ensure_daemon_at_launch(self):
        """打开面板时如果守护没在跑，自动拉起来——这是最常见的「一打开就没跑」。
        但必须等首轮进程采集完成再判断：否则采集还没回来就当成没运行，
        会重复拉起一个守护（两个守护互踢会话，实测踩过）。"""
        tries = getattr(self, "_ensure_tries", 0)
        if not getattr(self, "_procs_ready", False) and tries < 8:
            self._ensure_tries = tries + 1
            self.after(2500, self._ensure_daemon_at_launch)
            return

        def work():
            procs = count_daemon_procs()
            if not procs:
                ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=25)
                time.sleep(2)
                procs = count_daemon_procs()
                self.post(self.toast,
                          "守护原来没在跑，已自动拉起" if procs else "守护没起来，点「启动守护」看下原因",
                          "ok" if procs else "warn")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def _maybe_heal_daemon(self, procs):
        """每 20 秒的重刷新里顺带看门：进程没了就再拉一次（90 秒内最多一次）。"""
        if procs or not getattr(self, "_daemon_wanted", True):
            return
        if not getattr(self, "_procs_ready", False):
            return        # 首轮采集没完成，先不下结论
        now = time.time()
        if now - self._last_auto_start < 90:
            return
        self._last_auto_start = now
        self._try_start_task_async("守护掉了，已自动拉回", "自动拉起失败，请手动点「启动守护」")

    def start_daemon(self):
        self._daemon_wanted = True
        self.toast("正在启动守护…")

        def work():
            n = len(count_daemon_procs())
            if n == 0:
                res = ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'; "
                         f"Start-Sleep 2; (Get-ScheduledTask -TaskName '{TASK_NAME}').State", timeout=30)
                self.post(self.toast, f"守护已启动（{res.strip() or '已触发'}）", "ok")
            else:
                self.post(self.toast, f"已有 {n} 个守护进程在跑，不用再启动", "warn")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def stop_daemon(self):
        self._daemon_wanted = False
        self.toast("正在停止守护…")

        def work():
            ps(f"Stop-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
            n = kill_daemons()
            self.post(self.toast, f"守护已停止（结束 {n} 个进程）", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def restart_daemon(self):
        self.toast("正在重启守护…")

        def work():
            ps(f"Stop-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
            kill_daemons()
            time.sleep(1)
            ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'; Start-Sleep 2", timeout=30)
            self.post(self.toast, "守护已重启，新配置已生效", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    def fix_dupes(self):
        self.toast("正在清理重复进程…")

        def work():
            procs = count_daemon_procs()
            if procs:
                keep = min(procs, key=lambda x: x[2])[0]     # 留启动最早的
                n = kill_daemons(exclude_pid=keep)
                time.sleep(1)
                if not count_daemon_procs():
                    ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=20)
                self.post(self.toast, f"清理完成（结束 {n} 个重复进程）", "ok")
            self.post(self._heavy_tick_force)
        threading.Thread(target=work, daemon=True).start()

    # ================= 刷新循环 =================
    def post(self, fn, *args):
        self.q.put((fn, args))

    def _drain(self):
        while True:
            try:
                fn, args = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:
                pass
        self.after(150, self._drain)

    def _light_tick(self):
        hidden = self.state() == "withdrawn"
        # 缩到托盘也照样采集：托盘图标得自己变绿/变红，不能等用户点开窗口才更新。
        # 2026-11-27 用户反馈「开机后托盘一直是红的，点进去才正常」就是这里
        # 旧逻辑（hidden 时整段跳过采集）导致的。纯 Python 采集几十毫秒，
        # 缩起来时把节奏放慢到 12 秒一次即可。
        def work():
            r = probe_net()
            self.post(self._apply_light, r)
        threading.Thread(target=work, daemon=True).start()
        delay = 2500
        if hidden:
            # 在线时 12 秒一轮省电；一旦是红/灰，6 秒一轮，网络恢复能很快变绿
            delay = 12000 if getattr(self, "_tray_state", None) == "ok" else 6000
        self.after(delay, self._light_tick)

    def _heavy_tick(self):
        # 2026-11-22 修复：面板缩到托盘时原来直接 return、不再排下一次，
        # 结果重数据链断掉，回到窗口后「守护进程」永远显示上一次的旧值（误报未运行）。
        if self.state() != "withdrawn":
            self._heavy_tick_force()
        else:
            self.after(20000, self._heavy_tick)

    def _heavy_tick_force(self):
        def work():
            h = heavy_status()
            w = wlan_detail()
            procs = count_daemon_procs()
            hs = h.get("hotspot") if isinstance(h, dict) else None
            if hs is None:              # 脚本里 WinRT 段挂了才单独补一次
                hs = hotspot_status()
            self.post(self._apply_heavy, h, w, procs, hs)
        threading.Thread(target=work, daemon=True).start()
        self.after(20000, self._heavy_tick)

    def _auth_check_tick(self):
        def work():
            out = run([str(PYW), str(AUTO_LOGIN), "--check", "--quiet"], timeout=120)
            self.post(self._apply_auth_check, out)
        threading.Thread(target=work, daemon=True).start()
        self.after(60000, self._auth_check_tick)

    def _apply_auth_check(self, out):
        try:
            data = json.loads(out[out.find("{"):])
        except Exception:
            return
        self.auth_json = data

    # ---------------- 渲染
    # ---------------- 稳定性统计（在线率 / 抖动 / 断流记账）
    def _load_stab_today(self):
        """今天的断流记录从 stability.json 读回来，面板重启不清零。"""
        try:
            d = json.loads(STAB_FILE.read_text(encoding="utf-8"))
            if d.get("date") == str(datetime.date.today()):
                return {"count": int(d.get("count") or 0),
                        "total": float(d.get("total") or 0),
                        "longest": float(d.get("longest") or 0)}
        except Exception:
            pass
        return {"count": 0, "total": 0.0, "longest": 0.0}

    def _save_stab_today(self):
        try:
            STAB_FILE.write_text(json.dumps({"date": str(datetime.date.today()),
                                             **self.stab_today}, ensure_ascii=False),
                                 encoding="utf-8")
        except Exception:
            pass

    def _wake_daemon(self):
        """给守护放个 wake.flag：它在 60 秒间隔或长退避里睡觉时会被立刻叫醒。
        读文件即删，不留垃圾；守护不在跑的话这个文件下次启动时顺手清掉。"""
        try:
            (APP_DIR / "wake.flag").write_text(str(time.time()), encoding="utf-8")
        except Exception:
            pass

    def _stab_update(self, r):
        """2.5 秒一拍的痕迹：近 10 分钟在线率 + 抖动，断流结束记一次账。
        纯内存计算 + 一天写一个小 json，几乎不占开销。"""
        now = time.time()
        ms = r.get("inet_ms")
        self.stab.append((now, ms))
        self.stab = [s for s in self.stab if now - s[0] <= 600]
        if ms is None:
            if self.down_since is None:
                self.down_since = now
            else:
                # 断流 10 秒就踢守护一脚：它平时 60 秒一轮、失败后最长退避到 15 分钟，
                # 干等不如让它立刻重查一遍（它自己有熔断，不会因为被踢就疯狂试密码）。
                if now - self.down_since >= 10 and r.get("wired_up"):
                    if now - self._wake_at >= 45:
                        self._wake_at = now
                        self._wake_daemon()
                if now - self.down_since >= 60 and now - self._down_toast_at >= 180:
                    self._down_toast_at = now
                    self.toast(f"外网已断 {int(now - self.down_since)} 秒，"
                               "已催守护重查；急用点「重启守护」", "warn")
        else:
            if self.down_since is not None:
                dur = now - self.down_since
                if dur >= 4:          # 不到两拍的闪断不记账，免得数字好看不了又没意义
                    self.stab_today["count"] += 1
                    self.stab_today["total"] += dur
                    self.stab_today["longest"] = max(self.stab_today["longest"], dur)
                    self._save_stab_today()
                    if dur >= 8:
                        self.toast(f"外网恢复：刚才断了 {dur:.0f} 秒", "ok")
                self.down_since = None
                self._down_toast_at = 0.0
        lbl = getattr(self, "stab_lbl", None)
        if lbl is not None:
            txt, col = self._stab_text()
            try:
                lbl.configure(text=txt, fg=col)
            except Exception:
                pass

    def _stab_text(self):
        smp = self.stab
        if len(smp) < 8:
            return "稳定性  采样中…", C_SUB
        ok = [m for _, m in smp if m is not None]
        rate = len(ok) / len(smp) * 100
        jit = (sum(abs(ok[i] - ok[i - 1]) for i in range(1, len(ok))) / (len(ok) - 1)
               if len(ok) > 1 else 0.0)
        txt = f"10 分钟 在线 {rate:.0f}% · 抖动 ±{jit:.0f} ms"
        t = self.stab_today
        if t["count"]:
            txt += f" · 今日断 {t['count']} 次 {int(t['total'])}s"
        # 这里的抖动是 TCP 握手耗时算的，被对端服务器也带进来几毫秒到几十毫秒，
        # 45 ms 以内都算正常，别一看到 ±20 就报黄让人以为网络有病。
        col = C_OK if (rate >= 99 and jit < 45) else (C_WARN if rate >= 95 else C_BAD)
        return txt, col

    def _apply_light(self, r):
        self.light = r
        ms = r["inet_ms"]
        self._stab_update(r)
        self.latency_hist.append(ms)
        if len(self.latency_hist) > 200:
            self.latency_hist = self.latency_hist[-200:]
        if ms is None:
            self.lat_val.configure(text="不通", fg=C_BAD)
        else:
            q = "优" if ms < 50 else ("良" if ms < 120 else "差")
            self.lat_val.configure(text=f"{ms:.0f} ms  {q}", fg=C_OK if ms < 50 else (C_WARN if ms < 120 else C_BAD))
        self.draw_spark()

        # 热点口实时速率（2.5 秒一拍，纯 psutil 计数，不起子进程）
        try:
            if self._hs_labels_ok():
                n = int((self.hs or {}).get("clients") or 0)
                rx, tx = r.get("hs_rx") or 0, r.get("hs_tx") or 0
                if r.get("hs_iface"):
                    tail = "" if n else " · 无设备接入"
                    extra = ""
                    if (_HS_FLOW.get("date") == str(datetime.date.today())
                            and _HS_FLOW["rx"] > 1048576):
                        extra = (f" · 今日 ↓{fmt_bytes(_HS_FLOW['rx'])} "
                                 f"↑{fmt_bytes(_HS_FLOW['tx'])}")
                    if rx < 1024 and tx < 1024:
                        self.hs_rate.configure(text=f"实时  空闲{extra}{tail}")
                    else:
                        self.hs_rate.configure(
                            text=f"实时  ↓ {fmt_rate(rx)}  ↑ {fmt_rate(tx)}{extra}{tail}")
                elif (self.hs or {}).get("state") == "On":
                    self.hs_rate.configure(text="实时  热点口还没起来")
                else:
                    self.hs_rate.configure(text="实时  ↓ —  ↑ —")
        except Exception:
            pass

        # 英雄区
        if r["wired_up"] and r["wlan_up"]:
            mode = "有线 + WiFi 同时在线"
            sub = f"有线 {r['wired_ip']} ｜ 无线 {r['wlan_ip']}"
        elif r["wired_up"]:
            mode, sub = "走网线", f"有线 IP {r['wired_ip']}"
        elif r["wlan_up"]:
            ssid = self.wlan.get("ssid") or ""
            cfg_ssids = [x.strip() for x in get_cfg("portal", "wifi_ssid", "").split(",")]
            tag = "校园 WiFi" if ssid in cfg_ssids else ("热点/其他 WiFi" if ssid else "WiFi")
            mode, sub = f"走 {tag}{('「%s」' % ssid) if ssid else ''}", f"无线 IP {r['wlan_ip']}"
        else:
            mode, sub = "没有可用出口", "网线和 WiFi 都不通"
        if ms is None:
            mode = "外网不通 · " + mode
        self.hero_line.configure(text=mode)
        self.hero_sub.configure(text=sub)
        hint, color = self._smart_hint(r, ms)
        self.hero_hint.configure(text=hint, fg=color)
        self._update_tray(ms is not None, ms)

        # 状态卡
        v, s = self.cards["wired"]
        v.configure(text="已连接" if r["wired_up"] else "断开", fg=C_OK if r["wired_up"] else C_BAD)
        spd = int(r.get("wired_speed") or 0)
        s.configure(text=(r["wired_ip"] + (f" · {spd}Mbps" if spd else ""))
                    if r["wired_up"] else "没插好/网口没起来/线坏")
        self._render_wlan_card(r)
        v, s = self.cards["gateway"]
        gw = r["gateway_ok"]
        v.configure(text="可达" if gw else "不可达", fg=C_OK if gw else C_BAD)
        s.configure(text="192.168.8.1 响应正常" if gw else "认证服务器慢或断网，守护会自己处理")
        self._render_auth()
        self._render_exit()
        self._render_daemon(self._procs_hint)

        # 侧栏状态 + 状态圆环
        if ms is not None:
            self.sidebar.set_status(f"● 在线  {ms:.0f} ms", C_OK)
            self.ring.set("ok" if ms < 50 else ("warn" if ms < 120 else "bad"), 1.0)
        else:
            self.sidebar.set_status("● 外网不通", C_BAD)
            self.ring.set("offline", 0.18)

        # 日志跟随
        tail = r["log_tail"]
        if tail:
            text_now = "\n".join(tail)
            if self.overview_log.get("1.0", "end").strip() != text_now:
                self.overview_log.configure(state="normal")
                self.overview_log.delete("1.0", "end")
                self.overview_log.insert("1.0", text_now)
                self.overview_log.see("end")
                self.overview_log.configure(state="disabled")
            if self.v_follow.get() and self.pages[3].winfo_ismapped():
                self.log_text.configure(state="normal")
                self.log_text.delete("1.0", "end")
                f = LOG_DIR / f"auto_login_{self.v_logdate.get().strip()}.log"
                if f.exists():
                    self.log_text.insert("1.0", f.read_text(encoding="utf-8", errors="replace"))
                    self.log_text.see("end")
                self.log_text.configure(state="disabled")

    def _smart_hint(self, r, ms):
        """智能建议引擎：根据当前全部状态给出一条「现在最该知道/做的事」。
        按优先级排列，只显示最关键的一条。"""
        if not r:
            return "正在采集状态…", C_SUB
        if not getattr(self, "_procs_ready", False):
            # 首轮进程采集回来之前不要说「守护没在跑」：那会儿只是还没测
            return "正在确认守护进程状态…", C_SUB
        procs = getattr(self, "_procs_hint", [])
        campus = [x.strip() for x in get_cfg("portal", "wifi_ssid", "").split(",") if x.strip()]
        ssid = (self.wlan or {}).get("ssid") or ""
        on_campus_wifi = ssid in campus
        auth = getattr(self, "auth_json", None)

        # 1. 守护不在 = 一切免谈
        if not procs:
            return "守护没在跑，断网没人管 → 点「启动守护」", C_BAD
        # 2. 认证明确未通过
        if isinstance(auth, dict) and auth.get("online") is False and ms is not None:
            return "校园网未认证 → 点「立即登录」", C_WARN
        # 3. 双通道全断
        if not r["wired_up"] and not r["wlan_up"]:
            if get_cfg("portal", "wifi_auto", "1") != "1":
                return ("网线断了，WiFi 兜底是关的（config wifi_auto=0）→ "
                        "想自动切就改成 1，或手动连校园 WiFi"), C_BAD
            return "网线和 WiFi 都不通：检查网线/热点，每分钟自动重试", C_BAD
        # 4. 外网不通但有链路
        if ms is None and self.down_since and time.time() - self.down_since > 90:
            return (f"外网已断 {int(time.time() - self.down_since)} 秒："
                    "守护退避最长等 15 分钟，急用点「重启守护」立刻重试"), C_WARN
        if ms is None:
            return "链路在，外网不通：多半没认证 → 点「立即登录」", C_WARN
        # 4.5 学校侧故障识别：今天日志里认证服务器超时多次 + 你在校园网内
        gw_to = r.get("gw_timeouts") or 0
        on_campus = r["wired_up"] or on_campus_wifi
        if gw_to >= 4 and ms is not None and on_campus:
            return (f"学校认证服务器超时 {gw_to} 次（学校侧故障），"
                    "不用操作，恢复后自动继续", C_WARN)
        # 5. 热点/外部网络：明确告知程序已放手，不安误导
        if r["wlan_up"] and not r["wired_up"] and ssid and not on_campus_wifi:
            return "不是校园网，程序已放手；插网线会自动恢复", C_ACC
        # 6. 双网卡并存
        if r["wired_up"] and r["wlan_up"]:
            return "出口看跃点，想走有线去网络操作页点「有线优先」", C_ACC
        # 7. 网线断、走校园 WiFi
        if not r["wired_up"] and on_campus_wifi:
            return "网线不通，已自动走校园 WiFi；网线恢复后自动切回有线", C_OK
        # 8. 默认出口指向已断的网卡（跃点残留）
        routes = (self.heavy or {}).get("routes") or []
        if routes and not r["wired_up"] and routes[0].get("a") == "以太网":
            return "默认出口还指向已断的网线 → 网络操作页点「智能模式」修复", C_WARN
        # 9. 一切正常
        if r["wired_up"]:
            return "有线在线，守护正常，一切自动", C_OK
        return "校园 WiFi 在线，守护正常，一切自动", C_OK

    def _render_auth(self):
        v, s = self.cards["auth"]
        data = getattr(self, "auth_json", None)
        if isinstance(data, dict) and data.get("online") is True:
            v.configure(text="已认证", fg=C_OK)
            s.configure(text=f"{data.get('userName') or ''} · {data.get('service') or ''}")
            return
        if isinstance(data, dict) and data.get("online") is False:
            v.configure(text="未认证", fg=C_BAD)
            s.configure(text="点「立即登录」")
            return
        hint = self.light.get("auth_hint") or ""
        if "已在线" in hint or "登录成功" in hint or "复检通过" in hint:
            v.configure(text="已认证", fg=C_OK)
        elif "检测到未登录" in hint or "认证未通过" in hint or "登录失败" in hint:
            v.configure(text="未认证", fg=C_BAD)
        elif "都不可用" in hint or "网线已断开" in hint or "连不上" in hint:
            v.configure(text="无出口", fg=C_WARN)
        else:
            v.configure(text="…", fg=C_SUB)
        txt = hint.split("]")[-1].strip() if hint else ""
        if "有线" in txt:
            txt = "有线在线"
        elif "无线" in txt or "WiFi" in txt:
            txt = "无线在线"
        else:
            txt = txt[:8]
        s.configure(text=txt or "等待首轮检测")

    def _render_exit(self):
        v, s = self.cards["exit"]
        routes = (self.heavy or {}).get("routes") or []
        ifaces = (self.heavy or {}).get("ifaces") or []
        if routes:
            alias = routes[0].get("a", "")
            metric = routes[0].get("m", "")
            v.configure(text=alias or "无", fg=C_TXT)
            s.configure(text=f"跃点 {metric}" if metric != "" else "")
        else:
            v.configure(text="—", fg=C_SUB)
            s.configure(text="按跃点自动选出口")

    def _render_daemon(self, procs):
        v, s = self.cards["daemon"]
        if not getattr(self, "_procs_ready", False):
            # 首轮采集还没回来：不能先报「未运行」，否则会误导用户去点「启动守护」，
            # 而实际守护可能一直在跑（实测踩过：进程在跑、卡片显示未运行）。
            v.configure(text="检测中…", fg=C_SUB)
            s.configure(text="正在确认后台程序状态")
            return
        n = len(procs)
        task = (self.heavy or {}).get("taskState", "")
        auto_on = task not in ("Disabled", "")   # 计划任务被禁用 = 自启关闭
        auto_txt = "自启开" if auto_on else "自启关"
        if n == 0:
            v.configure(text="未运行", fg=C_BAD)
            s.configure(text="点「启动守护」")
            return
        pid, ts, epoch = procs[0]
        mins = int((time.time() - epoch) / 60)
        uptime = f"{mins} 分钟" if mins < 120 else f"{mins // 60} 小时 {mins % 60} 分"
        if n == 1:
            v.configure(text="1 个 · 正常", fg=C_OK)
            s.configure(text=f"已运行 {uptime} · {auto_txt}")
        else:
            v.configure(text=f"{n} 个 · 重复！", fg=C_BAD)
            s.configure(text="见顶部横幅，点一键清理")

    def _apply_heavy(self, h, w, procs, hs=None):
        self.heavy, self.wlan, self._procs_hint = h, w, procs
        if hs is not None:
            self.hs = hs or {}
        self._procs_ready = True
        # 重复进程横幅
        show = len(procs) > 1
        if show and not self._banner_visible:
            info = "、".join(f"PID {p}({t})" for p, t in procs)
            self.banner_lbl.configure(
                text=f"  检测到 {len(procs)} 个守护进程在同时跑：{info} ——",
                bg=C_ERRCONT, fg=C_ONERR)
            self.banner_card.pack(fill="x")
            self.banner_card.layout()
            self.banner_ico.pack(side="left", padx=(14, 4), pady=5)
            self.banner_lbl.pack(side="left", fill="x", expand=True, pady=5)
            self.banner_btn.pack(side="left", padx=6, pady=3)
            self._banner_visible = True
        elif not show and self._banner_visible:
            self.banner_card.pack_forget()
            self.banner_ico.pack_forget()
            self.banner_lbl.pack_forget()
            self.banner_btn.pack_forget()
            self._banner_visible = False
        # 用新缓存重画
        if self.light:
            self._apply_light_rerender()
        self._render_exit()
        self._render_daemon(procs)
        self._maybe_heal_daemon(procs)
        self._apply_hotspot(self.hs)

    def _apply_light_rerender(self):
        r = self.light
        self._render_wlan_card(r)
        if r.get("wlan_up") and not r.get("wired_up"):
            ssid = self.wlan.get("ssid") or ""
            cfg_ssids = [x.strip() for x in get_cfg("portal", "wifi_ssid", "").split(",")]
            tag = "校园 WiFi" if ssid in cfg_ssids else ("热点/其他 WiFi" if ssid else "WiFi")
            self.hero_line.configure(text=f"走 {tag}{('「%s」' % ssid) if ssid else ''}")
            self.hero_sub.configure(text=f"无线 IP {r.get('wlan_ip')}")


# ---------------------------------------------------------------- 兼容函数
def run_cmd_bytes(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, timeout=15,
                              creationflags=NO_WINDOW).stdout
    except Exception:
        return b""


# ---------------------------------------------------------------- 托盘自启
RUN_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "CampusNetPanel"


def tray_autostart(enable):
    """面板开机托盘常驻：写/删 HKCU Run 键。写注册表不需要管理员权限。"""
    cmd = f'"{PYW}" "{APP_DIR / "控制面板.py"}" --tray'
    if enable:
        r = run(["reg", "add", RUN_KEY, "/v", RUN_NAME, "/t", "REG_SZ", "/d", cmd, "/f"])
        return "操作完成" in r or r == ""
    else:
        r = run(["reg", "delete", RUN_KEY, "/v", RUN_NAME, "/f"])
        return "找不到" in r or "操作完成" in r or r == ""


def tray_autostart_enabled():
    out = run(["reg", "query", RUN_KEY, "/v", RUN_NAME])
    return RUN_NAME in out


if __name__ == "__main__":
    # ---- 崩溃日志钩子 ----
    # pythonw 下 sys.stderr 是 None：任何 tk 回调异常在"写报告"时自己炸掉，
    # 直接带走主循环 = 无日志静默崩溃（实测踩过）。全部改写到文件。
    import traceback as _tb

    _CRASH_LOG = LOG_DIR / "panel_crash.log"
    LOG_DIR.mkdir(exist_ok=True)

    def _log_exc(et, ev, eb):
        try:
            with open(_CRASH_LOG, "a", encoding="utf-8") as _f:
                _f.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
                _tb.print_exception(et, ev, eb, file=_f)
        except Exception:
            pass

    def _tk_report(self, et, ev, eb):
        _log_exc(et, ev, eb)

    tk.Tk.report_callback_exception = _tk_report
    threading.excepthook = lambda a: _log_exc(a.exc_type, a.exc_value, a.exc_traceback)

    _lock = acquire_panel_lock()
    if _lock is None:
        # 已有面板在跑：尝试把它拉到前台；无论成败都给可见提示——
        # 以前静默退出，用户看到的就是「点了没反应」。
        _activated = _activate_existing_panel()
        try:
            import tkinter.messagebox as mb
            _root = tk.Tk()
            _root.withdraw()
            _root.attributes("-topmost", True)
            msg = ("面板已经在运行啦，我刚把它调到前面。\n\n"
                   "如果没看到窗口：看任务栏右下角托盘区的圆形图标，双击即可打开。\n"
                   "（关闭窗口只是缩到托盘，不会退出面板）") if _activated else (
                "面板已经在运行（可能是以管理员身份开的那个）。\n\n"
                "请看任务栏右下角托盘区的圆形图标，双击即可打开。\n"
                "若托盘里没有：可能是提权面板在另一个账户会话里，注销重登即可恢复。")
            mb.showinfo("校园网控制台", msg, parent=_root)
            _root.destroy()
        except Exception:
            pass
        sys.exit(0)
    minimized = "--tray" in sys.argv
    try:
        app = Panel(start_minimized=minimized)
        app.mainloop()
    except Exception:
        _log_exc(*sys.exc_info())
        raise
