# -*- coding: utf-8 -*-
"""
校园网 ePortal 自动登录（深信服 Sangfor ePortal；网关地址在 config.ini 里填）

说明：本程序用「你自己的学号 + 密码」走学校网页认证的正规流程，
     不绕过认证、不绕过计费、不改学校设备。

用法:
    python auto_login.py --check      只检查当前登录状态，不做任何修改
    python auto_login.py --login      未登录则登录（已登录直接退出）
    python auto_login.py --watch      守护模式：常驻轮询，掉线自动重连
    python auto_login.py --encrypt    把 config.ini 里明文密码转成加密串

设计要点:
    1. 先探测网关是否可达（网络未就绪就等，不浪费登录次数）
    2. 再查 getOnlineUserInfo 判断是否已登录（已登录直接返回，避免重复认证）
    3. 登录前向 pageInfo 动态获取 passwordEncrypt / RSA 公钥，不写死
    4. 密码按本页面 JS 的真实算法处理：password + ">" + mac -> 反转 -> RSA 加密
    5. 全流程日志落盘，便于事后排查
"""

import argparse
import base64
import configparser
import gzip
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.ini"
LOG_DIR = BASE_DIR / "logs"
# 面板用来「踢」守护：断网超过十几秒就写这个文件，守护在睡眠里读完即删。
WAKE_FILE = BASE_DIR / "wake.flag"

# ePortal 编码规则：等价于 JS 的 encodeURIComponent
_URI_SAFE = "-_.!~*'()"

# ---------------------------------------------------------------- 链路守卫
# 策略：有线优先，有线不可用时自动连校园 Wi-Fi，两条都不可用才放弃。
# _UPLINK 记录当前出口链路，用于日志去重和状态判断。
_IS_WIN = sys.platform.startswith("win")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_UPLINK = {"kind": "", "ip": "", "ssid": ""}
_UPLINK_LOGGED = ""
# 有线「到不了网关」从什么时候开始算。给网关抖动留缓冲，避免一跳就切 Wi-Fi。
_WIRED_FAIL_SINCE = 0.0
# 「网线已断开」状态提示只播报一次（状态变化时才记日志）。
# 2026-11-22 发现：双实例 + 每轮都写，这条日志一天能刷上千行，把真正的
# 状态变化淹没。改成：有线从有到无记一条，恢复时再记一条。
_WIRED_DOWN_ANNOUNCED = False

# 学校认证服务器持续无响应的统计（用于识别学校侧故障并提醒一次）
_GW_TIMEOUT = {"streak": 0, "last_notify": 0.0}

# 电脑自己开了 Windows 移动热点时置 True（守护不再操作无线网卡）
_HOTSPOT_ANNOUNCED = False


def _pc_hotspot_active() -> bool:
    """电脑的 Windows 移动热点是否开着。
    原理：开热点时系统会把「本地连接* N」（Wi-Fi Direct 虚拟适配器）拉起来，
    平时它们是断开的。检测到 Up 即认为热点在跑——这时绝不能碰 WLAN 网卡，
    否则 netsh wlan connect 会把用户的热点搞断（2026-11-22 用户场景）。"""
    try:
        import psutil
        for name, st in psutil.net_if_stats().items():
            if ("本地连接*" in name or "local area connection*" in name.lower()) \
                    and getattr(st, "isup", False):
                return True
    except Exception:
        pass
    return False
# 校园 Wi-Fi 连不上时的退避：在教室、地铁这些没覆盖的地方，
# 每分钟调一次 netsh 会让网卡闪断，这里做指数退避，最长 5 分钟试一次。
_WIFI_BACKOFF = {"fail": 0, "until": 0.0}
# 程序自己连上的校园 Wi-Fi。只有它才允许在有线恢复时被程序断开；
# 用户手动连的 Wi-Fi 一律不动，避免"对着干"。
_SELF_WIFI = ""
# 用户手动连的那个 Wi-Fi「从什么时候开始没外网」。用来区分
# 「你在正常用热点」和「热点/路由器根本没网、再守着就是一起断网」。
_MANUAL_DEAD_SINCE = 0.0
# 计时对应的 SSID。换了另一个手动网络就重新计时，别拿上一个网络的时长套用。
_MANUAL_DEAD_SSID = ""

def uri_enc(s: str) -> str:
    return quote(s, safe=_URI_SAFE)


# ---------------------------------------------------------------- 日志脱敏
# 学号一旦被贴进 issue，就等于公开。落盘前统一打码：只替换「配置里那个
# 真实账号」，模板文本和别人贴的示例号不受影响。
_MASK_RULES: list[tuple[str, str]] = []


def mask_account(s: str) -> str:
    """10 位学号 -> 2024***567"""
    n = len(s)
    if n <= 3:
        return "*" * n
    if n <= 6:
        return s[:1] + "*" * (n - 2) + s[-1]
    if n <= 9:
        return s[:2] + "*" * (n - 4) + s[-2:]
    return s[:4] + "*" * (n - 7) + s[-3:]


def set_mask_from_config(cp) -> None:
    _MASK_RULES.clear()
    try:
        uid = (cp.get("auth", "user_id", fallback="") or "").strip()
    except Exception:
        uid = ""
    if uid and len(uid) >= 5:
        _MASK_RULES.append((uid, mask_account(uid)))


def _mask(msg: str) -> str:
    for raw, safe in _MASK_RULES:
        if raw in msg:
            msg = msg.replace(raw, safe)
    return msg


class Logger:
    def __init__(self, quiet=False, keep_days=14):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOG_DIR / f"auto_login_{datetime.now():%Y%m%d}.log"
        self.quiet = quiet
        self._cleanup(keep_days)

    @staticmethod
    def _cleanup(keep_days):
        """清理超过保留期的日志，避免守护模式长期运行把盘塞满"""
        try:
            cutoff = time.time() - max(1, keep_days) * 86400
            for f in LOG_DIR.glob("auto_login_*.log"):
                try:
                    if f.stat().st_mtime < cutoff:
                        f.unlink()
                except OSError:
                    pass
        except Exception:
            pass

    def __call__(self, msg: str, console=True):
        line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {_mask(msg)}"
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        if console and not self.quiet:
            # pythonw.exe 下 sys.stdout 为 None，print 会抛异常并拖垮进程
            try:
                print(line, flush=True)
            except Exception:
                pass


log = None


def notify_user(title: str, body: str):
    """弹 Windows 通知（toast，会留在操作中心）。
    用途：守护模式熔断退出时提醒人——否则守护悄悄死掉，掉线就没人管了，
    用户只能等到没网才发现。只提醒，不阻塞、不抛错：通知失败不能拖垮退出流程。
    AppId 借用 PowerShell 的注册路径，这是未注册应用能弹 toast 的标准做法。"""
    # PowerShell 单引号串里不能直接放单引号；本函数文案不含单引号，做个防御性替换
    t = title.replace("'", "")
    b = body.replace("'", "")
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] > $null; "
        "[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] > $null; "
        "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        "$n = $x.GetElementsByTagName('text'); "
        "$n.Item(0).AppendChild($x.CreateTextNode('" + t + "')) > $null; "
        "$n.Item(1).AppendChild($x.CreateTextNode('" + b + "')) > $null; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'"
        ").Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            timeout=15, capture_output=True,
        )
    except Exception:
        pass


def acquire_single_instance(name="Local\\eportal_auto_login_watch"):
    """获取单实例锁，防止守护进程重复启动。

    为什么需要：2026-11-17 实测发现两个 --watch 同时存在（PID 12224/13416，
    启动时间只差 1 秒）。计划任务虽然设了 MultipleInstances=IgnoreNew，
    但同一秒内两个触发器竞争时仍会漏进去两个。
    2026-11-22 又发现一次（PID 22988/27044，同一秒被计划任务拉起两个）：
    根因是普通权限进程去 CreateMutexW 一个由提权实例持有的互斥体时，
    返回 NULL + ERROR_ACCESS_DENIED(5)，旧代码把这种情况当成 "fallback"
    放行，导致锁形同虚设。现在把 5 也视为「已有实例」。

    实现：Windows 命名互斥体（进程被强杀时操作系统自动释放，不会死锁）。
    Local 命名空间（同会话内互斥）。若锁机制本身不可用（返回 fallback），
    退化为进程扫描兜底：发现更早启动的同脚本 --watch 进程就让路。

    返回：句柄（成功） / None（已有实例） / True（fallback 且确认无重复）
    调用方必须持有返回的句柄直到进程退出，不能让它被 GC。
    """
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 不设 argtypes/restype 时句柄被截成 32 位，极端情况下会误判，
        # 这里显式声明成指针类型
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        handle = k32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        # 183 = ERROR_ALREADY_EXISTS（互斥体已存在）
        # 5   = ERROR_ACCESS_DENIED（被提权实例持有，普通权限创建失败）
        if not handle:
            if err in (183, 5):
                return None
            return "fallback"
        if err == 183:
            return None
        return handle
    except Exception:
        return "fallback"


def _another_watch_running() -> bool:
    """进程扫描兜底：有没有别的 auto_login.py --watch 在跑（且比我先启动）。
    只在互斥体机制不可用时才调用。
    注意：venv 的 pythonw.exe 是启动器壳，会拉一个解释器子进程，两者命令行
    相同——按「父进程也是 auto_login 就不算」去重，否则永远误判有别人在跑。"""
    try:
        import os
        import psutil
        me = os.getpid()
        my_exe = (sys.executable or "").lower()
        matches = {}
        for proc in psutil.process_iter(["pid", "ppid", "cmdline", "create_time"]):
            try:
                info = proc.info
                if info["pid"] == me or not info["cmdline"]:
                    continue
                cmd = " ".join(info["cmdline"])
                if "auto_login.py" not in cmd or "--watch" not in cmd:
                    continue
                matches[info["pid"]] = info
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        for pid, info in matches.items():
            if info.get("ppid") in matches:
                continue      # 壳/子进程，跳过
            exe = ((info["cmdline"] or [""])[0] or "").lower()
            # 限定同一个解释器，避免误伤其他环境的同名脚本
            if exe == my_exe and float(info["create_time"]) < psutil.Process(me).create_time():
                return True
    except Exception:
        return False
    return False


class FatalAuthError(RuntimeError):
    """不可重试的认证错误：密码错、账号被锁、账号不存在等。
    这类错误重试只会加速触发风控和锁号，必须立刻停手。"""


# ---------------------------------------------------------------- 熔断状态
# 背景（2026-11-17）：熔断本身在代码里是对的，但计划任务挂着「每 30 分钟
# 补触发」和「失败后自动重启」，会把刚停下的守护又拽起来，反复失败 10 次。
# 密码一旦填错，一天能刷几百次登录请求——这比不守护危险得多。
#
# 既然改不动计划任务（要用管理员权限），就在代码里加一道「熔断记忆」：
# 熔断后把状态写盘，下次被拉起来先看这个状态，判断该不该干活。
# 判断依据是账号密码的指纹——用户改了配置就说明已修正，立刻放行，
# 不需要人工去删文件。没改的话，最多每 6 小时允许再试一轮。
CB_FILE = BASE_DIR / "circuit_breaker.json"
CB_COOLDOWN = 6 * 3600          # 熔断后至少冷却 6 小时才允许再试
_CB_TRIAL_FILE = "cb_trial.txt"


