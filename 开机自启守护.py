# -*- coding: utf-8 -*-
r"""开机自启守护（后台，无窗口）。

由计划任务「校园网控制台_开机自启守护」在登录后 20 秒拉起，负责四件事：

1. 等任务栏/托盘（explorer）就绪再动手，避免图标被吞掉；
2. 检查 控制面板.py 在不在——v4 按文件名加载它，缺了面板直接崩
   （pythonw 没控制台，报错看不见，表现就是「开机没图标」）；
3. 面板没在跑就拉起来（pythonw 校园网控制台.py --tray），最多试 5 次；
4. 登录守护（auto_login.py --watch）没在跑就补一个，并顺手做一次在线体检。

全程写 logs\autostart_YYYYMMDD.log，哪一步失败都留痕，不用再靠猜。

手动跑一次看结果：
    python.exe 开机自启守护.py
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parent
LOG_DIR = APP / "logs"
PANEL = APP / "校园网控制台.py"
LEGACY = APP / "控制面板.py"
AUTO = APP / "auto_login.py"

_exe = Path(sys.executable)
_pyw = _exe.with_name("pythonw.exe")
_py = _exe.with_name("python.exe")
PYW = _pyw if _pyw.exists() else _exe
PY = _py if _py.exists() else _exe

DETACH = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
NO_WIN = 0x08000000

TAG = "[自启守护]"


def log(msg: str) -> None:
    line = f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        LOG_DIR.mkdir(exist_ok=True)
        with (LOG_DIR / f"autostart_{datetime.date.today():%Y%m%d}.log").open(
            "a", encoding="utf-8"
        ) as f:
            f.write(line + "\n")
    except Exception:
        pass


def ps(cmd: str, timeout: int = 25) -> str:
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, timeout=timeout, creationflags=NO_WIN,
        )
        return (r.stdout or b"").decode("utf-8", "replace").strip()
    except Exception as e:
        log(f"powershell 调用失败：{e}")
        return ""


def count_proc(marker: str) -> int:
    """数一数命令行里带某标记的 python/pythonw 进程。"""
    cmd = (
        "@(Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{marker}*' }}).Count"
    )
    out = ps(cmd)
    try:
        return int(out.split()[-1])
    except Exception:
        return 0


def wait_explorer(limit: int = 180) -> bool:
    start = time.time()
    while time.time() - start < limit:
        if ps("(Get-Process explorer -ErrorAction SilentlyContinue | Measure-Object).Count") not in ("", "0"):
            log(f"任务栏就绪（等待 {int(time.time() - start)} 秒）")
            time.sleep(5)  # 再给托盘区几秒，避免图标注册时托盘还没建好
            return True
        time.sleep(5)
    log(f"警告：等了 {limit} 秒 taskbar 仍未就绪，继续尝试拉起")
    return False


def ensure_legacy() -> bool:
    if LEGACY.exists() and LEGACY.stat().st_size > 0:
        return True
    log("严重：控制面板.py 不在了。v4 面板按文件名加载它，缺了直接起不来。"
        "从仓库重新拉一份放回项目根目录即可。")
    return False


def start_panel() -> None:
    subprocess.Popen(
        [str(PYW), str(PANEL), "--tray"],
        cwd=str(APP),
        creationflags=DETACH,
        close_fds=True,
    )


def start_daemon() -> None:
    subprocess.Popen(
        [str(PYW), str(AUTO), "--watch", "--quiet"],
        cwd=str(APP),
        creationflags=DETACH,
        close_fds=True,
    )


def main() -> int:
    log(f"{TAG} 开始检查（Python={_exe.name}，目录={APP}）")

    wait_explorer()
    ensure_legacy()

    # ---- 面板（托盘图标）----
    panel_ok = False
    for i in range(1, 6):
        if count_proc("校园网控制台.py") > 0:
            log(f"面板已在运行（第 {i} 次检查），不动它")
            panel_ok = True
            break
        log(f"面板没在跑，第 {i}/5 次拉起")
        start_panel()
        time.sleep(15)
        if count_proc("校园网控制台.py") > 0:
            log("面板已拉起，托盘图标应在几秒内出现")
            panel_ok = True
            break
    if not panel_ok:
        log("失败：面板连续 5 次没起来，请看 v4\\logs\\v4_panel.log 与 _v4err.txt")

    # ---- 登录守护 ----
    if count_proc("auto_login.py") == 0:
        log("登录守护没在跑，补一个 --watch")
        start_daemon()
        time.sleep(8)
        log(f"登录守护进程数：{count_proc('auto_login.py')}")
    else:
        log(f"登录守护在跑（进程数 {count_proc('auto_login.py')}）")

    # ---- 在线体检（没登录就补登一次）----
    online = None
    child_env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        r = subprocess.run(
            [str(PY), str(AUTO), "--check", "--quiet"],
            cwd=str(APP), capture_output=True, timeout=60,
            creationflags=NO_WIN, env=child_env,
        )
        raw = (r.stdout or b"").decode("utf-8", "replace").strip()
        data = {}
        try:
            data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        except Exception:
            pass
        online = data.get("online")
        log(
            "在线体检：online={} 账号={} IP={} 运营商={} 外网={}".format(
                online, data.get("userName", "?"), data.get("userIp", "?"),
                data.get("service", "?"), data.get("internet", "?"),
            )
        )
    except Exception as e:
        log(f"在线体检失败：{e}")

    if online is False:
        log("当前未登录，补登一次")
        try:
            subprocess.run(
                [str(PY), str(AUTO), "--login", "--quiet"],
                cwd=str(APP), capture_output=True, timeout=120,
                creationflags=NO_WIN, env=child_env,
            )
            log("补登命令已执行，详见 logs\\auto_login_*.log")
            time.sleep(5)
            log(f"补登后面板进程数={count_proc('校园网控制台.py')}")
        except Exception as e:
            log(f"补登失败：{e}")

    log(f"{TAG} 结束：面板={'OK' if panel_ok else 'FAIL'}")
    return 0 if panel_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

