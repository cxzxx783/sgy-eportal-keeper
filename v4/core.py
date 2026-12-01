# -*- coding: utf-8 -*-
"""v4 后端底座：复用旧面板里已经验证过的采集/系统调用逻辑。

为什么还要 import 旧文件：
  · 登录守护 auto_login.py 和这些 PowerShell 片段是长期实测出来的（坑很多），
    重写一遍只会引入新 bug；
  · 本次真正要换的是界面层，后台采集照旧。

旧文件只作为"库"加载，不会创建任何 Tk 窗口。
"""
from __future__ import annotations

import base64
import datetime
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
CONFIG = APP_DIR / "config.ini"
LOG_DIR = APP_DIR / "logs"
AUTO_LOGIN = APP_DIR / "auto_login.py"
TASK_NAME = "校园网自动登录"
_exe = Path(sys.executable)
_pyw = _exe.with_name("pythonw.exe")
_py = _exe.with_name("python.exe")
PYW = _pyw if _exe.name.lower() == "python.exe" and _pyw.exists() else _exe
# 需要读 stdout 的子进程必须用 python.exe；pythonw 没有标准输出
PYTHON = _py if _exe.name.lower() == "pythonw.exe" and _py.exists() else _exe
BACKUP_DIR = APP_DIR / "config_backups"

SERVICES = [
    ("默认（校园内网）", "default"),
    ("中国电信", "ctc"),
    ("中国移动", "cmcc"),
    ("中国联通", "unicom"),
]
SERVICE_LABEL = {code: label for label, code in SERVICES}


def _load_legacy():
    import importlib.util

    path = APP_DIR / "控制面板.py"
    if not path.exists():
        raise RuntimeError("找不到 控制面板.py（v4 复用它的采集与系统调用）")
    spec = importlib.util.spec_from_file_location("campus_legacy_panel", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)          # __name__ != "__main__"，不会启动 Tk
    return mod


legacy = _load_legacy()

# 直接透传的稳定能力
probe_net = legacy.probe_net
heavy_status = legacy.heavy_status
hotspot_status = legacy.hotspot_status
hotspot_set_script = legacy.hotspot_set_script
wlan_detail = legacy.wlan_detail
count_daemon_procs = legacy.count_daemon_procs
kill_daemons = legacy.kill_daemons
ps = legacy.ps
ps_admin = legacy.ps_admin
run = legacy.run
decode_console = legacy.decode_console
get_cfg = legacy.get_cfg
ini_write = legacy.ini_write
ini_read = legacy.ini_read
snapshot_metrics = legacy.snapshot_metrics
snapshot_powersave = legacy.snapshot_powersave
_read_metric_snapshot = legacy._read_metric_snapshot
fmt_bytes = legacy.fmt_bytes
fmt_rate = legacy.fmt_rate
ping_rtts = legacy.ping_rtts
link_quality = legacy.link_quality
ping_stats = legacy.ping_stats
PWSH = legacy.PWSH
PING = legacy.PING
NETSH = legacy.NETSH
NO_WINDOW = legacy.NO_WINDOW


# ---------------------------------------------------------------- 配置文件
def read_config() -> dict:
    data, _ = ini_read()
    return data


def _int(v, default: int) -> int:
    try:
        return int(str(v).strip())
    except Exception:
        return default


def config_public() -> dict:
    d = read_config()
    portal = d.get("portal", {})
    auth = d.get("auth", {})
    beh = d.get("behavior", {})
    log = d.get("logging", {})
    ui = d.get("ui", {})
    pwd = auth.get("password", "")
    try:
        wifi_auto = portal.get("wifi_auto", "0") == "1"
        freeze = portal.get("wifi_freeze", "0") == "1"
        respect = portal.get("wifi_respect_manual", "1") == "1"
    except Exception:
        wifi_auto, freeze, respect = False, False, True
    return {
        "user_id": auth.get("user_id", ""),
        "password_set": bool(pwd),
        "password_enc": pwd.startswith("enc:"),
        "service": auth.get("service", "default"),
        "service_label": SERVICE_LABEL.get(auth.get("service", "default"), "默认（校园内网）"),
        "host": portal.get("host", ""),
        "wifi_ssid": portal.get("wifi_ssid", ""),
        "wifi_auto": wifi_auto,
        "wifi_freeze": freeze,
        "wifi_respect_manual": respect,
        "check_interval": _int(beh.get("check_interval", "60"), 60),
        "max_retry": _int(beh.get("max_retry", "3"), 3),
        "wired_sticky_seconds": _int(beh.get("wired_sticky_seconds", "120"), 120),
        "keep_days": _int(log.get("keep_days", "14"), 14),
        "theme": ui.get("theme", "dark"),
        "glass": ui.get("glass", "none"),
        "last_geometry": ui.get("last_geometry", ""),
    }