def _credential_fingerprint(cp) -> str:
    """账号+密码的指纹。只用于判断配置有没有被改过，不可逆推密码。"""
    import hashlib
    uid = cp.get("auth", "user_id", fallback="").strip()
    pw = cp.get("auth", "password", fallback="").strip()
    return hashlib.sha256(f"{uid}\x00{pw}".encode("utf-8")).hexdigest()[:16]


def cb_check(cp) -> bool:
    """熔断闸门。返回 True 表示允许启动守护。

    三种情况放行：
      1. 没有熔断记录（正常首次运行 / 上次正常退出）
      2. 账号密码被改过（用户已修正配置）
      3. 距上次熔断超过冷却期（低频自救，避免永久瘫痪）
    """
    if not CB_FILE.exists():
        return True
    try:
        data = json.loads(CB_FILE.read_text(encoding="utf-8"))
    except Exception:
        try:
            CB_FILE.unlink()
        except OSError:
            pass
        return True

    old_fp = data.get("credential", "")
    now_fp = _credential_fingerprint(cp)
    if old_fp and old_fp != now_fp:
        log("检测到账号或密码已修改，清除熔断状态，允许重新尝试")
        try:
            CB_FILE.unlink()
        except OSError:
            pass
        return True

    elapsed = time.time() - float(data.get("time", 0))
    if elapsed < CB_COOLDOWN:
        left_h = (CB_COOLDOWN - elapsed) / 3600
        log(f"熔断冷却中：上次熔断于 {data.get('time_str', '未知')}，"
            f"还有 {left_h:.1f} 小时才允许重试。本次启动直接跳过。")
        log("如果已确认配置无误，删除 circuit_breaker.json 或稍等即可恢复。")
        return False

    log("熔断冷却期已过，进行一轮试探性重试")
    try:
        CB_FILE.unlink()
    except OSError:
        pass
    return True


