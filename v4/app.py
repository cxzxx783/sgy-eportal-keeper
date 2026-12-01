# -*- coding: utf-8 -*-
"""v4 桌面外壳：pywebview(WebView2) + pystray 托盘 + 单实例。

为什么换掉 Tkinter：
  · 旧面板 4400 行单文件、全手绘，175% 缩放下窗口被系统裁掉一截；
  · 每次重数据刷新都在主线程附近做布局，卡顿和「点了没反应」都从这里来；
  · 现在界面是 HTML/CSS，Python 只管数据，窗口缩放/DPI 交给 WebView2。
"""
from __future__ import annotations

import ctypes
import datetime
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import webview

from . import core
from .service import Service

TITLE = "校园网控制台"
MUTEX_NAME = "Local\\campus_console_v4"
BASE = Path(__file__).resolve().parent
WEB = BASE / "web" / "index.html"
ASSETS = BASE / "assets"
LOG = BASE / "logs" / "v4_panel.log"
ICON_ICO = ASSETS / "icon.ico"
VERSION = "4.0.2"

# 界面自愈：页面每 2 秒（隐藏时 10 秒）调一次 snapshot，等于天然心跳。
# 超过 HEARTBEAT_TIMEOUT 秒一次请求都没有，说明 WebView2 渲染进程已死（黑框），
# 此时原地重启一个新实例——这就是「点开是个黑框」的兜底。
HEARTBEAT_TIMEOUT = 120
HEARTBEAT_GRACE = 40          # 启动阶段页面还没跑起来，先给足时间
RESTART_DELAY = 4             # 新实例等旧实例放掉互斥再起

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32.FindWindowW.restype = ctypes.c_void_p
_u32.LoadImageW.restype = ctypes.c_void_p
_u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                              ctypes.c_void_p, ctypes.c_void_p]
_u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_u32.SetForegroundWindow.argtypes = [ctypes.c_void_p]