def backup_config() -> str:
    try:
        BACKUP_DIR.mkdir(exist_ok=True)
        if not CONFIG.exists():
            return ""
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = BACKUP_DIR / f"config_{stamp}.ini"
        dst.write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        olds = sorted(BACKUP_DIR.glob("config_*.ini"))
        for p in olds[:-10]:
            try:
                p.unlink()
            except OSError:
                pass
        return dst.name
    except Exception:
        return ""


def encrypt_password(pwd: str) -> str:
    import win32crypt

    blob = win32crypt.CryptProtectData(pwd.encode("utf-8"), "eportal", None, None, None, 0)
    return "enc:" + base64.b64encode(blob).decode("ascii")


# ---------------------------------------------------------------- 日志
def list_logs() -> list[dict]:
    out = []
    if not LOG_DIR.exists():
        return out
    for p in sorted(LOG_DIR.glob("auto_login_*.log"), reverse=True):
        m = re.search(r"auto_login_(\d{8})\.log$", p.name)
        if not m:
            continue
        d = m.group(1)
        out.append({
            "date": f"{d[:4]}-{d[4:6]}-{d[6:]}",
            "name": p.name,
            "size": p.stat().st_size,
        })
    return out


def read_log(date: str, max_bytes: int = 400_000) -> str:
    d = (date or "").replace("-", "")
    p = LOG_DIR / f"auto_login_{d}.log"
    if not p.exists():
        return ""
    try:
        data = p.read_bytes()
        if len(data) > max_bytes:
            data = data[-max_bytes:]
            # 丢掉被截断的第一行
            nl = data.find(b"\n")
            if nl > 0:
                data = data[nl + 1:]
        return data.decode("utf-8", errors="replace")
    except Exception as e:
        return f"读取日志失败: {e}"


# ---------------------------------------------------------------- 轻量工具
def tcp_ping_ms(host: str = "223.5.5.5", port: int = 53, timeout: float = 2.0):
    return legacy.tcp_ping_ms(host, port, timeout)


def wake_daemon() -> None:
    """给守护放一个一次性唤醒文件；它在睡眠/退避里会立刻进入下一轮。"""
    try:
        (APP_DIR / "wake.flag").write_text(str(time.time()), encoding="utf-8")
    except Exception:
        pass


def daemon_task_state() -> str:
    out = ps(f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
             f"if ($t) {{ $t.State }} else {{ 'Missing' }}", timeout=20)
    return (out or "").strip().splitlines()[-1] if out else ""


def start_daemon_task() -> str:
    return ps(f"Start-ScheduledTask -TaskName '{TASK_NAME}'", timeout=25)


def stop_daemon_task() -> str:
    return ps(f"Stop-ScheduledTask -TaskName '{TASK_NAME}'", timeout=25)


def restart_daemon() -> str:
    stop_daemon_task()
    kill_daemons()
    time.sleep(1)
    start_daemon_task()
    time.sleep(2.5)
    return f"{len(count_daemon_procs())} 个守护进程"


def run_auto_login(flag: str, timeout: int = 240) -> str:
    return run([str(PYTHON), str(AUTO_LOGIN), flag, "--quiet"], timeout=timeout)


def parse_json_from_output(out: str):
    if not out:
        return None
    i = out.find("{")
    if i < 0:
        return None
    try:
        return json.loads(out[i:])
    except Exception:
        return None


def open_in_explorer(path: Path) -> None:
    try:
        os.startfile(str(path))          # noqa: S606 - 本地固定路径
    except Exception:
        pass


def open_uri(uri: str) -> None:
    try:
        os.startfile(uri)                # noqa: S606 - 固定系统设置 URI
    except Exception:
        pass


def run_cmd_bytes(cmd: list) -> bytes:
    try:
        import subprocess
        return subprocess.run(cmd, capture_output=True, timeout=15,
                              creationflags=NO_WINDOW).stdout or b""
    except Exception:
        return b""


# ---------------------------------------------------------------- 开机自启
RUN_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME_NEW = "CampusConsoleV4"
RUN_NAME_OLD = "CampusNetPanel"


def _reg_query(name: str) -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            val, _ = winreg.QueryValueEx(k, name)
            return str(val or "")
    except Exception:
        return ""


def tray_autostart_enabled() -> bool:
    return bool(_reg_query(RUN_NAME_NEW))


def tray_autostart(enable: bool) -> tuple[bool, str]:
    entry = f'"{PYW}" "{APP_DIR / "校园网控制台.py"}" --tray'
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, RUN_NAME_NEW, 0, winreg.REG_SZ, entry)
                try:
                    winreg.DeleteValue(k, RUN_NAME_OLD)
                except FileNotFoundError:
                    pass
                return True, "已开启"
            try:
                winreg.DeleteValue(k, RUN_NAME_NEW)
            except FileNotFoundError:
                pass
            return True, "已关闭"
    except Exception as e:
        return False, str(e)