def cb_trip(cp, reason: str):
    """写入熔断状态。必须无条件成功——写不进去就等于保护失效，
    所以要兜底，不能因为这里抛异常把进程搞崩。"""
    try:
        CB_FILE.write_text(
            json.dumps({
                "time": time.time(),
                "time_str": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
                "credential": _credential_fingerprint(cp),
                "reason": reason[:200],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log(f"已记录熔断状态到 {CB_FILE.name}，{CB_COOLDOWN // 3600} 小时内不再自动重试")
    except Exception as e:
        log(f"写入熔断状态失败（保护可能失效）: {type(e).__name__}: {e}")


# ensure_online 的三种结果。不能只返回 True/False：
# "网络不通"和"密码错"必须区别对待，否则退避策略和熔断判据都是错的。
ST_ONLINE = "online"          # 确认在线
ST_AUTH_FAILED = "auth_failed"  # 网关可达但认证没通过
ST_NET_FAILED = "net_failed"    # 网络层没通，认证根本没机会执行


# 触发即停手的关键词（服务端返回的 message 里出现这些就别再试了）
_FATAL_KEYWORDS = (
    "密码错误", "密码不正确", "用户密码", "账号或密码", "用户名或密码",
    "账号已锁定", "账号被锁定", "账户锁定", "已被锁定", "账号冻结",
    "账号不存在", "用户不存在", "已禁用", "已被禁用", "认证失败次数",
    "超过最大", "请输入验证码", "验证码错误",
)


# 在线日志节流：2026-11-17 统计，14 天写了 11413 行"已在线"，占日志总量 90%，
# 真正出事的几行被淹没。改成每 30 分钟最多记一条心跳，状态变化时另记。
_ONLINE_LOG_INTERVAL = 1800
_last_online_log_ts = 0.0


def _log_online(msg: str, interval: float = _ONLINE_LOG_INTERVAL):
    """限流版在线日志。只在距上次记录超过 interval 秒时才落盘。"""
    global _last_online_log_ts
    now = time.time()
    if now - _last_online_log_ts >= interval:
        _last_online_log_ts = now
        log(msg, console=False)


def decode_body(resp: requests.Response) -> str:
    """ePortal 会返回 gzip，且编码为 GBK；统一处理成 str"""
    raw = resp.content
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    for enc in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


# ---------------------------------------------------------------- 配置
def load_config() -> configparser.ConfigParser:
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_FILE}")
    # 必须关掉插值！认证 queryString 里含 URL 编码的 %20，
    # 默认的 BasicInterpolation 会把 % 当占位符，直接抛 InterpolationSyntaxError。
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(CONFIG_FILE, encoding="utf-8")
    set_mask_from_config(cp)
    return cp


def decrypt_password(stored: str) -> str:
    """支持明文或 DPAPI 加密串（enc: 前缀）"""
    if not stored:
        return ""
    if not stored.startswith("enc:"):
        return stored
    try:
        import win32crypt
        blob = base64.b64decode(stored[4:])
        return win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1].decode("utf-8")
    except Exception as e:
        raise RuntimeError(f"密码解密失败（可能换了电脑/用户）: {e}")


def encrypt_password_cmd():
    """把明文密码加密后打印出来，供粘贴进 config.ini"""
    import getpass
    import win32crypt
    pw = getpass.getpass("输入校园网密码（不回显）: ")
    if not pw:
        print("密码为空，取消")
        return
    blob = win32crypt.CryptProtectData(pw.encode("utf-8"), "eportal", None, None, None, 0)
    print("\n把下面这一行替换掉 config.ini 里的 password =")
    print("password = enc:" + base64.b64encode(blob).decode())


# ---------------------------------------------------------------- RSA
def rsa_encrypt(text: str, exp_hex: str, mod_hex: str) -> str:
    """
    复现 security.js 的 RSAUtils.encryptedString：
      - 明文按 chunkSize 分块，每块小端组装成整数
      - c = m^e mod n
      - 每块输出定长 hex 后拼接
    chunkSize = 2 * biHighIndex(n)，即 (16bit 字数 - 1) * 2 字节
    """
    n = int(mod_hex, 16)
    e = int(exp_hex, 16)
    words = (n.bit_length() + 15) // 16
    chunk_size = 2 * (words - 1)
    if chunk_size <= 0:
        raise ValueError(f"公钥模数过短（{len(mod_hex)} hex / {n.bit_length()} bit），无法分块加密")
    width = len(mod_hex)               # 每块输出定长 = 模长，保证多块拼接不错位
    data = text.encode("utf-8")
    pad = (-len(data)) % chunk_size
    if pad:
        data += b"\x00" * pad
    out = []
    for i in range(0, len(data), chunk_size):
        block = data[i:i + chunk_size]
        m = int.from_bytes(block, "little")
        c = pow(m, e, n)
        out.append(format(c, "x").zfill(width))
    return "".join(out)


# ---------------------------------------------------------------- 网络探测
def gateway_reachable(host: str, timeout=5) -> bool:
    """判断认证网关是否可达：优先 TCP 端口，退化为 socket 连接。

    timeout 从 3 秒改成 5 秒（2026-11-17）：统计 14 天日志里有 170 次
    "网关不可达"，但紧接着又恢复、且从未真正掉线，全是学校网关偶发
    响应慢造成的误报。3 秒阈值对这种设备太苛刻。
    """
    p = urlparse(host)
    h, port = p.hostname, p.port or 80
    try:
        with socket.create_connection((h, port), timeout=timeout):
            return True
    except OSError:
        return False


def internet_alive(timeout=3) -> bool:
    """直接问一句「现在到底能不能上网」：ICMP 打公网，不走认证接口。

    为什么加这一路（2026-11-20）：gateway_reachable 只测认证服务器 192.168.8.1:80，
    那台机器一忙、5 秒答不上来就被判成「网关不可达」，守护模式随即退避 10~60 秒；
    本来 10 秒能恢复的，被拖成 40 秒，用户体感就是「又断了，还越断越久」。
    加上这一路之后语义才分得清：
      认证服务器不响应 + 公网通  → 只是它慢，外网本来是好的，跳过本轮、不退避；
      认证服务器不响应 + 公网也不通 → 才算真断，按原来的退避走。
    """
    try:
        r = subprocess.run(
            ["ping", "-n", "1", "-w", str(int(timeout * 1000)), "223.5.5.5"],
            capture_output=True, timeout=timeout + 2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return b"TTL=" in r.stdout
    except Exception:
        return False


class _SourceAddrAdapter(requests.adapters.HTTPAdapter):
    """让所有请求强制从指定本机 IP（也就是指定网卡）发出去。

    为什么需要：2026-11-17 实测发现这台机器上同时存在两块在校园网内的网卡
    ——有线 172.19.32.1 和 WiFi 172.20.32.16。学校网关 192.168.8.1 两条路都能
    到达，Windows 会在两者之间摇摆。一旦流量被 WiFi 抢走而该网段又没完成认证，
    表现就是「网显示连着、什么都打不开」，程序这边则是「网关不可达」。
    绑定源地址后，无论 WiFi 连不连，认证请求都走指定的那块网卡。
    """

    def __init__(self, src_ip: str, **kwargs):
        self._src_ip = src_ip
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["source_address"] = (self._src_ip, 0)
        return super().init_poolmanager(*args, **kwargs)


def _can_reach_via(src_ip: str, host: str, port: int = 80, timeout=2) -> bool:
    """测试「从指定网卡出发」能否连上网关。用于多网卡环境下挑选可用线路。"""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.bind((src_ip, 0))
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


# ---------------------------------------------------------------- 网卡选择
# 优先级：有线 > 无线 > 其他 > 虚拟。
# 虚拟网卡（VPN / VMware / WiFi-Direct 虚拟适配器）排最后，因为它们
# 通常不能真正到达校园网关，但会在枚举时混进来干扰判断。
_NIC_PRIORITY = {"wired": 0, "wifi": 1, "other": 2, "virtual": 3}
_NIC_LABEL = {"wired": "有线", "wifi": "无线", "other": "其他", "virtual": "虚拟"}

# 缓存：每次登录都枚举网卡太慢（4 张网卡 × 2 秒超时 = 8 秒）。
# 5 分钟内复用结果；登录失败时会强制刷新。
_NIC_CACHE = {"ts": 0.0, "host": "", "result": None}
_NIC_CACHE_TTL = 300

# 上一次记录过的出口网卡说明。只在变化时写日志——否则每 60 秒一条，
# 又会把刚降下来的日志量顶回去。
_last_nic_log = ""

_VIRTUAL_HINTS = (
    "vpn", "virtual", "vmware", "hyper-v", "loopback", "tap", "tun",
    "radmin", "zerotier", "tailscale", "docker", "vmnet", "teredo",
    "isatap", "vethernet",
)
_WIFI_HINTS = ("wlan", "wi-fi", "wifi", "无线", "wlp", "wlan0")
_WIRED_HINTS = ("以太网", "ethernet", "本地连接", "enp", "eth")


def _nic_kind(name: str) -> str:
    """按网卡名猜类型。名字猜不准也没关系——后面还会做实际连通测试。"""
    n = (name or "").lower()
    # Windows 里 "本地连接* 10" 这类带星号的是 WiFi Direct 虚拟适配器，
    # 必须先判虚拟，否则会被 "本地连接" 误判成有线。
    if "*" in n or any(h in n for h in _VIRTUAL_HINTS):
        return "virtual"
    if any(h in n for h in _WIFI_HINTS):
        return "wifi"
    if any(h in n for h in _WIRED_HINTS):
        return "wired"
    return "other"


def enumerate_nics():
    """枚举本机可用 IPv4 网卡，已按优先级排好序。
    返回 [(kind, name, ip)]"""
    try:
        import psutil
    except ImportError:
        return []
    out = []
    try:
        for name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family != socket.AF_INET:
                    continue
                ip = a.address
                # 排除回环和链路本地（169.254 是没拿到 DHCP 时的临时地址）
                if ip.startswith("127.") or ip.startswith("169.254."):
                    continue
                out.append((_nic_kind(name), name, ip))
    except Exception:
        return []
    out.sort(key=lambda x: (_NIC_PRIORITY.get(x[0], 9), x[2]))
    return out


def pick_source_ip(host: str, force_refresh=False):
    """挑出真正能到达认证网关的那块网卡，优先有线。

    返回 (ip, 说明, 所有可达线路列表)。找不到返回 ("", "", [])。

    为什么强调「真正能到达」而不只看类型：
    网线插着不代表通了（可能网口坏、交换机没 DHCP），WiFi 连着也不代表能用
    （可能没认证）。所以类型只用来排序，最后一定用 bind+connect 实测。
    """
    global _NIC_CACHE
    now = time.time()
    if (not force_refresh and _NIC_CACHE["result"] is not None
            and _NIC_CACHE["host"] == host
            and now - _NIC_CACHE["ts"] < _NIC_CACHE_TTL):
        return _NIC_CACHE["result"]

    p = urlparse(host)
    h = p.hostname or "192.168.8.1"
    port = p.port or 80

    nics = enumerate_nics()
    reachable = []
    for kind, name, ip in nics:
        if _can_reach_via(ip, h, port, timeout=2):
            reachable.append((kind, name, ip))

    if not reachable:
        result = ("", "", [])
    else:
        kind, name, ip = reachable[0]      # enumerate_nics 已排序
        label = _NIC_LABEL.get(kind, kind)
        result = (ip, f"{name}({ip})｜{label}", reachable)

    _NIC_CACHE = {"ts": now, "host": host, "result": result}
    return result


def _run_quiet(cmd, timeout=15):
    """静默执行系统命令（pythonw 下不弹窗）。stdout 保持 bytes，
    由调用方按实际编码解码——netsh 在不同环境下的输出编码并不统一。"""
    return subprocess.run(
        cmd, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW,
    )


def _decode_console(raw):
    """netsh 输出可能是 UTF-8，也可能是 GBK。用「能否解出已知关键字」来判定，
    不能只看能不能解码——错误的编码有时也能"成功"解出一堆乱码。"""
    for enc in ("utf-8", "gbk"):
        try:
            t = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if any(k in t for k in ("Name", "名称", "State", "状态", "SSID")):
            return t
    return raw.decode("gbk", errors="ignore")


def wlan_info():
    """返回 (接口名, 是否已连接, 当前 SSID, 原始状态串)。中英文 netsh 输出都能解析。
    注意：'disconnected' 里也含 'connected'，必须整串比对，不能用子串判断。
    状态串用于识别「正在连接中」——这是 11-22 上午事故的修复点：用户手动连
    热点的过程中（状态=连接中），守护若发起 netsh wlan connect 会把建立中的
    连接掐掉，表现就是「热点怎么都连不上」。"""
    if not _IS_WIN:
        return ("", False, "", "")
    try:
        out = _decode_console(_run_quiet(["netsh", "wlan", "show", "interfaces"], 10).stdout)
    except Exception:
        return ("", False, "", "")
    iface = state = ssid = ""
    for line in out.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k in ("name", "名称") and not iface:
            iface = v
        elif k in ("state", "状态") and not state:
            state = v
        elif k == "ssid" and v and not ssid:
            ssid = v
    low = state.lower()
    connected = (low == "connected") or (state.strip() in ("已连接", "已連接"))
    return (iface, connected, ssid, state)


def wlan_busy(state: str) -> bool:
    """WLAN 是否处于「正在切换/连接/断开」的过渡态。过渡期绝不能发起
    netsh wlan connect / disconnect，否则会掐掉用户正在建立的连接。"""
    if not state:
        return False
    s = state.strip()
    low = s.lower()
    if low in ("connecting", "associating", "authenticating", "disconnecting",
               "ad hoc network formed"):
        return True
    return s in ("连接中", "正在连接", "关联中", "身份验证中", "正在断开",
                 "正在关联", "正在身份验证", "已連接中")


def wlan_disconnect(iface=""):
    """断开当前 Wi-Fi。有线恢复后必须做，否则两条默认路由会互相抢流量。"""
    if not _IS_WIN:
        return False
    try:
        cmd = ["netsh", "wlan", "disconnect"]
        if iface:
            cmd.append("interface=" + iface)
        _run_quiet(cmd, 10)
        return True
    except Exception:
        return False


def wlan_connect(ssid, host, timeout=15):
    """连接指定 SSID，成功返回耗时（秒），失败返回 0。
    只有真的能从 WLAN 网卡到达认证网关，才算成功——避免拿到残留地址就报成功。"""
    if not _IS_WIN:
        return 0
    try:
        _run_quiet(["netsh", "wlan", "connect", "name=" + ssid, "ssid=" + ssid], 10)
    except Exception as e:
        log(f"Wi-Fi 连接命令失败（{ssid}）: {e}", console=False)
        return 0
    t0 = time.time()
    while time.time() - t0 < timeout:
        _, connected, cur, _st = wlan_info()
        if connected and cur == ssid:
            ip = _ip_of_kind("wifi", host)
            if ip:
                return round(time.time() - t0, 1)
        time.sleep(1)
    return 0


def wlan_visible(ssids) -> bool:
    """附近能不能扫到配置里的校园 SSID。
    只用于「手动连的网络已经没外网」时判断值不值得夺回无线网卡；
    扫描失败一律按「看不到」处理，宁可不动也不乱切。"""
    if not _IS_WIN:
        return False
    try:
        out = _decode_console(_run_quiet(["netsh", "wlan", "show", "networks"], 12).stdout)
    except Exception:
        return False
    targets = {s.strip() for s in ssids if s.strip()}
    for line in out.splitlines():
        # 中英文都长这样：SSID 1 : 你的校园 WiFi 名
        if "SSID" not in line or ":" not in line:
            continue
        if line.split(":", 1)[1].strip() in targets:
            return True
    return False


def _wired_present():
    """网线还插着吗：有线网卡是否仍持有 IPv4 地址。
    enumerate_nics 已经排除了 169.254（没拿到 DHCP 的临时地址），
    所以「有地址」基本等价于「网线在、交换机也在」。
    注意 psutil 不可用时返回 False，会退化成「宁可切 Wi-Fi」，不会卡死。"""
    return any(k == "wired" for k, _n, _ip in enumerate_nics())


def _wired_link_up():
    """物理链路是否 Up。拔网线时 Windows 通常立刻置 Down，比看 IP 更快。"""
    try:
        import psutil
        for name, st in psutil.net_if_stats().items():
            if _nic_kind(name) == "wired" and getattr(st, "isup", False):
                return True
    except Exception:
        pass
    return False


def _ip_of_kind(kind, host):
    """只挑指定类型网卡上的地址，并实测能否到达网关。"""
    p = urlparse(host)
    h = p.hostname or "192.168.8.1"
    port = p.port or 80
    for k, _name, ip in enumerate_nics():
        if k == kind and _can_reach_via(ip, h, port, timeout=2):
            return ip
    return ""


def _log_uplink(kind, ip, ssid):
    """出口链路只在变化时写一行，避免每分钟刷日志。"""
    global _UPLINK_LOGGED
    sig = f"{kind}|{ip}|{ssid}"
    if sig == _UPLINK_LOGGED:
        return
    _UPLINK_LOGGED = sig
    if kind == "wired":
        log(f"出口链路：有线（{ip}）")
    elif kind == "wifi":
        log(f"出口链路：Wi-Fi {ssid}（{ip}）")
    elif kind == "manual":
        log(f"你手动连的是「{ssid}」（不是校园网），程序不抢占、不干预")
    else:
        log("出口链路：无（有线和 Wi-Fi 都不可用）")


# ---------------------------------------------------------------- 双通道模式
# 用户 2026-11-30 提的「特殊模式」：有线 + 校园 Wi-Fi 同时在线，并顺带开着移动热点。
# 同日实测：AX211 支持 AP+STA 并存，热点开着时 WLAN 仍连着校园 AP；校园门户允许
# 同一账号在有线 / 无线各持一个会话（两边分别认证都成功，互不踢）。
# 带宽不会叠加——两条链路共享账号在出口的限速（各自约 8 Mbps，同时跑合计仍约 8 Mbps）。
# 这个模式买的是「冗余」和「给平板留条路」，不是提速。
_DUAL_HS_TRY_AT = 0.0       # 上次尝试拉起热点的时刻，防止每分钟重试
_DUAL_WIFI_TRY_AT = 0.0     # 上次尝试连校园 Wi-Fi 的时刻

_PWSH51 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                       "System32", "WindowsPowerShell", "v1.0", "powershell.exe")

_HS_ON_PS = r"""
$ErrorActionPreference='Stop'
[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime] | Out-Null
$prof=[Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
$mgr=[Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($prof)
if ($mgr.TetheringOperationalState -ne 'On') { $mgr.StartTetheringAsync() | Out-Null }
$n=0
while ($mgr.TetheringOperationalState -ne 'On' -and $n -lt 25) { Start-Sleep -Milliseconds 800; $n++ }
"state=" + $mgr.TetheringOperationalState
"""


def _dual_mode(cp) -> bool:
    try:
        return cp.getboolean("portal", "dual_link", fallback=False)
    except Exception:
        return False


def _dual_start_hotspot():
    """双通道模式：热点没开就拉起来（开机自启后也能自动恢复）。
    WinRT 只有系统自带 5.1 的 PowerShell 认，PS7 里没有这个类型。"""
    global _DUAL_HS_TRY_AT
    if _pc_hotspot_active():
        return
    if time.time() - _DUAL_HS_TRY_AT < 120:
        return
    _DUAL_HS_TRY_AT = time.time()
    if not _IS_WIN or not os.path.exists(_PWSH51):
        return
    try:
        r = subprocess.run([_PWSH51, "-NoProfile", "-NonInteractive", "-Command", _HS_ON_PS],
                           capture_output=True, timeout=45, creationflags=_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", errors="ignore").strip()
        log(f"双通道：已请求开启移动热点 → {out or '(无输出)'}")
    except Exception as e:
        log(f"双通道：开热点失败 {type(e).__name__}: {e}", console=False)


def _dual_keep_wifi(cp, ssids, host):
    """双通道模式：有线在用的时候，保证校园 Wi-Fi 也连着（不主动断开）。"""
    global _DUAL_WIFI_TRY_AT, _SELF_WIFI
    if not ssids:
        return
    iface, connected, ssid, wstate = wlan_info()
    if wlan_busy(wstate):
        return                          # 正在连接/切换中，别插手中断它
    if connected and ssid in ssids:
        return
    if time.time() - _DUAL_WIFI_TRY_AT < 60:
        return
    _DUAL_WIFI_TRY_AT = time.time()
    for target in ssids:
        cost = wlan_connect(target, host)
        if cost:
            _SELF_WIFI = target
            log(f"双通道：已连上校园 Wi-Fi {target}（{cost}s）")
            return
    log("双通道：校园 Wi-Fi 暂时连不上，先只有线（下轮再试）", console=False)


def _dual_ensure_second(cp, host):
    """双通道模式：把第二条链路（Wi-Fi）也认证上。
    单独建一条绑定到 Wi-Fi 源地址的会话，不影响有线那条。"""
    ip = _ip_of_kind("wifi", host)
    if not ip:
        log("双通道：Wi-Fi 这条还没拿到能用的地址，本轮跳过", console=False)
        return
    s = build_session(cp, switch_link=False, force_bind_ip=ip)
    info = get_online_info(s, cp)
    if is_online(info):
        return
    if info.get("_query_failed") and probe_internet(s):
        return
    log(f"双通道：Wi-Fi（{ip}）未认证，补一次认证")
    if do_login(s, cp) and probe_internet(s):
        log(f"双通道：Wi-Fi（{ip}）认证通过")
    else:
        log(f"双通道：Wi-Fi（{ip}）认证没通过，下轮再试", console=False)


def ensure_uplink(cp):
    """保证「有线优先、Wi-Fi 兜底」，返回当前可用出口 IP；都不行返回空。

    规则（用户明确要求）：
      1. 有线能到认证网关 → 用有线，并断开校园 Wi-Fi（防两路打架）
      2. 有线不行 → 依次尝试配置里的校园 Wi-Fi，连上并等 DHCP
      3. 两条都不行 → 返回空，交给上层走正常的断网退避，不硬连
    """
    global _UPLINK, _WIRED_FAIL_SINCE, _SELF_WIFI, _WIRED_DOWN_ANNOUNCED
    global _MANUAL_DEAD_SINCE, _MANUAL_DEAD_SSID
    host = cp.get("portal", "host", fallback="")
    if not host:
        return ""
    try:
        auto_wifi = cp.getboolean("portal", "wifi_auto", fallback=True)
    except Exception:
        auto_wifi = True
    # 【热点模式硬开关】wifi_freeze=1 时守护绝对不碰无线：
    # 不连校园 WiFi、不断任何 WiFi、不抢任何连接。用户想用手机热点时
    # 打开它，从机制上杜绝「守护掐热点」这类事故（2026-11-22 教训）。
    try:
        freeze = cp.getboolean("portal", "wifi_freeze", fallback=False)
    except Exception:
        freeze = False
    if freeze:
        auto_wifi = False
    # 留空 = 不自动连 WiFi，只守有线（见 config.example.ini）
    ssids = [x.strip() for x in
             cp.get("portal", "wifi_ssid", fallback="").split(",") if x.strip()]
    dual = _dual_mode(cp)          # 双通道：有线在用时也保留校园 Wi-Fi，并保证热点开着
    if not _IS_WIN:
        auto_wifi = False      # 路由器等非 Windows 环境没有 netsh

    # ---- 1. 有线优先（粘滞策略：网线还在就守有线，不因一次抖动跳 Wi-Fi）
    wired = _ip_of_kind("wired", host)
    if not wired:
        # 学校网关偶发 1 到 2 秒不响应（日志里一天几十次）。
        # 一次超时不足以判死刑，隔 1 秒再测一次。
        time.sleep(1)
        wired = _ip_of_kind("wired", host)
    if wired:
        _WIRED_FAIL_SINCE = 0.0
        _MANUAL_DEAD_SINCE = 0.0      # 走有线了，手动网络那段计时作废
        _MANUAL_DEAD_SSID = ""
        if _WIRED_DOWN_ANNOUNCED:
            log("网线链路恢复")
            _WIRED_DOWN_ANNOUNCED = False
        if dual:
            # 双通道：不掐 Wi-Fi，反过来保证它也连着；顺手把热点拉起来
            _dual_keep_wifi(cp, ssids, host)
            _dual_start_hotspot()
        elif auto_wifi and _UPLINK.get("kind") != "wired":
            iface, connected, ssid, wstate = wlan_info()
            if connected and ssid in ssids:
                if ssid == _SELF_WIFI and not wlan_busy(wstate):
                    wlan_disconnect(iface)
                    _SELF_WIFI = ""
                    log(f"有线可用，已断开本程序连的 Wi-Fi（{ssid}），避免两条链路同时在线")
                elif ssid == _SELF_WIFI:
                    log(f"有线可用；Wi-Fi 正在切换中，暂不断开（{ssid}）", console=False)
                else:
                    # 用户手动连的校园 Wi-Fi 不主动断——那是他的操作。
                    # 认证时按出口 IP 走有线，不会被 Wi-Fi 抢走。
                    log(f"有线可用；检测到你手动连着「{ssid}」，不主动断开"
                        f"（认证仍走有线）", console=False)
        _log_uplink("wired", wired, "")
        _UPLINK = {"kind": "wired", "ip": wired, "ssid": ""}
        return wired

    # 有线到不了网关，先分清两种情况：
    #   A. 网线拔了（链路 Down / IP 没了）→ 立刻切 Wi-Fi
    #   B. 网线还在，只是网关或认证服务器慢 → 继续守有线，最多等 sticky 秒
    if _wired_present() and _wired_link_up():
        sticky = cp.getint("behavior", "wired_sticky_seconds", fallback=120)
        if internet_alive():
            # 外网还通，说明有线链路本身没问题，只是认证服务器慢，绝不能切
            _WIRED_FAIL_SINCE = 0.0
            if _UPLINK.get("kind") == "wired" and _UPLINK.get("ip"):
                log("有线网关暂时不响应，但外网正常，保持有线", console=False)
                return _UPLINK["ip"]
        if not _WIRED_FAIL_SINCE:
            _WIRED_FAIL_SINCE = time.time()
        waited = time.time() - _WIRED_FAIL_SINCE
        if waited < sticky:
            if _UPLINK.get("kind") == "wired" and _UPLINK.get("ip"):
                log(f"有线暂不可达（已等 {int(waited)}s/{sticky}s），网线还在，"
                    f"继续用有线", console=False)
                return _UPLINK["ip"]
            _log_uplink("", "", "")
            return ""
        log(f"有线连续 {int(waited)}s 到不了网关，网线还在也先切 Wi-Fi 兜底")
    else:
        if not _WIRED_DOWN_ANNOUNCED:
            _WIRED_DOWN_ANNOUNCED = True
            log("检测到网线已断开，自动切 Wi-Fi 兜底", console=False)

    # ---- 2. Wi-Fi 兜底
    if not auto_wifi or not ssids:
        _log_uplink("", "", "")
        return ""

    # 电脑自己开着移动热点：无线网卡正被热点占用，一律不碰。
    # （平板/手机正连着这个热点上网，netsh wlan connect 会把它们踢下线）
    global _HOTSPOT_ANNOUNCED
    if _pc_hotspot_active() and not dual:
        if not _HOTSPOT_ANNOUNCED:
            _HOTSPOT_ANNOUNCED = True
            log("检测到本机移动热点已开启，守护不再操作无线网卡（保护连热点的设备）")
        _log_uplink("manual", "", "本机热点")
        _UPLINK = {"kind": "", "ip": "", "ssid": "本机热点"}
        return ""
    _HOTSPOT_ANNOUNCED = False

    # 当前就用 Wi-Fi 且仍可达，直接用（少调 netsh，省时间）
    if _UPLINK.get("kind") == "wifi" and _UPLINK.get("ip"):
        p = urlparse(host)
        h = p.hostname or "192.168.8.1"
        if _can_reach_via(_UPLINK["ip"], h, p.port or 80, 2):
            return _UPLINK["ip"]

    iface, connected, ssid, wstate = wlan_info()

    # 【11-22 事故修复】WLAN 正在连接/切换中（用户手动连热点、或系统自动漫游），
    # 此时发起 wlan_connect / disconnect 会把建立中的连接掐掉。
    # 表现就是「热点怎么连都连不上」。过渡期一律放手，等下一轮再看。
    if wlan_busy(wstate):
        _log_uplink("manual", "", ssid or "(切换中)")
        _UPLINK = {"kind": "", "ip": "", "ssid": ssid}
        log(f"Wi-Fi 正在切换/连接中（{wstate}），本轮不介入，避免掐断你正在连的网络",
            console=False)
        return ""

    if connected and ssid in ssids:
        ip = _ip_of_kind("wifi", host)
        if ip:
            _WIFI_BACKOFF.update({"fail": 0, "until": 0.0})
            _MANUAL_DEAD_SINCE = 0.0     # 已经回到校园网，手动网络计时清掉
            _MANUAL_DEAD_SSID = ""
            _log_uplink("wifi", ip, ssid)
            _UPLINK = {"kind": "wifi", "ip": ip, "ssid": ssid}
            return ip
        log(f"Wi-Fi 已连 {ssid}，但还没拿到能用的地址，等 DHCP", console=False)

    # ---- 尊重手动操作：当前连的是别的 Wi-Fi（手机热点等）
    # 用户自己在设置里连的网络，程序不许抢。只记一条日志，随后完全放手：
    # 外网正常就当「外部网络」跳过认证；不通也不切，避免把正在用的热点断掉。
    if connected and ssid and ssid not in ssids:
        try:
            respect = cp.getboolean("portal", "wifi_respect_manual", fallback=True)
        except Exception:
            respect = True
        if respect:
            # 「尊重手动」原来的意思是：你在用热点，程序就完全放手。
            # 但放手有个副作用——热点自己没流量、或者宿舍路由器掉线时，
            # 守护也陪着一块断网，一直等到你手动改回来。
            # 现在多一层判断：手动连的网络确实没外网、且附近有校园 Wi-Fi，
            # 等够 manual_rescue_seconds 才夺回来兜底；这个值设 0 就回到原来的纯放手。
            if internet_alive():
                _MANUAL_DEAD_SINCE = 0.0
                _MANUAL_DEAD_SSID = ""
                _WIFI_BACKOFF.update({"fail": 0, "until": 0.0})
                _log_uplink("manual", "", ssid)
                _UPLINK = {"kind": "", "ip": "", "ssid": ssid}
                return ""
            try:
                grace = cp.getint("portal", "manual_rescue_seconds", fallback=180)
            except Exception:
                grace = 180
            if grace > 0:
                if _MANUAL_DEAD_SSID != ssid:
                    _MANUAL_DEAD_SSID = ssid
                    _MANUAL_DEAD_SINCE = time.time()
                waited = time.time() - _MANUAL_DEAD_SINCE
                if waited >= grace and wlan_visible(ssids):
                    log(f"你手动连的「{ssid}」已经 {int(waited)}s 没有外网，"
                        f"附近有校园 Wi-Fi，切回校园网兜底（想让它一直别管，"
                        f"把 config.ini 的 manual_rescue_seconds 改成 0）")
                    _MANUAL_DEAD_SINCE = 0.0
                    _MANUAL_DEAD_SSID = ""   # 夺回失败的话，下轮重新计时，不拿旧时长连切
                    # 落到下面的校园 Wi-Fi 连接流程
                else:
                    log(f"你手动连的是「{ssid}」（不是校园网），程序不抢占；"
                        f"目前没外网，已等 {int(waited)}s/{grace}s",
                        console=False)
                    _log_uplink("manual", "", ssid)
                    _UPLINK = {"kind": "", "ip": "", "ssid": ssid}
                    return ""
            else:
                _MANUAL_DEAD_SINCE = 0.0
                _MANUAL_DEAD_SSID = ""
                _WIFI_BACKOFF.update({"fail": 0, "until": 0.0})
                _log_uplink("manual", "", ssid)
                _UPLINK = {"kind": "", "ip": "", "ssid": ssid}
                return ""

    # ---- 没有校园网覆盖时的退避：反复 netsh 会让网卡闪断，改成指数退避
    if time.time() < _WIFI_BACKOFF["until"]:
        left = int(_WIFI_BACKOFF["until"] - time.time())
        log(f"校园 Wi-Fi 连续 {_WIFI_BACKOFF['fail']} 次连不上，{left}s 后再试", console=False)
        return ""

    for target in ssids:
        cost = wlan_connect(target, host)
        if cost:
            ip = _ip_of_kind("wifi", host)
            if ip:
                _WIFI_BACKOFF.update({"fail": 0, "until": 0.0})
                _SELF_WIFI = target
                log(f"有线不可用，已切到 Wi-Fi：{target}（{ip}，{cost}s）")
                _log_uplink("wifi", ip, target)
                _UPLINK = {"kind": "wifi", "ip": ip, "ssid": target}
                return ip

    _WIFI_BACKOFF["fail"] += 1
    delay = min(20 * (2 ** (_WIFI_BACKOFF["fail"] - 1)), 300)
    _WIFI_BACKOFF["until"] = time.time() + delay
    log(f"校园 Wi-Fi 连不上（连续 {_WIFI_BACKOFF['fail']} 次），{delay}s 内不再尝试",
        console=False)
    _log_uplink("", "", "")
    return ""


def detect_network_conflict(host: str):
    """兼容旧调用：返回 (可达 IP 列表, 告警文案)。
    实际告警已经挪到 build_session 里，这里只做一次查询。"""
    ip, desc, reachable = pick_source_ip(host)
    ips = [x[2] for x in reachable]
    if len(reachable) > 1:
        detail = "、".join(f"{n}({i})" for _, n, i in reachable)
        return ips, (f"多条线路都能到达认证网关：{detail}。"
                     f"已按「有线优先」选用 {desc}；"
                     f"如需强制指定，可在 config.ini [portal] 段设 bind_ip。")
    return ips, ""


def build_session(cp, switch_link: bool = True, force_bind_ip: str = "") -> requests.Session:
    s = requests.Session()
    s.trust_env = False                      # 关键：绝不用系统代理
    s.headers.update({
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        # 缺这个头时 pageInfo 会返回空内容，接口解析直接失败
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    })

    host = ""
    bind_ip = ""
    try:
        host = cp.get("portal", "host")
        bind_ip = cp.get("portal", "bind_ip", fallback="").strip()
    except Exception:
        pass

    # 显式绑定（双通道模式认证第二条链路时用）：跳过自动选路和链路守卫，
    # 直接把这枚会话钉指定的源地址上。
    if force_bind_ip:
        s.mount("http://", _SourceAddrAdapter(force_bind_ip))
        s.mount("https://", _SourceAddrAdapter(force_bind_ip))
        s._bind_ip = force_bind_ip
        return s

    # 链路守卫：有线优先、Wi-Fi 兜底。返回空说明两条都不可用，
    # 后面的 gateway_reachable 会失败，走正常的断网退避，不硬连。
    # switch_link=False（--check 只读探测）：只按当前已有的网卡挑出口，
    # 不连/不断 Wi-Fi、不触发手动网络兜底，避免一次状态查询改动链路。
    if switch_link:
        try:
            uplink_ip = ensure_uplink(cp)
            if uplink_ip:
                bind_ip = uplink_ip
        except Exception as e:
            log(f"链路守卫异常（沿用原配置）: {type(e).__name__}: {e}", console=False)

    # 配置里写死的 IP 会失效：DHCP 续租、换墙口、拔插网线都可能换地址。
    # 绑一个本机不存在的 IP，requests 会直接被内核拒绝
    # （Cannot assign requested address），每一轮都失败且报错难懂。
    # 所以先校验，失效就回退到自动挑选，别让写死的值把整个程序拖死。
    if bind_ip:
        local_ips = [x[2] for x in enumerate_nics()]
        if local_ips and bind_ip not in local_ips:
            log(f"配置的 bind_ip={bind_ip} 已不在本机任何网卡上"
                f"（现有: {'、'.join(local_ips)}），改用自动选择")
            bind_ip = ""

    # 手动指定优先；没指定就自动挑（有线优先）
    if not bind_ip and host:
        try:
            ip, desc, reachable = pick_source_ip(host)
            if ip:
                global _last_nic_log
                bind_ip = ip
                # 只在「选的线路变了」时写日志，避免每轮刷一行
                sig = desc
                # 只在「选的线路变了」时写日志，避免每轮刷一行。
                # 只读探测（switch_link=False）也不写：那是面板每分钟一次的状态查询，
                # 每个子进程都是新进程，去重状态不跨进程，等于每分钟刷一条。
                if switch_link and sig != _last_nic_log:
                    _last_nic_log = sig
                    if len(reachable) > 1:
                        others = "、".join(f"{n}({i})" for _, n, i in reachable[1:])
                        log(f"出口网卡: {desc}（另有 {others} 也可达，按有线优先选上面这条）")
                    else:
                        log(f"出口网卡: {desc}")
        except Exception as e:
            log(f"网卡自动选择失败（改用系统默认路由）: {type(e).__name__}: {e}")

    if bind_ip:
        adapter = _SourceAddrAdapter(bind_ip)
        s.mount("http://", adapter)
        s.mount("https://", adapter)

    # 把实际绑定的出口 IP 挂在 session 上。认证时拼 queryString / 选 MAC
    # 必须用「请求真正发出去的那块网卡」，不能再用默认路由猜——
    # 2026-11-22 上午事故：默认路由走 WLAN（热点/巴别图书馆），会话却绑定
    # 有线发出，认证参数里却填了 WLAN 的 IP/MAC，学校直接拒绝
    # 「源IP与重定向地址中用户IP不一致」，白白退避 900 秒。
    s._bind_ip = bind_ip or ""

    return s


def safe_json(text: str, tag: str):
    """解析 JSON，失败时把原始返回打进日志，避免只剩一个 JSONDecodeError"""
    try:
        return json.loads(text)
    except Exception:
        snippet = (text or "").strip()[:300]
        log(f"{tag} 返回非 JSON（长度 {len(text or '')}）：{snippet!r}")
        return None


def print_json(obj):
    """
    输出 JSON 到控制台。
    控制台可能是 GBK（cmd.exe 默认），中文直接 print 会 UnicodeEncodeError，
    而那个异常会让 --check 以非零码退出，被误读成"离线"。
    所以这里失败时退回 ASCII 转义，保证一定有可解析的输出。
    """
    try:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
    except (UnicodeEncodeError, AttributeError, OSError):
        try:
            print(json.dumps(obj, ensure_ascii=True, indent=2))
        except Exception:
            pass


def detect_local_ip(host: str) -> str:
    """取访问认证网关时实际使用的本机出口 IP（UDP connect 不发包，只查路由）"""
    p = urlparse(host)
    h = p.hostname or "192.168.8.1"
    sck = None
    try:
        sck = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sck.settimeout(3)
        sck.connect((h, p.port or 80))
        return sck.getsockname()[0]
    except Exception:
        return ""
    finally:
        # connect 超时会抛异常，若不在这里兜底，socket 句柄会一直泄漏。
        # 登录失败重试时每轮都会泄漏一个，长时间运行会耗尽句柄。
        if sck is not None:
            try:
                sck.close()
            except Exception:
                pass


def detect_mac_by_ip(ip: str) -> str:
    """按本机 IP 反查所属网卡的 MAC（去掉分隔符、转小写）。
    多网卡环境下，认证要拼的 MAC 必须是出口网卡的，不能想当然。"""
    if not ip:
        return ""
    try:
        import psutil
        for _name, addrs in psutil.net_if_addrs().items():
            ips = [a.address for a in addrs if a.family == socket.AF_INET]
            if ip in ips:
                macs = [a.address for a in addrs if a.family == psutil.AF_LINK]
                if macs:
                    return macs[0].replace(":", "").replace("-", "").lower()
    except Exception:
        pass
    return ""


def patch_query(qs: str, local_ip: str = "", local_mac: str = "") -> str:
    """把静态 query 里的 wlanuserip / mac 换成当前实际值（DHCP 换 IP、换网口时不至于失效）"""
    changed = []
    out = []
    for part in qs.split("&"):
        if part.startswith("wlanuserip=") and local_ip:
            if part != "wlanuserip=" + local_ip:
                changed.append(f"wlanuserip→{local_ip}")
            out.append("wlanuserip=" + local_ip)
        elif part.startswith("mac=") and local_mac:
            if part != "mac=" + local_mac:
                changed.append(f"mac→{local_mac}")
            out.append("mac=" + local_mac)
        else:
            out.append(part)
    if changed:
        log("静态参数已按实际网卡修正: " + ", ".join(changed))
    return "&".join(out)


def get_query_string(s: requests.Session, cp) -> str:
    """
    获取认证页参数串（? 后面那段）。
    优先从 302 跳转动态取；已登录态下网关会跳到 redirectortosuccess.jsp（不带参数），
    这时回落到配置，并把 wlanuserip 修正为本机实际出口 IP。
    """
    host = cp.get("portal", "host")
    static_qs = cp.get("portal", "query", fallback="").strip()
    # 出口 IP 优先用会话真正绑定的网卡（build_session 写入 s._bind_ip）。
    # detect_local_ip 走默认路由，多网卡在线时可能拿到「不是这条会话用的」
    # 那块网卡的 IP，填进认证参数会被学校以源 IP 不一致拒绝（11-22 事故）。
    local_ip = getattr(s, "_bind_ip", "") or detect_local_ip(host)

    try:
        r = s.get(host + "/", timeout=6, allow_redirects=False)
        loc = r.headers.get("Location", "")
        if loc and "?" in loc:
            qs = loc.split("?", 1)[1]
            if "wlanuserip=" in qs:
                # 这里的 IP 是服务端「看到」的源地址，属于权威值，不能改。
                # 只做校验：跟本机自己算的出口 IP 对不上，说明有多网卡在抢流量，
                # 这时后续认证大概率会报「源IP与重定向地址中用户IP不一致」。
                qs_ip = ""
                for kv in qs.split("&"):
                    if kv.startswith("wlanuserip="):
                        qs_ip = kv[len("wlanuserip="):]
                        break
                if local_ip and qs_ip and qs_ip != local_ip:
                    log(f"⚠ 跳转参数里的 IP={qs_ip} 与本机出口 IP={local_ip} 不一致。"
                        f"常见于多网卡（有线+WiFi 同时在校园网），认证可能失败。"
                        f"可在 config.ini 的 [portal] 段设 bind_ip={local_ip} 强制走当前线路。")
                log(f"从跳转获取 queryString（{len(qs)} 字符）")
                return qs
        log(f"跳转未携带认证参数（Location={loc[:60] or '空'}），多为已登录态，回落配置")
    except Exception as e:
        log(f"动态获取 queryString 失败: {e}")

    if static_qs:
        local_mac = detect_mac_by_ip(local_ip)
        qs = patch_query(static_qs, local_ip, local_mac)
        log(f"使用配置中的静态 queryString（出口 IP={local_ip or '未知'}，"
            f"出口网卡 MAC={local_mac or '未取到'}）")
        return qs
    raise RuntimeError("拿不到 queryString：跳转无参数且配置为空")


def get_online_info(s: requests.Session, cp) -> dict:
    """
    查询在线用户信息。
    返回三种情况，调用方必须区分：
      - 正常 dict          ：接口给出了明确答复
      - {"_query_failed": True}：接口超时/返回空/非 JSON，**这是查询失败，不等于离线**
      - {}                 ：接口正常但无内容
    """
    host = cp.get("portal", "host")
    try:
        r = s.post(host + "/eportal/InterFace.do?method=getOnlineUserInfo",
                   data="userIndex=", timeout=8)
        parsed = safe_json(decode_body(r), "getOnlineUserInfo")
        if parsed is None:
            return {"_query_failed": True}
        return parsed
    except Exception as e:
        log(f"getOnlineUserInfo 查询失败: {type(e).__name__}: {e}")
        return {"_query_failed": True}


def probe_internet(s: requests.Session) -> bool:
    """
    探外网连通性。用 204 端点：未认证时会被劫持成 302，认证正常才返回 204。
    比访问普通网页可靠（普通网页可能被劫持后仍返回 200）。
    超时压到 3 秒：这函数在离线判定路径上，不能拖太久。

    为什么放三个端点（2026-11-17 加）：
    参考 hust-campus-autologin 的做法——单个探测地址不可靠，那家的服务哪天
    下线或限流，程序就会误判「断网」然后反复重新认证，反而可能刷进学校风控。
    这里全用国内直连可达的：小米、vivo、华为。都不走 Google（大陆必超时）。
    """
    for url in ("http://connect.rom.miui.com/generate_204",
                "http://wifi.vivo.com.cn/generate_204",
                "http://connectivitycheck.platform.hicloud.com/generate_204"):
        try:
            r = s.get(url, timeout=3, allow_redirects=False)
            if r.status_code == 204:
                return True
        except Exception:
            continue
    return False


def is_online(info: dict) -> bool:
    """
    判定是否已在线。实测这个接口有三种状态：
      - result=success + userId   -> 明确在线
      - result=wait  + userIndex  -> 会话存在但用户信息未就绪（接口不稳定时的常态）
      - result=fail  + userIndex=0 -> 明确离线（2026-10-22 注销实测确认）
    注意：查询失败（_query_failed）返回 False，调用方必须另行处理，
    不能直接当成"掉线"去重新认证。
    """
    if not info or info.get("_query_failed"):
        return False
    # userIndex 可能是数字 0、字符串 "0"、空串，都代表没有会话。
    # 旧写法 if info.get("userIndex") 会把字符串 "0" 当成真值，误判成「在线」；
    # 一旦误判成在线就永远不会再发起认证，表现为「网断了它却不管」。
    idx = str(info.get("userIndex") or "").strip()
    if idx and idx.lower() not in ("0", "none", "null"):
        return True
    return False


# ---------------------------------------------------------------- 登录
def do_login(s: requests.Session, cp, dry_run: bool = False) -> bool:
    host = cp.get("portal", "host")
    user_id = cp.get("auth", "user_id", fallback="").strip()
    password = decrypt_password(cp.get("auth", "password", fallback="").strip())
    service = cp.get("auth", "service", fallback="default").strip()

    if not user_id or not password:
        log("配置缺少 user_id 或 password，无法登录")
        return False

    # 1) 打开认证页，建立会话（拿 JSESSIONID）
    qs_raw = get_query_string(s, cp)
    page_url = f"{host}/eportal/index.jsp?{qs_raw}"
    r0 = s.get(page_url, timeout=10)
    s.headers["Referer"] = page_url      # 少了 Referer 部分版本会返回空
    log(f"打开认证页: HTTP {r0.status_code}, cookie={list(s.cookies.keys())}")

    # 2) 取页面参数（加密开关 + RSA 公钥）
    qs_single = uri_enc(qs_raw)
    r1 = s.post(host + "/eportal/InterFace.do?method=pageInfo",
                data="queryString=" + qs_single, timeout=10)
    page_info = safe_json(decode_body(r1), "pageInfo")
    if not page_info:
        raise RuntimeError("pageInfo 未返回有效 JSON，拿不到加密参数")
    pwd_encrypt = str(page_info.get("passwordEncrypt", "false")).lower() == "true"
    exp_hex = page_info.get("publicKeyExponent", "")
    mod_hex = page_info.get("publicKeyModulus", "")
    log(f"pageInfo: passwordEncrypt={pwd_encrypt}, 公钥指数={exp_hex}, "
        f"模长={len(mod_hex)} hex")

    # 3) 取 mac（密码要拼上它）。优先用出口网卡的真实 MAC：多网卡时 query 里的值可能不是当前网口
    mac_from_qs = ""
    for kv in qs_raw.split("&"):
        if kv.startswith("mac="):
            mac_from_qs = kv[4:]
            break
    local_ip = getattr(s, "_bind_ip", "") or detect_local_ip(host)
    mac_dyn = detect_mac_by_ip(local_ip)
    mac = mac_dyn or mac_from_qs or "111111111"
    if mac_dyn and mac_from_qs and mac_dyn != mac_from_qs:
        log(f"query 中的 mac={mac_from_qs} 与出口网卡 MAC={mac_dyn} 不一致，采用出口网卡的")
    log(f"使用 mac={mac}（出口 IP={local_ip or '未知'}）")

    # 4) 组装密码（严格照页面 JS 的顺序）
    if pwd_encrypt:
        # 旧逻辑写的是 len(password) < 150 才加密，超长就静默改发明文；
        # 可页面要求加密时，明文必然被拒——等于密码一长就永远登不上。
        # 这里改成始终加密（RSA 本身是分块实现，长密码没问题），只留个告警。
        if len(password) >= 150:
            log(f"警告：密码长度 {len(password)} 超过 150，仍按加密提交")
        if not exp_hex or not mod_hex:
            raise RuntimeError("页面要求加密，但 pageInfo 没给出 RSA 公钥")
        payload = password + ">" + mac
        payload = payload[::-1]                      # 反转
        password_field = rsa_encrypt(payload, exp_hex, mod_hex)
        log("密码已 RSA 加密")
    else:
        password_field = password
        log("密码明文提交（页面未开启加密）")

    # 5) 提交（注意：login 的 queryString 是双重编码）
    qs_double = uri_enc(qs_single)
    body = "&".join([
        "userId=" + uri_enc(uri_enc(user_id)),
        "password=" + uri_enc(uri_enc(password_field)),
        "service=" + uri_enc(uri_enc(service)),
        "queryString=" + qs_double,
        "operatorPwd=",
        "operatorUserId=",
        "validcode=",
        "passwordEncrypt=" + uri_enc(uri_enc("true" if pwd_encrypt else "false")),
    ])
    r2_url = host + "/eportal/InterFace.do?method=login"
    if dry_run:
        log("========== DRY-RUN：参数已构造完毕，不会真正提交 ==========")
        log(f"  提交地址      : {r2_url}")
        log(f"  userId        : {uri_enc(uri_enc(user_id))}")
        log(f"  密码明文长度  : {len(password)} 字符（内容不打印）")
        log(f"  拼接后原文    : {len(password + '>' + mac)} 字符（密码>mac）")
        log(f"  是否 RSA 加密 : {pwd_encrypt}")
        if pwd_encrypt:
            log(f"  提交密文      : {len(password_field)} hex，前 16 位={password_field[:16]}...")
        else:
            log(f"  提交密码      : 明文 {len(password_field)} 字符（内容已隐藏）")
        log(f"  service       : {service}")
        log(f"  queryString   : 双重编码后 {len(qs_double)} 字符")
        log(f"  mac           : {mac}")
        log(f"  当前出口 IP   : {detect_local_ip(host)}")
        log("==========================================================")
        return True

    r2 = s.post(r2_url, data=body, timeout=12)
    text = decode_body(r2)
    log(f"登录返回: {text[:400]}")

    res = safe_json(text, "login")
    if not res:
        log("登录返回不可解析，按失败处理")
        return False

    if res.get("result") == "success":
        log("登录成功（接口返回 success）")
        return True

    msg = res.get("message") or res.get("msg") or text[:200]
    log(f"登录失败: {msg}")
    # 密码错/账号锁/验证码这类，重试只会加速风控，直接抛不可重试异常
    if any(k in msg for k in _FATAL_KEYWORDS):
        raise FatalAuthError(msg)
    # 【11-22 事故自愈】「源IP与重定向地址不一致」= 认证参数和请求出口不在同一块
    # 网卡上（修复后不该再发生，但保留兜底）：强制清网卡缓存，下一轮重新实测选路。
    if "源IP" in msg or "源 IP" in msg or "用户IP不一致" in msg:
        log("检测到源IP不一致，已强制刷新网卡缓存，下轮重新实测选路（若反复出现请反馈）")
        _NIC_CACHE["result"] = None
    return False


# ---------------------------------------------------------------- 主流程
def ensure_online(cp, retries=1) -> str:
    """
    确认在线；未在线则尝试登录。
    返回 ST_ONLINE / ST_AUTH_FAILED / ST_NET_FAILED，调用方据此决定退避与熔断。
    """
    host = cp.get("portal", "host")
    saw_auth_fail = False

    # 双通道模式：先顺手把第二条链路（Wi-Fi）也认证上。
    # 单独包一层，它出任何问题都不影响有线这条主链路。
    if _dual_mode(cp):
        try:
            _dual_ensure_second(cp, host)
        except FatalAuthError:
            raise
        except Exception as e:
            log(f"双通道第二条链路认证异常（不影响主链路）: {type(e).__name__}: {e}",
                console=False)

    for attempt in range(1, retries + 1):
        # 每一轮都重建 session。
        # 旧代码在外面建一次、重试时只清 _NIC_CACHE，可已经建好的连接池里
        # 还绑着上一轮选错的网卡，清了缓存等于没用——这是隐藏最深的 bug。
        s = build_session(cp)

        if not gateway_reachable(host):
            log(f"网关不可达（第 {attempt}/{retries} 次）", console=False)
            _NIC_CACHE["result"] = None      # 线路可能变了，下轮重新挑
            if attempt < retries:
                time.sleep(5)
            continue

        info = get_online_info(s, cp)

        # 关键分叉：查询失败 ≠ 离线。
        # 实测该接口会偶发返回空（2026-10-22 23:59:53 发生过一次，长度 0），
        # 所以单次失败先重试一次，不能立刻当作掉线去重新认证。
        if info.get("_query_failed"):
            log("接口查询失败，2 秒后重试一次", console=False)
            time.sleep(2)
            info = get_online_info(s, cp)

        if info.get("_query_failed"):
            if probe_internet(s):
                log("接口连续两次查询失败，但外网探测已通，判定在线（已避免一次误判掉线）")
                return ST_ONLINE
            log("接口连续两次查询失败且外网不通，按离线处理")
        elif is_online(info):
            _log_online(f"已在线：{info.get('userName')} / {info.get('service')} / "
                        f"{info.get('userIp')}")
            return ST_ONLINE

        log(f"检测到未登录，开始认证（第 {attempt}/{retries} 次）")
        try:
            ok = do_login(s, cp)
        except FatalAuthError as e:
            log(f"致命认证错误，立即停止重试（避免锁号）: {e}")
            raise

        if not ok:
            saw_auth_fail = True

        if ok:
            # 实测该环境存在"登录后几秒被注销"的情况，所以分两轮复检
            for wait_s in (3, 5):
                time.sleep(wait_s)
                info2 = get_online_info(s, cp)
                if is_online(info2):
                    who = info2.get("userName") or "(信息未就绪)"
                    svc = info2.get("service") or info2.get("realServiceName") or "(未知)"
                    # 关键：接口说在线不等于真能用。
                    # service 填错时服务端照样返回 success，但分配的出口是错的，外网实际不通。
                    if probe_internet(s):
                        log(f"复检通过（{wait_s}s）并已验证外网：{who} / {svc}")
                        return ST_ONLINE
                    log(f"复检接口说在线（{who} / {svc}），但外网不通！可能原因按概率排：\n"
                        f"  1) 学校认证/出口服务今天故障（认证成功≠放行正常，本日已多次出现）\n"
                        f"  2) 默认路由走了另一条没放行的链路 → 用面板「一键体检」看默认出口\n"
                        f"  3) service 确实填错（面板里换一个服务商再试）")
                    break
                log(f"登录后 {wait_s}s 复检未通过，继续观察")
            else:
                # 两轮复检都没通过，用外网兜底
                if probe_internet(s):
                    log("复检接口异常，但外网探测已通，判定登录成功")
                    return ST_ONLINE
                log("接口返回成功，但复检与外网探测均未通过，按失败处理")
                saw_auth_fail = True

        if attempt < retries:
            wait = min(30, 3 * attempt)
            log(f"等待 {wait} 秒后重试")
            # 登录失败有可能是因为选错了网卡（比如网线刚拔、WiFi 刚连上）。
            # 清掉缓存，下次重试前重新挑一遍线路。
            _NIC_CACHE["result"] = None
            time.sleep(wait)

    log("本次未能完成认证")
    # 用「这一轮到底发生过什么」来判断，而不是看最后一次赋值。
    # 旧写法只要最后一轮网关不可达就报 NET_FAILED，会把真实的认证失败
    # 说成网络失败，导致熔断永远不计数（密码填错会无限重试下去）。
    return ST_AUTH_FAILED if saw_auth_fail else ST_NET_FAILED


def smart_sleep(total, floor=5):
    """分段睡眠，期间只盯两件事：有线链路有没有变化、有没有人喊我。
    参考同类工具（kultur-512/campus-auth 的「即时响应」设计）：
    插/拔网线时立刻进入下一轮处理，而不是干等满整个检查间隔。
    只用 psutil 查链路状态（微秒级、零子进程），每 floor 秒看一眼。
    wake.flag 是面板踢一脚的开关：断网超过 10 秒就写这个文件，
    守护不用再等 60 秒常规间隔、更不用等最长 900 秒的退避。"""
    end = time.time() + total
    baseline = _wired_link_up()
    while True:
        left = end - time.time()
        if left <= 0:
            return
        if _wake_requested():
            log("收到面板唤醒请求，提前进入下一轮检查", console=False)
            return
        if _wired_link_up() != baseline:
            log("检测到有线链路变化，提前进入下一轮检查", console=False)
            return
        time.sleep(min(floor, left))


def _wake_requested() -> bool:
    """面板写 wake.flag = 「现在就检查一轮」。读完即删，不留状态。"""
    try:
        if WAKE_FILE.exists():
            WAKE_FILE.unlink(missing_ok=True)
            return True
    except Exception:
        pass
    return False


def watch_mode(cp) -> int:
    """返回退出码：正常情况永不返回（死循环）；返回即代表守护已停止。
    返回 1 = 熔断退出（计划任务会标成失败）；返回 0 = 正常跳过（不算失败）。"""
    # 熔断闸门：被计划任务反复拉起来时，这里负责拦住，别让密码错误刷成锁号
    if not cb_check(cp):
        return 0

    interval = cp.getint("behavior", "check_interval", fallback=60)
    # 下限保护：如果配置被误改成 0 或负数，time.sleep(0) 会变成忙循环，直接烧满一个核
    if interval < 10:
        log(f"配置项 check_interval={interval} 过小，已强制改为 10 秒（防止空转烧 CPU）")
        interval = 10
    # 开机初期网卡往往还没拿到 IP，前 90 秒用 3 秒间隔快速响应；
    # 之后回到常规间隔，避免长时间空转。
    warmup_until = time.time() + 90
    log(f"守护模式启动：常规间隔 {interval}s，启动后 90s 内每 3s 探测")
    fail_streak = 0        # 认证类连续失败
    net_down_streak = 0    # 网关不可达连续次数
    online_streak = 0      # 连续在线轮数，用于提前结束 warmup
    last_auth_notify = 0.0 # 认证连续失败提醒的节流（半小时一次）
    last_tick = time.time()  # 上一轮时刻，用来识别睡眠/休眠恢复
    expect_gap = 0.0         # 上一轮计划睡多久；用来区分「睡醒」和「长退避」

    while True:
        try:
            now = time.time()
            gap = now - last_tick
            # 只有「实际间隔明显超过本轮计划睡眠」才算睡眠/休眠恢复。
            # 只看固定 300 秒阈值会误判：断网退避最长 300 秒、认证失败退避
            # 最长 600 秒，正常睡完回来也会被当成刚唤醒，白等 5 秒还清缓存。
            if gap > expect_gap + 60 and gap >= 240:
                _NIC_CACHE["result"] = None
                log(f"检测到异常长间隔（{int(gap)}s，计划 {int(expect_gap)}s），"
                    f"按刚唤醒处理，等 5 秒让网卡就绪", console=False)
                time.sleep(5)
            last_tick = time.time()
            expect_gap = 0.0

            # 每轮先校正链路：网线拔了自动切 Wi-Fi，网线回来自动切回有线
            try:
                ensure_uplink(cp)
            except Exception as e:
                log(f"链路守卫异常: {type(e).__name__}: {e}", console=False)

            if not gateway_reachable(cp.get("portal", "host")):
                if internet_alive():
                    # 认证服务器慢，但外网是通的：这一轮没有什么可做的。
                    # 关键是不把它记成「断网」、也不退避——否则下一轮还要再等几十秒。
                    _GW_TIMEOUT["streak"] += 1
                    if net_down_streak:
                        log(f"认证服务器暂时不响应，但外网正常（此前连续不可达 {net_down_streak} 次已结束）")
                        net_down_streak = 0
                    else:
                        log("认证服务器暂时不响应，外网正常，本轮跳过", console=False)
                    # 连续 8 轮（约 8 分钟）都这样 = 大概率学校侧故障。
                    # 提醒一次就够了，半小时内不重复打扰。
                    if (_GW_TIMEOUT["streak"] >= 8
                            and time.time() - _GW_TIMEOUT["last_notify"] > 1800):
                        _GW_TIMEOUT["last_notify"] = time.time()
                        log("学校认证服务器已持续无响应约 8 分钟（外网正常）。"
                            "这通常是学校侧故障，你什么都不用做，服务器恢复后自动继续。")
                        notify_user("学校认证服务器持续无响应",
                                    "链路正常、外网正常，认证服务器约 8 分钟没响应——"
                                    "大概率学校侧故障，无需任何操作，恢复后会自动继续。")
                    online_streak += 1
                    if online_streak >= 2 and time.time() < warmup_until:
                        warmup_until = 0
                    expect_gap = interval
                    smart_sleep(interval)
                    continue
                # 外网也不通 = 真断（或会话已被踢）。按断网退避，别每 3 秒刷一行。
                net_down_streak += 1
                fail_streak = 0
                online_streak = 0
                if net_down_streak == 1:
                    # 第一次不可达多半是学校网关偶发慢（14 天误报 170 次）。
                    # 不写日志、只隔 8 秒复查一次，避免把抖动写成"断网"。
                    expect_gap = 8
                    smart_sleep(8)
                    continue
                if time.time() < warmup_until:
                    wait = 3
                else:
                    wait = min(10 * net_down_streak, 30)
                # 只在头几次和每隔 20 次记一条，避免刷屏
                if net_down_streak <= 4 or net_down_streak % 20 == 0:
                    log(f"网关不可达且外网不通（连续 {net_down_streak} 次），{wait}s 后重试",
                        console=False)
                expect_gap = wait
                smart_sleep(wait)     # 插网线/面板喊话能立刻打断，不干等
                continue

            if net_down_streak:
                log(f"网关恢复可达（此前连续不可达 {net_down_streak} 次）")
                net_down_streak = 0
            if _GW_TIMEOUT["streak"]:
                _GW_TIMEOUT["streak"] = 0      # 学校服务器恢复了，清零计数

            st = ensure_online(cp, retries=1)      # 重试节奏由本循环控制

            if st == ST_ONLINE:
                if fail_streak:
                    log(f"已恢复在线（此前连续失败 {fail_streak} 次）")
                fail_streak = 0
                online_streak += 1
                # 已经连续确认在线，就没必要继续 3 秒密集探测（实测一次开机
                # 在 warmup 期白白多发了 30 多次请求、写了 39 行日志）。
                if online_streak >= 2 and time.time() < warmup_until:
                    warmup_until = 0
                    log(f"已稳定在线，探测间隔切换为 {interval}s")
                wait_s = 3 if time.time() < warmup_until else interval
                expect_gap = wait_s
                smart_sleep(wait_s)
                continue                    # 这里必须回到循环开头：不然会走到底部再睡一次
            elif st == ST_NET_FAILED:
                fail_streak += 1
                online_streak = 0
                # 封顶 5 分钟：走回教学楼/插上网线这类「环境一变」，不该等太久。
                # 睡眠仍用 smart_sleep，插拔网线或面板喊话会立刻打断。
                backoff = min(interval * (2 ** min(fail_streak, 4)), 30)
                log(f"网络异常（连续 {fail_streak} 次），本轮等待 {backoff}s", console=False)
                expect_gap = backoff
                smart_sleep(backoff)
                continue
            else:  # ST_AUTH_FAILED
                fail_streak += 1
                online_streak = 0
                # 认证被拒但网关可达、密码也没被服务端点名（真正的密码/锁号错误
                # 已经在 do_login 里抛 FatalAuthError 单独处理）。剩下这类失败
                # 多半是学校接口/出口故障，等一会儿自己就好。
                # 所以这里不能停守护：一停，就真没人重连了，和你「随时有网」的目标相反。
                # 退避封顶 10 分钟，长期故障下每 10 分钟试一次，约 3 个请求，代价可忽略。
                backoff = min(interval * (2 ** min(fail_streak, 4)), 120)
                log(f"认证未通过（连续 {fail_streak} 次），本轮等待 {backoff}s", console=False)
                if fail_streak >= 5 and time.time() - last_auth_notify > 1800:
                    last_auth_notify = time.time()
                    log(f"认证连续 {fail_streak} 次未通过，但账号密码没被服务端拒绝，"
                        f"守护继续按 {backoff}s 节奏重试")
                    try:
                        notify_user("校园网认证暂时不通过",
                                    f"已连续 {fail_streak} 次认证失败，但账号密码没被拒——"
                                    "多半是学校侧接口/出口故障。守护没停，会一直重试，"
                                    "恢复后自动上线，你也可以回电脑看一眼。")
                    except Exception:
                        pass
                expect_gap = backoff
                smart_sleep(backoff)   # 学校故障期间插了网线也能立刻重试
                continue

        except FatalAuthError as e:
            log(f"密码/账号类错误，守护模式退出，不再重试：{e}")
            log("修正 config.ini 后，重启任务或重启电脑即可恢复")
            cb_trip(cp, f"致命认证错误: {e}")
            notify_user("校园网自动登录已停止",
                        f"密码/账号错误，守护已退出：{str(e)[:80]}。"
                        "掉线后将无人自动重连，请回电脑修正 config.ini 后重启任务。")
            return 1
        except Exception as e:
            # 兜底捕获。分两类，不能一律当「配置坏了」自杀：
            #   · 配置类错误（ini 损坏、文件不存在、无权限、字段缺失）：每轮都会重现，
            #     立刻熔断退出，否则只会无限刷失败；
            #   · 接口类错误（pageInfo 返回空、RSA 公钥缺失、请求超时……）：
            #     这是学校侧或瞬时故障，一杀守护就再没人重连，和「随时有网」直接冲突。
            #     按退避一直重试，连续 30 次（半小时以上）才停。
            fail_streak += 1
            online_streak = 0
            cfg_broken = isinstance(e, (configparser.Error, FileNotFoundError,
                                        PermissionError, KeyError))
            if fail_streak <= 3 or fail_streak % 10 == 0:
                # 长期故障时不要每轮刷一行，日志会盖掉真正有用的记录
                log(f"守护循环异常（连续 {fail_streak} 次）: {type(e).__name__}: {e}")
            if cfg_broken:
                log("=" * 50, console=False)
                log(f"配置类错误（{type(e).__name__}），守护停止运行。")
                log("多半是 config.ini 被改坏或文件读不到，请查看上方异常信息排查。")
                log("=" * 50, console=False)
                cb_trip(cp, f"配置错误 {fail_streak} 次: {type(e).__name__}")
                notify_user("校园网自动登录已停止",
                            f"配置类错误：{type(e).__name__}: {str(e)[:80]}。"
                            "掉线后将无人自动重连，请修好 config.ini 后重启任务。")
                return 1
            if fail_streak >= 30:
                log("=" * 50, console=False)
                log("连续异常已达 30 次（至少半小时），守护模式停止运行。")
                log("这不是网络问题，多半是配置损坏或学校接口变更，请查看上方异常信息排查。")
                log("=" * 50, console=False)
                cb_trip(cp, f"连续异常 {fail_streak} 次: {type(e).__name__}")
                notify_user("校园网自动登录已停止",
                            "守护循环连续 30 次异常（接口变更或配置问题），已停止。"
                            "掉线后将无人自动重连，详见 logs 目录最新日志。")
                return 1
            backoff = 15 if fail_streak <= 2 else min(
                interval * (2 ** min(fail_streak - 2, 4)), 120)
            expect_gap = backoff
            smart_sleep(backoff)
            continue

        expect_gap = 3 if time.time() < warmup_until else interval
        smart_sleep(expect_gap)


def main():
    global log
    ap = argparse.ArgumentParser(description="校园网 ePortal 自动登录")
    ap.add_argument("--check", action="store_true", help="只检查状态")
    ap.add_argument("--login", action="store_true", help="未登录则登录")
    ap.add_argument("--watch", action="store_true", help="守护模式")
    ap.add_argument("--dry-run", action="store_true",
                    help="只构造并打印登录参数、不提交（用于验证配置，安全）")
    ap.add_argument("--encrypt", action="store_true", help="加密配置里的密码")
    ap.add_argument("--quiet", action="store_true", help="不输出到控制台（仍写日志）")
    ap.add_argument("--uplink", action="store_true",
                    help="只诊断链路：当前走有线还是 Wi-Fi、Wi-Fi 状态")
    args = ap.parse_args()

    # 先读配置（拿日志保留天数）；--encrypt 不需要配置
    cp = None
    keep_days = 14
    try:
        cp = load_config()
        keep_days = cp.getint("logging", "keep_days", fallback=14)
    except Exception:
        pass

    log = Logger(quiet=args.quiet, keep_days=keep_days)

    if args.encrypt:
        encrypt_password_cmd()
        return 0

    if cp is None:
        log(f"读取配置失败或配置不存在: {CONFIG_FILE}")
        return 2

    # 前置完整性检查：密码为空时绝不进入认证流程。
    # 否则守护模式会每 60 秒失败一次、静默刷日志，而且根本不可能登上。
    # 缺 host 同理：每条请求都会抛 MissingSchema，报错看不懂，不如当场讲清楚。
    host = cp.get("portal", "host", fallback="").strip()
    host_ok = host.lower().startswith(("http://", "https://"))

    if not args.check:
        uid = cp.get("auth", "user_id", fallback="").strip()
        pw = cp.get("auth", "password", fallback="").strip()
        missing = [n for n, v in (("user_id（学号）", uid), ("password（密码）", pw)) if not v]
        if not host_ok:
            missing.insert(0, "host（认证网关地址，例 http://10.0.0.1）")
        if missing:
            log(f"配置不完整，缺少: {', '.join(missing)}")
            log(f"请编辑 {CONFIG_FILE} 补齐后重新运行")
            if args.watch:
                log("守护模式不会启动（避免无效重试）")
            return 3

    if args.uplink:
        ip = ensure_uplink(cp)
        iface, connected, ssid, _wstate = wlan_info()
        targets = [x.strip() for x in
                   cp.get("portal", "wifi_ssid", fallback="").split(",") if x.strip()]
        print_json({
            "uplink_ip": ip or None,
            "kind": _UPLINK.get("kind") or None,
            "wifi_iface": iface or None,
            "wifi_connected": connected,
            "wifi_ssid": ssid or None,
            "wifi_targets": targets,
        })
        return 0 if ip else 1

    if args.check:
        if not host_ok:
            # 没有 host 就发请求只会抛 MissingSchema，给一句人话
            print_json({"online": None,
                        "reason": "config.ini 里还没填认证网关 host（例 http://10.0.0.1）"})
            return 2
        s = build_session(cp, switch_link=False)
        info = get_online_info(s, cp)
        if info.get("_query_failed"):
            # 接口查不到 ≠ 离线。报 false 会误导判断（历史上就是这类误判坑）。
            # 用退出码 2 单独表示"无法判断"。
            print_json({"online": None,
                        "reason": "认证接口查询失败，无法判断在线状态",
                        "internet": probe_internet(s)})
            return 2
        if is_online(info):
            print_json({
                "online": True,
                "userName": info.get("userName"),
                "userId": info.get("userId"),
                "userIp": info.get("userIp"),
                "service": info.get("service") or info.get("realServiceName"),
                "result": info.get("result"),
                "internet": probe_internet(s),
            })
            return 0
        print_json({"online": False, "raw": info})
        return 1

    if args.dry_run:
        s = build_session(cp)
        do_login(s, cp, dry_run=True)
        return 0

    if args.watch:
        # 单实例保护：命名互斥体句柄必须活到进程退出，所以这里持在 main 的
        # 栈帧里。返回 True 表示锁机制不可用、但进程扫描确认没有重复实例。
        _lock = acquire_single_instance()
        if _lock is None:
            log("已有守护进程在运行，本次启动直接退出（单实例保护）")
            return 0
        if _lock == "fallback" and _another_watch_running():
            log("已有守护进程在运行（进程扫描确认），本次启动直接退出")
            return 0
        return watch_mode(cp)

    # 默认行为等同 --login
    try:
        st = ensure_online(cp, retries=cp.getint("behavior", "max_retry", fallback=3))
        if st != ST_ONLINE:
            print_json({"online": False, "result": st})
            return 1
        # 面板「立即登录」要靠 stdout 的 JSON 判成败；只返回退出码会被当成失败。
        s = build_session(cp, switch_link=False)
        info = get_online_info(s, cp)
        if info.get("_query_failed"):
            print_json({"online": None,
                        "reason": "认证接口查询失败，无法判断在线状态",
                        "internet": probe_internet(s)})
            return 2
        print_json({
            "online": is_online(info),
            "userName": info.get("userName"),
            "userId": info.get("userId"),
            "userIp": info.get("userIp"),
            "service": info.get("service") or info.get("realServiceName"),
            "result": info.get("result"),
            "internet": probe_internet(s),
        })
        return 0
    except FatalAuthError as e:
        log(f"致命认证错误，已停止: {e}")
        # 手动跑 --login 撞上密码错误，也要留熔断记录：
        # 否则守护下次启动会再撞一遍，白刷一次失败
        cb_trip(cp, f"手动执行致命错误: {e}")
        return 4


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:
        # pythonw 无控制台，顶层异常必须落盘，否则崩了也看不见
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_DIR / f"crash_{datetime.now():%Y%m%d}.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 未捕获异常: "
                        f"{type(e).__name__}: {e}\n")
        except Exception:
            pass
        sys.exit(9)