def log(msg: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


def _log_exc(et, ev, eb) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"\n=== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
            traceback.print_exception(et, ev, eb, file=f)
    except Exception:
        pass


# ---------------------------------------------------------------- 图标
def make_icon(color: str = "#45d483", size: int = 64):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, size - 2, size - 2], radius=int(size * 0.28),
                        fill=(15, 20, 27, 255), outline=(60, 72, 90, 255), width=1)
    c = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) + (255,)
    # WiFi 弧线 + 圆点
    cx, cy = size // 2, int(size * 0.62)
    for r, w in ((int(size * 0.34), max(2, size // 18)),
                 (int(size * 0.24), max(2, size // 18)),
                 (int(size * 0.14), max(2, size // 18))):
        d.arc([cx - r, cy - r, cx + r, cy + r], start=225, end=315, fill=c, width=w)
    rr = max(2, size // 12)
    d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=c)
    return img


def ensure_icon() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    if ICON_ICO.exists():
        return
    img = make_icon("#6c8cff", 256)
    img.save(ICON_ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


# ---------------------------------------------------------------- 单实例
def acquire_lock():
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    _k32.CreateMutexW.restype = ctypes.c_void_p
    h = _k32.CreateMutexW(None, False, MUTEX_NAME)
    err = ctypes.get_last_error()
    if err in (183, 5) or not h:
        return None
    return h


def activate_existing() -> bool:
    try:
        hwnd = _u32.FindWindowW(None, TITLE)
        if hwnd:
            _u32.ShowWindow(hwnd, 9)          # SW_RESTORE
            _u32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------- DWM / 窗口
def _find_hwnd() -> int:
    try:
        return int(_u32.FindWindowW(None, TITLE) or 0)
    except Exception:
        return 0


def apply_dark_title(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        dwm = ctypes.WinDLL("dwmapi")
        on = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on))  # 深色标题栏
        # 标题栏/边框颜色（Win11 22H2+），失败不影响
        for attr, color in ((35, 0x000F0B0B), (34, 0x000F0B0B)):
            c = ctypes.c_int(color)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(c), ctypes.sizeof(c))
    except Exception:
        pass


def apply_window_icon(hwnd: int) -> None:
    if not hwnd or not ICON_ICO.exists():
        return
    try:
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x0080
        h = _u32.LoadImageW(None, str(ICON_ICO), IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
        if h:
            _u32.SendMessageW(hwnd, WM_SETICON, 0, h)
            _u32.SendMessageW(hwnd, WM_SETICON, 1, h)
    except Exception:
        pass


def logical_screen() -> tuple[int, int]:
    w = _u32.GetSystemMetrics(0)
    h = _u32.GetSystemMetrics(1)
    try:
        dpi = _u32.GetDpiForSystem()
    except Exception:
        dpi = 96
    scale = max(1.0, dpi / 96.0)
    return int(w / scale), int(h / scale)


def dpi_scale() -> float:
    try:
        return max(1.0, _u32.GetDpiForSystem() / 96.0)
    except Exception:
        return 1.0


def copy_text(text: str) -> bool:
    """不依赖浏览器权限的剪贴板写入。"""
    try:
        CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
        data = str(text).encode("utf-16-le") + b"\x00\x00"
        _u32.OpenClipboard(0)
        _u32.EmptyClipboard()
        _k32.GlobalAlloc.restype = ctypes.c_void_p
        h = _k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = _k32.GlobalLock(ctypes.c_void_p(h))
        ctypes.memmove(p, data, len(data))
        _k32.GlobalUnlock(ctypes.c_void_p(h))
        _u32.SetClipboardData(CF_UNICODETEXT, ctypes.c_void_p(h))
        _u32.CloseClipboard()
        return True
    except Exception:
        try:
            _u32.CloseClipboard()
        except Exception:
            pass
        return False


# ---------------------------------------------------------------- API
class Api:
    def __init__(self, app: "ConsoleApp"):
        self._app = app
        self._service = app.service

    # 数据
    def snapshot(self):
        self._app.beat()
        t0 = time.time()
        data = self._service.snapshot()
        cost = time.time() - t0
        if cost > 0.8:
            log(f"snapshot 慢：{cost:.2f}s")
        return data

    def js_log(self, msg):
        log(f"JS: {str(msg)[:3000]}")
        return {"ok": True}

    def start_job(self, name, payload=None):
        return self._service.start_job(str(name), payload or {})

    def job_status(self, job_id):
        return self._service.job_status(str(job_id))

    def set_page(self, page):
        return self._service.set_page(str(page))

    def set_visible(self, visible):
        return self._service.set_hidden(not bool(visible))

    def log_dates(self):
        return {"ok": True, "dates": core.list_logs()}

    def get_logs(self, date):
        return {"ok": True, "text": core.read_log(str(date))}

    # 配置 / 外观
    def save_theme(self, theme):
        theme = "light" if str(theme) == "light" else "dark"
        try:
            core.ini_write([("ui", "theme", theme)])
            with self._service.lock:
                self._service._cfg_at = 0
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def set_autostart(self, enable):
        ok, msg = core.tray_autostart(bool(enable))
        return {"ok": ok, "message": msg}

    def autostart_enabled(self):
        return {"ok": True, "enabled": core.tray_autostart_enabled()}

    # 本地打开
    def open_path(self, kind):
        kind = str(kind)
        target = {
            "logs": core.LOG_DIR,
            "app": core.APP_DIR,
            "config": core.CONFIG,
            "backup": core.BACKUP_DIR,
        }.get(kind)
        if not target:
            return {"ok": False, "error": "未知路径"}
        try:
            os.startfile(str(target))        # noqa: S606 - 固定本地路径
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_uri(self, uri):
        try:
            os.startfile(str(uri))           # noqa: S606 - 固定系统设置 URI
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_old_panel(self):
        try:
            subprocess.Popen(
                [str(core.PYW), str(core.APP_DIR / "控制面板.py")],
                cwd=str(core.APP_DIR),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def copy_text(self, text):
        return {"ok": copy_text(str(text))}

    # 窗口
    def window_action(self, action):
        action = str(action)
        if action == "hide":
            self._app.hide()
        elif action == "minimize":
            self._app.minimize()
        elif action == "quit":
            self._app.quit()
        elif action == "show":
            self._app.show()
        return {"ok": True}

    def diag_text(self):
        try:
            s = self._service.snapshot()
            return {"ok": True, "text": json.dumps(s, ensure_ascii=False, indent=2)[:20000]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def version(self):
        return {"ok": True, "version": VERSION, "python": sys.version.split()[0]}


# ---------------------------------------------------------------- 外壳
def idle_exit_minutes() -> float:
    """读 config.ini [ui] idle_exit_min：面板缩进托盘多少分钟后自动退出。

    默认 0（不退出）。面板进程 + WebView2 常驻约 270MB，机器吃紧就设成 30，
    缩托盘半小时后它自己退，认证守护不受影响，双击启动器随时回来。
    """
    try:
        import configparser

        cp = configparser.ConfigParser(interpolation=None)
        cp.read(BASE.parent / "config.ini", encoding="utf-8")
        return max(0.0, float(cp.get("ui", "idle_exit_min", fallback=0) or 0))
    except Exception:
        return 0.0


class ConsoleApp:
    def __init__(self, start_hidden: bool = False, idle_exit: float | None = None):
        self.start_hidden = start_hidden
        self.service = Service()
        self._service = self.service          # 兼容内部引用，避免 js_api 递归暴露
        self.window = None
        self.icon = None
        self._quitting = False
        self._notified_tray = False
        self._fitted = False
        self._theme = "dark"
        self._last_beat = time.monotonic()
        self._hidden_since = 0.0
        self._idle_exit = idle_exit_minutes() if idle_exit is None else max(0.0, idle_exit)

    # ---- 界面心跳
    def beat(self) -> None:
        self._last_beat = time.monotonic()

    def _start_render_watchdog(self) -> None:
        def loop():
            time.sleep(HEARTBEAT_GRACE)
            while not self._quitting:
                time.sleep(10)
                if self._quitting:
                    return
                if self._idle_exit and self._hidden_since:
                    idle = (time.monotonic() - self._hidden_since) / 60
                    if idle >= self._idle_exit:
                        log(f"面板已缩在托盘 {idle:.0f} 分钟，按 ui.idle_exit_min={self._idle_exit:g} 退出，认证守护照常跑")
                        self.quit()
                        return
                gap = time.monotonic() - self._last_beat
                if gap < HEARTBEAT_TIMEOUT:
                    continue
                log(f"界面 {int(gap)} 秒没有任何响应，判定黑屏，自动重启面板")
                self._restart_panel()
                return

        threading.Thread(target=loop, daemon=True, name="render-watchdog").start()

    def _restart_panel(self) -> None:
        entry = BASE.parent / "校园网控制台.py"
        args = [sys.executable, str(entry)]
        if self.start_hidden:
            args.append("--tray")
        args += ["--delay", str(RESTART_DELAY)]
        try:
            subprocess.Popen(
                args,
                cwd=str(entry.parent),
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
                close_fds=True,
            )
            log("新实例已拉起，本进程退出")
        except Exception as e:
            log(f"自动重启失败：{e}")
        os._exit(0)

    # ---- 托盘
    def _tray_image(self):
        color = {"ok": "#45d483", "bad": "#f07a7a"}.get(self._service.status_for_tray(), "#8a97a8")
        return make_icon(color, 64)

    def _start_tray(self):
        try:
            import pystray
            from pystray import Menu, MenuItem

            menu = Menu(
                MenuItem("打开控制台", self.show, default=True),
                MenuItem("立即登录", lambda: self._service.start_job("login")),
                MenuItem("开 / 关热点", self._toggle_hotspot),
                MenuItem("重启守护", lambda: self._service.start_job("restart_daemon")),
                Menu.SEPARATOR,
                MenuItem("退出", self.quit),
            )
            self.icon = pystray.Icon("campus_console_v4", self._tray_image(), TITLE, menu)
            threading.Thread(target=self.icon.run, daemon=True, name="tray").start()
            threading.Thread(target=self._tray_watch, daemon=True, name="tray-watch").start()
            log("托盘已启动")
        except Exception as e:
            log(f"托盘启动失败：{e}")
            self.icon = None

    def _toggle_hotspot(self):
        st = (self._service.hotspot or {}).get("state")
        self._service.start_job("hotspot_off" if st == "On" else "hotspot_on")

    def _tray_watch(self):
        last = None
        while not self._quitting and self.icon:
            try:
                st = self._service.status_for_tray()
                if st != last:
                    self.icon.icon = self._tray_image()
                    self.icon.title = {
                        "ok": f"{TITLE} · 在线",
                        "bad": f"{TITLE} · 外网不通",
                    }.get(st, f"{TITLE} · 检测中")
                    last = st
            except Exception:
                pass
            time.sleep(3)

    def _fit_window(self) -> None:
        """加载完成后放大到设计尺寸；pywebview 的 resize/move 参数是逻辑像素。
        高度必须跟着屏幕走：固定 790 在 1366x768 这类本子上会超出屏幕，
        底部按钮和设置区直接看不见（小屏用户的第一反应是「功能没了」）。"""
        lw, lh = logical_screen()
        w = min(1200, max(900, lw - 80))
        h = min(790, max(600, lh - 130))    # 留出标题栏和任务栏
        x = max(0, (lw - w) // 2)
        y = max(0, (lh - h) // 2 - 20)
        try:
            self.window.restore()
            self.window.resize(w, h)
            self.window.move(x, y)
            log(f"窗口适配：逻辑 {w}x{h} @ {x},{y}（屏幕 {lw}x{lh}）")
        except Exception as e:
            log(f"窗口适配失败：{e}")

    # ---- 窗口
    def _on_loaded(self):
        try:
            hwnd = _find_hwnd()
            apply_dark_title(hwnd)
            apply_window_icon(hwnd)
            if hwnd and not self._fitted:
                self._fitted = True
                self._fit_window()
        except Exception as e:
            log(f"加载后处理失败：{e}")
        if self.start_hidden:
            self.hide()

    def _on_closing(self):
        if self._quitting:
            return True
        self.hide()
        if not self._notified_tray and self.icon:
            self._notified_tray = True
            try:
                self.icon.notify("窗口已缩到托盘，双击图标可以再打开。", TITLE)
            except Exception:
                pass
        return False

    def show(self):
        try:
            self.window.show()
            try:
                self.window.restore()
            except Exception:
                pass
            self._service.set_hidden(False)
            self._hidden_since = 0.0
            hwnd = _find_hwnd()
            if hwnd:
                _u32.ShowWindow(hwnd, 9)
                _u32.SetForegroundWindow(hwnd)
        except Exception as e:
            log(f"show 失败：{e}")

    def hide(self):
        try:
            self.window.hide()
            self._service.set_hidden(True)
            if not self._hidden_since:
                self._hidden_since = time.monotonic()
        except Exception as e:
            log(f"hide 失败：{e}")

    def minimize(self):
        try:
            self.window.minimize()
        except Exception:
            pass

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        self._service.stop()
        try:
            if self.icon:
                self.icon.stop()
        except Exception:
            pass
        try:
            self.window.destroy()
        except Exception:
            pass

    # ---- 启动
    def run(self):
        ensure_icon()
        lw, lh = logical_screen()
        w = max(900, min(1200, int(lw * 0.92)))
        h = max(600, min(790, int(lh * 0.86)))
        log(f"启动 v{VERSION}：屏幕逻辑 {lw}x{lh}，窗口 {w}x{h}，hidden={self.start_hidden}")

        scale = dpi_scale()
        self.window = webview.create_window(
            TITLE,
            url=str(WEB),
            js_api=Api(self),
            width=w,
            height=h,
            min_size=(int(820 * scale), int(560 * scale)),
            background_color="#0b0f14",
            text_select=True,
            hidden=self.start_hidden,
            maximized=False,
        )
        self.window.events.loaded += self._on_loaded
        self.window.events.closing += self._on_closing
        self._start_tray()
        self._start_render_watchdog()
        webview.start(gui="edgechromium", debug=False, private_mode=True,
                      icon=str(ICON_ICO) if ICON_ICO.exists() else None)


def migrate_autostart() -> None:
    """第一次运行新版时，把开机自启从旧面板迁到新版（旧值留档）。"""
    marker = BASE / ".autostart_migrated"
    if marker.exists():
        return
    try:
        old = core._reg_query(core.RUN_NAME_OLD)
        new = core._reg_query(core.RUN_NAME_NEW)
        if old and not new:
            (BASE / "_backup_autostart_old.txt").write_text(old, encoding="utf-8")
            ok, _ = core.tray_autostart(True)
            log(f"开机自启迁移：旧值 {old!r} -> 新版 ok={ok}")
        marker.write_text(datetime.datetime.now().isoformat(), encoding="utf-8")
    except Exception as e:
        log(f"开机自启迁移失败：{e}")


def main(argv: list[str] | None = None) -> int:
    argv = list(argv or sys.argv[1:])
    start_hidden = "--tray" in argv
    # 可以先等一会儿再启动（自愈重启时给旧实例留出退出时间）
    sys.excepthook = _log_exc
    threading.excepthook = lambda a: _log_exc(a.exc_type, a.exc_value, a.exc_traceback)

    delay = 0.0
    if "--delay" in argv:
        try:
            delay = max(0.0, min(30.0, float(argv[argv.index("--delay") + 1])))
        except (IndexError, ValueError):
            delay = 0.0
    if delay:
        time.sleep(delay)

    idle_exit = None
    if "--idle-exit" in argv:
        try:
            idle_exit = max(0.0, float(argv[argv.index("--idle-exit") + 1]))
        except (IndexError, ValueError):
            idle_exit = None

    lock = acquire_lock()
    if lock is not None:
        pass
    elif activate_existing():
        log("已有实例，已拉到前台")
        return 0
    else:
        # 找不到窗口：多半是上一个实例正在退出，等它放掉互斥再接管
        for _ in range(24):
            time.sleep(0.5)
            lock = acquire_lock()
            if lock is not None:
                log("旧实例已退出，接管启动")
                break
        if lock is None:
            log("已有实例，但没找到窗口（可能在托盘）")
            return 0

    migrate_autostart()
    app = ConsoleApp(start_hidden=start_hidden, idle_exit=idle_exit)
    try:
        app.run()
    except Exception:
        _log_exc(*sys.exc_info())
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
