# -*- coding: utf-8 -*-
"""v4 服务层：缓存、采样、状态判定、动作任务。

设计原则（针对旧面板的三个真实毛病）：
  1. 永远不把界面清空：采集失败只标记「上次值 + 已过期」，不覆盖成空。
  2. 所有点击都有明确状态：pending → 成功/失败，成败以系统实际状态为准。
  3. 重活全部在后台线程 + 任务队列里，界面只读缓存，2 秒轮询不会卡。
"""
from __future__ import annotations

import copy
import datetime
import json
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from . import core

APP_DIR = core.APP_DIR
LOG_DIR = core.LOG_DIR
STAB_FILE = APP_DIR / "stability.json"
HS_FLOW_FILE = APP_DIR / "hs_traffic.json"


# ---------------------------------------------------------------- 小工具
def _now() -> float:
    return time.time()


def _today() -> str:
    return str(datetime.date.today())


def _load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _fmt_ago(ts: float) -> str:
    if not ts:
        return "从未"
    d = max(0, int(_now() - ts))
    if d < 2:
        return "刚刚"
    if d < 60:
        return f"{d} 秒前"
    if d < 3600:
        return f"{d // 60} 分钟前"
    return f"{d // 3600} 小时前"


# ---------------------------------------------------------------- 任务
@dataclass
class Job:
    id: str
    name: str
    title: str
    state: str = "running"          # running / done / error
    lines: list = field(default_factory=list)
    message: str = ""
    result: dict = field(default_factory=dict)
    started: float = field(default_factory=_now)
    ended: float = 0.0

    def say(self, text: str) -> None:
        t = datetime.datetime.now().strftime("%H:%M:%S")
        self.lines.append(f"[{t}] {text}")
        if len(self.lines) > 120:
            self.lines = self.lines[-120:]

    def done(self, message: str, **result) -> None:
        self.state = "done"
        self.message = message
        self.result.update(result)
        self.ended = _now()
        self.say(message)

    def fail(self, message: str, **result) -> None:
        self.state = "error"
        self.message = message
        self.result.update(result)
        self.ended = _now()
        self.say(message)

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "title": self.title,
            "state": self.state,
            "lines": self.lines[-80:],
            "message": self.message,
            "result": self.result,
            "started": self.started,
            "ended": self.ended,
        }


# ---------------------------------------------------------------- 服务
class Service:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._job_lock = threading.Lock()
        self._active_job: Job | None = None
        self._jobs: dict[str, Job] = {}

        self.light: dict = {}
        self.heavy: dict = {}
        self.hotspot: dict = {}
        self.wlan: dict = {}
        self.auth: dict = {}
        self.procs: list = []
        self.procs_ok = False
        self.task_state = ""
        self.task_result = None

        self.light_ts = 0.0
        self.heavy_ts = 0.0
        self.hotspot_ts = 0.0
        self.wlan_ts = 0.0
        self.auth_ts = 0.0
        self.procs_ts = 0.0
        self.task_ts = 0.0

        self.errors = {
            "heavy": "", "hotspot": "", "wlan": "", "auth": "", "procs": "", "task": "",
        }

        self.stab: deque = deque()
        self.down_since: float | None = None
        self.down_toast_at = 0.0
        self.wake_at = 0.0
        self.today = {"date": _today(), "count": 0, "total": 0.0, "longest": 0.0}
        self._load_stability()

        self.events: deque = deque(maxlen=60)
        self._event_id = 0
        self._last_event_text = ""
        self._last_event_at = 0.0

        self.hidden = False
        self.page = "overview"
        self._stopped = False
        self._known_devices: set[str] = set()
        self._cfg_cache: dict = {}
        self._cfg_at = 0.0
        self._recent_cache: list = []
        self._recent_at = 0.0
        # 守护自愈：用户主动「停止守护」时写这个文件，之后不再自动拉起
        self.stop_flag = APP_DIR / "daemon_off.flag"
        self._revive_at = 0.0
        self._revive_notified = 0.0

        self._start_threads()

    # ---------------- 线程
    def _start_threads(self) -> None:
        for fn in (self._light_loop, self._heavy_loop, self._hotspot_loop,
                   self._proc_loop, self._auth_loop, self._task_loop):
            threading.Thread(target=fn, daemon=True, name=f"sampler-{fn.__name__}").start()

    def stop(self) -> None:
        self._stopped = True

    def _light_loop(self) -> None:
        while not self._stopped:
            try:
                r = core.probe_net()
                with self.lock:
                    self.light = r
                    self.light_ts = _now()
                    self._update_stability(r)
                    self._check_hotspot_devices(r)
            except Exception as e:
                with self.lock:
                    self.errors["light"] = f"{type(e).__name__}: {e}"
            time.sleep(8 if self.hidden else 2.5)

    def _heavy_loop(self) -> None:
        while not self._stopped:
            try:
                h = core.heavy_status()
                w = core.wlan_detail()
                with self.lock:
                    if isinstance(h, dict) and h:
                        self.heavy = h
                        self.heavy_ts = _now()
                        self.errors["heavy"] = ""
                        self.task_state = str(h.get("taskState") or "")
                        self.task_result = h.get("lastResult")
                        if self.task_state:
                            self.task_ts = _now()
                        # HEAVY_PS 顺手把热点状态也查了（同一次 PowerShell 调用）。
                        # 直接拿来用，热点页就能少起一路 5.1 进程。
                        hs2 = h.get("hotspot")
                        if isinstance(hs2, dict) and hs2.get("state") in ("On", "Off"):
                            self.hotspot, self.hotspot_ts = hs2, _now()
                            self.errors["hotspot"] = ""
                    else:
                        self.errors["heavy"] = "重数据读取失败（保留上次值）"
                    if isinstance(w, dict) and w:
                        self.wlan = w
                        self.wlan_ts = _now()
                        self.errors["wlan"] = ""
                    else:
                        self.errors["wlan"] = "WiFi 信息读取失败（保留上次值）"
            except Exception as e:
                with self.lock:
                    self.errors["heavy"] = f"{type(e).__name__}: {e}"
            time.sleep(30 if self.hidden else 15)

    def _hotspot_loop(self) -> None:
        while not self._stopped:
            try:
                hs = core.hotspot_status()
                with self.lock:
                    if isinstance(hs, dict) and hs:
                        self.hotspot = hs
                        self.hotspot_ts = _now()
                        self.errors["hotspot"] = ""
                    else:
                        self.errors["hotspot"] = "热点状态读取失败（保留上次值）"
            except Exception as e:
                with self.lock:
                    self.errors["hotspot"] = f"{type(e).__name__}: {e}"
            # 热点状态：HEAVY_PS 每轮已经带回一份，这里只做补漏。
            # 以前每 12 秒单独起一次 PowerShell 5.1 查 WinRT（冷启动约 2.5 秒、
            # 一个进程几十 MB），和重数据那路完全重复。现在放慢，开热点页时才勤查。
            if self.hidden:
                delay = 90
            elif self.page == "hotspot":
                delay = 10
            else:
                delay = 45
            time.sleep(delay)

    def _proc_loop(self) -> None:
        while not self._stopped:
            try:
                procs = core.count_daemon_procs()
                with self.lock:
                    self.procs = procs or []
                    self.procs_ok = True
                    self.procs_ts = _now()
                    self.errors["procs"] = ""
            except Exception as e:
                with self.lock:
                    self.procs_ok = False
                    self.errors["procs"] = f"{type(e).__name__}: {e}"
            time.sleep(15 if self.hidden else 5)

    def _auth_loop(self) -> None:
        # 首次立刻查，之后 60 秒一次；--check 是只读的，不会重复认证。
        # 收托盘 / 最小化时后台自己也在查，面板没必要同样勤，放慢到 3 分钟，
        # 省掉一次 python 子进程 + 一轮网关请求。
        while not self._stopped:
            try:
                out = core.run_auto_login("--check", timeout=120)
                data = core.parse_json_from_output(out)
                with self.lock:
                    if isinstance(data, dict):
                        self.auth = data
                        self.auth_ts = _now()
                        self.errors["auth"] = ""
                    else:
                        self.errors["auth"] = "认证状态查询没有返回 JSON（保留上次值）"
            except Exception as e:
                with self.lock:
                    self.errors["auth"] = f"{type(e).__name__}: {e}"
            time.sleep(180 if self.hidden else 60)

    def _task_loop(self) -> None:
        while not self._stopped:
            try:
                st = core.daemon_task_state()
                with self.lock:
                    if st:
                        self.task_state = st
                        self.task_ts = _now()
                        self.errors["task"] = ""
                    else:
                        self.errors["task"] = "计划任务状态读取失败（保留上次值）"
            except Exception as e:
                with self.lock:
                    self.errors["task"] = f"{type(e).__name__}: {e}"
            try:
                self._maybe_revive_daemon()
            except Exception:
                pass
            time.sleep(45)

    def _maybe_revive_daemon(self) -> None:
        """守护没在跑就拉起来。

        守护是「随时有网」的最后一道保险：它一旦退出（被结束、崩溃、计划任务
        被停），就没有任何东西会去重连，用户往往要等到彻底断网才发现。
        只在确认「进程真的没有」时动手——进程数据必须是 60 秒内的成功采样，
        避免一次读失败就把刚起来的守护再拉一遍，搞出双实例。
        """
        if self._stopped:
            return
        job = self._active_job
        if job and job.name in ("start_daemon", "restart_daemon", "stop_daemon", "self_heal"):
            return                       # 用户正在手动操作，别插手
        if self.stop_flag.exists():
            return                       # 用户主动停的，不抢回
        if not (self.procs_ok and self.procs_ts and _now() - self.procs_ts < 60):
            return
        if self.procs:
            return
        st = self.task_state
        if not st or st in ("Running", "Disabled"):
            return                       # 还在启动中 / 用户把任务禁用了
        if (core.APP_DIR / "circuit_breaker.json").exists():
            return                       # 熔断中，拉起来它也自己会退
        if _now() - self._revive_at < 180:
            return
        self._revive_at = _now()
        core.start_daemon_task()
        if _now() - self._revive_notified > 600:
            self._revive_notified = _now()
            self._event("warn", "发现后台守护没在跑，已自动拉起")

    # ---------------- 稳定性 / 事件
    def _load_stability(self) -> None:
        d = _load_json(STAB_FILE, {})
        if d.get("date") == _today():
            self.today = {
                "date": d.get("date"),
                "count": int(d.get("count") or 0),
                "total": float(d.get("total") or 0),
                "longest": float(d.get("longest") or 0),
            }

    def _save_stability(self) -> None:
        try:
            STAB_FILE.write_text(json.dumps(self.today, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _event(self, level: str, text: str) -> None:
        now = _now()
        if text == self._last_event_text and now - self._last_event_at < 60:
            return
        self._event_id += 1
        self._last_event_text, self._last_event_at = text, now
        self.events.append({"id": self._event_id, "ts": now, "level": level, "text": text})
        if len(self.events) > 60:
            self.events.popleft()

    def _update_stability(self, r: dict) -> None:
        now = _now()
        ms = r.get("inet_ms")
        self.stab.append((now, ms))
        while self.stab and now - self.stab[0][0] > 600:
            self.stab.popleft()

        if ms is None:
            if self.down_since is None:
                self.down_since = now
            else:
                # 断 10 秒催守护一次（限流 45 秒）
                if now - self.down_since >= 10 and r.get("wired_up") and now - self.wake_at >= 45:
                    self.wake_at = now
                    core.wake_daemon()
                    self._event("info", "外网断了，已催后台立刻重查")
                if now - self.down_since >= 60 and now - self.down_toast_at >= 180:
                    self.down_toast_at = now
                    self._event("warn", f"外网已断 {int(now - self.down_since)} 秒，后台在重试")
        else:
            if self.down_since is not None:
                dur = now - self.down_since
                if dur >= 4:
                    self.today["count"] = int(self.today.get("count") or 0) + 1
                    self.today["total"] = float(self.today.get("total") or 0) + dur
                    self.today["longest"] = max(float(self.today.get("longest") or 0), dur)
                    self.today["date"] = _today()
                    self._save_stability()
                    if dur >= 8:
                        self._event("ok", f"外网恢复，刚才断了 {dur:.0f} 秒")
                self.down_since = None
                self.down_toast_at = 0.0

    def _check_hotspot_devices(self, r: dict) -> None:
        hs = self.hotspot or {}
        if hs.get("state") != "On":
            self._known_devices.clear()
            return
        for d in hs.get("devices") or []:
            ip = d.get("ip")
            if ip and ip not in self._known_devices:
                self._known_devices.add(ip)
                self._event("ok", f"新设备连上热点：{ip}")

    # ---------------- 配置缓存
    def config(self) -> dict:
        now = _now()
        if now - self._cfg_at < 3 and self._cfg_cache:
            return copy.deepcopy(self._cfg_cache)
        d = core.config_public()
        self._cfg_cache, self._cfg_at = d, now
        return copy.deepcopy(d)

    # ---------------- 状态判定
    def _stability_stats(self) -> dict:
        smp = list(self.stab)
        ok = [m for _, m in smp if m is not None]
        rate = (len(ok) / len(smp) * 100) if smp else None
        jit = None
        if len(ok) > 1:
            jit = sum(abs(ok[i] - ok[i - 1]) for i in range(1, len(ok))) / (len(ok) - 1)
        return {
            "samples": len(smp),
            "online_rate": rate,
            "jitter": jit,
            "today_count": int(self.today.get("count") or 0),
            "today_total": float(self.today.get("total") or 0),
            "today_longest": float(self.today.get("longest") or 0),
        }

    def _policy(self, cfg: dict) -> dict:
        freeze = bool(cfg.get("wifi_freeze"))
        auto = bool(cfg.get("wifi_auto"))
        dual = bool(cfg.get("dual_link"))
        if freeze:
            mode, label = "hotspot", "热点保护"
        elif dual:
            mode, label = "dual", "双通道"
        elif auto:
            mode, label = "auto_wifi", "有线断了自动连校园 WiFi"
        else:
            mode, label = "wired_only", "只走有线"
        return {
            "mode": mode,
            "label": label,
            "wifi_auto": auto,
            "wifi_freeze": freeze,
            "dual": dual,
            "respect_manual": bool(cfg.get("wifi_respect_manual", True)),
        }

    def _health(self, cfg: dict, r: dict) -> dict:
        if not self.light_ts:
            return {"level": "loading", "title": "正在读取网络状态", "sub": "首次采集通常 2 秒内完成",
                    "hint": "稍等一下，不用点任何东西。", "reasons": ["正在读网卡、IP 和外网连通性"]}

        procs_ready = self.procs_ok
        n = len(self.procs)
        ms = r.get("inet_ms")
        wired, wlan = r.get("wired_up"), r.get("wlan_up")
        auth = self.auth if isinstance(self.auth, dict) else {}
        online = auth.get("online")
        hs = self.hotspot or {}
        ssid = (self.wlan or {}).get("ssid") or ""
        campus = [x.strip() for x in str(cfg.get("wifi_ssid") or "").split(",") if x.strip()]
        on_campus = ssid in campus
        manual_wifi = bool(ssid) and not on_campus

        level, title, sub, hint = "ok", "网络正常", "", ""
        if not procs_ready:
            level, title = "loading", "正在确认后台守护"
            sub = "还没拿到进程列表，先不判断"
            hint = "稍等 2 秒。"
        elif n == 0:
            level, title = "bad", "后台守护没在跑"
            sub = "断网后不会自动恢复"
            hint = "点「启动守护」把它拉起来。"
        elif ms is None:
            if not wired and not wlan:
                level, title = "bad", "没有可用出口"
                sub = "网线和 WiFi 都不通"
                hint = "先检查网线；WiFi 兜底是否开启看下面策略。"
            elif online is False:
                level, title = "warn", "校园网未认证"
                sub = "链路在，但认证没过"
                hint = "点「立即登录」，通常 3~10 秒。"
            else:
                level, title = "warn", "外网不通"
                sub = "链路在，但出不去"
                hint = "先点「立即登录」，不行再看「诊断」。"
        else:
            if wired:
                sub = f"有线 {r.get('wired_ip') or ''}".strip()
                if int(r.get("wired_speed") or 0):
                    sub += f" · {int(r.get('wired_speed'))} Mbps"
                hint = "有线在线，后台会自动维持认证。"
            elif wlan:
                sub = f"WiFi「{ssid or '未命名'}」{r.get('wlan_ip') or ''}".strip()
                hint = "现在走 WiFi；插上网线会自动切回有线。"
            else:
                sub = "外网可用"
                hint = "网络正常。"

        reasons = []
        if n > 1:
            reasons.append(f"检测到 {n} 个守护进程同时在跑，容易互相踢会话，点「清理重复进程」。")
        if ms is not None and (r.get("gw_timeouts") or 0) >= 4:
            reasons.append(f"今天日志里学校认证服务器超时 {r['gw_timeouts']} 次；这是学校侧问题，后台只能重试，不能提速。")
        if not wired and not wlan and not cfg.get("wifi_auto") and not cfg.get("wifi_freeze"):
            reasons.append("当前策略是「只走有线」，所以网线断了不会自动连 WiFi。想兜底去「网络」页打开。")
        if manual_wifi:
            reasons.append(f"你手动连的是「{ssid}」，不是校园网；后台默认不动，"
                           "只有它确实没外网、附近又扫得到校园 WiFi 时才会切回兜底。")
        if hs.get("state") == "On":
            src = hs.get("src") or ""
            if src and "以太网" not in src and "Ethernet" not in src:
                reasons.append(f"热点出口是「{src}」：电脑用无线同时发热点，同一张网卡分时，速度会明显下降。")
            else:
                reasons.append("热点已开，出口是有线；平板的速度上限取决于这条网线（当前协商 100 Mbps）。")
        if cfg.get("wifi_freeze"):
            reasons.append("热点保护已开：后台完全不碰无线网卡，不会连 WiFi、也不会断你的热点。")
        if online is True:
            reasons.append(f"认证在线：{auth.get('userName') or ''} / {auth.get('service') or ''}。")
        if not reasons:
            reasons.append("没有发现异常。后台每 60 秒检查一次，掉线会自己重连。")

        return {
            "level": level,
            "title": title,
            "sub": sub,
            "hint": hint,
            "reasons": reasons[:5],
        }

    def _recent_log_events(self) -> list[dict]:
        """从今日日志里提炼「最近发生」，过滤掉每分钟一条的出口链路噪音。"""
        if _now() - self._recent_at < (15 if self.hidden else 5):
            return self._recent_cache
        self._recent_at = _now()
        text = core.read_log(_today(), max_bytes=120_000)
        if not text:
            return []
        rows = []
        last_key, last_at = "", 0.0
        for line in text.splitlines()[-260:]:
            m = re.match(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*(.+)$", line.strip())
            if not m:
                continue
            ts, body = m.group(1), m.group(2).strip()
            if "出口链路：有线" in body and "手动" not in body:
                continue
            if body.startswith("本次未能完成认证") or body.startswith("网关不可达（第"):
                continue
            # 把 Python 异常/HTTP 细节压成一句人话，避免时间线被堆栈撑爆
            if ("getOnlineUserInfo" in body and "失败" in body) or "Max retries exceeded" in body:
                body = "认证接口暂时连不上（网关没响应）"
            elif "接口查询失败" in body:
                body = "网关没响应，2 秒后重试"
            elif body.startswith(("{", "[", "File \"")) or "Traceback" in body:
                continue
            body = re.sub(r"\s+", " ", body)
            if len(body) > 76:
                body = body[:75] + "…"
            level = "info"
            if any(k in body for k in ("失败", "不可达", "断", "超时", "错误")):
                level = "warn"
            if any(k in body for k in ("已在线", "恢复", "成功", "已切到")):
                level = "ok"
            try:
                dt = datetime.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").timestamp()
            except Exception:
                dt = 0
            key = re.sub(r"\d+", "#", body)[:24]
            if key == last_key and dt - last_at < 120:
                continue
            last_key, last_at = key, dt
            rows.append({"time": ts[11:16], "text": body, "level": level})
        self._recent_cache = rows[-8:]
        return self._recent_cache

    def _build_snapshot(self) -> dict:
        cfg = self.config()
        r = self.light or {}
        health = self._health(cfg, r)
        hs = self.hotspot or {}
        w = self.wlan or {}
        auth = self.auth if isinstance(self.auth, dict) else {}
        stab = self._stability_stats()

        procs = [{"pid": p[0], "start": p[1], "epoch": p[2]} for p in self.procs]
        hotspot = {
            "state": hs.get("state") or "",
            "on": hs.get("state") == "On",
            "ssid": hs.get("ssid") or "",
            "band": hs.get("band") or "",
            "band_text": {"FiveGigahertz": "5 GHz", "TwoPointFourGigahertz": "2.4 GHz",
                          "Auto": "自动", "Unknown": "未知"}.get(hs.get("band") or "", "—"),
            "src": hs.get("src") or "",
            "clients": int(hs.get("clients") or 0),
            "ip": hs.get("ip") or "",
            "iface": hs.get("iface") or "",
            "devices": hs.get("devices") or [],
            "ps_mode": hs.get("ps_mode") or "",
            "rx": float(r.get("hs_rx") or 0),
            "tx": float(r.get("hs_tx") or 0),
            "rx_text": core.fmt_rate(r.get("hs_rx") or 0),
            "tx_text": core.fmt_rate(r.get("hs_tx") or 0),
            "today_rx": int(core.legacy._HS_FLOW.get("rx") or 0),
            "today_tx": int(core.legacy._HS_FLOW.get("tx") or 0),
            "today_rx_text": core.fmt_bytes(core.legacy._HS_FLOW.get("rx") or 0),
            "today_tx_text": core.fmt_bytes(core.legacy._HS_FLOW.get("tx") or 0),
            "error": self.errors.get("hotspot", ""),
        }

        return {
            "now": _now(),
            "hidden": self.hidden,
            "stale": {
                "light": _fmt_ago(self.light_ts),
                "heavy": _fmt_ago(self.heavy_ts),
                "hotspot": _fmt_ago(self.hotspot_ts),
                "auth": _fmt_ago(self.auth_ts),
                "procs": _fmt_ago(self.procs_ts),
            },
            "net": {
                "wired_up": bool(r.get("wired_up")),
                "wired_ip": r.get("wired_ip") or "",
                "wired_speed": int(r.get("wired_speed") or 0),
                "wlan_up": bool(r.get("wlan_up")),
                "wlan_ip": r.get("wlan_ip") or "",
                "inet_ms": r.get("inet_ms"),
                "gateway_ok": r.get("gateway_ok"),
                "gw_timeouts": int(r.get("gw_timeouts") or 0),
            },
            "wlan": {
                "connected": bool(w.get("connected")),
                "ssid": w.get("ssid") or "",
                "signal": w.get("signal") or "",
                "rate": w.get("rate") or "",
                "iface": w.get("iface") or "",
            },
            "heavy": {
                "routes": self.heavy.get("routes") or [],
                "ifaces": self.heavy.get("ifaces") or [],
                "taskState": self.task_state,
                "lastRun": self.heavy.get("lastRun") or "",
                "lastResult": self.task_result,
            },
            "hotspot": hotspot,
            "procs": {
                "ready": self.procs_ok,
                "count": len(procs),
                "list": procs,
                "error": self.errors.get("procs", ""),
            },
            "auth": {
                "known": bool(auth),
                "online": auth.get("online"),
                "userName": auth.get("userName") or "",
                "service": auth.get("service") or "",
                "userIp": auth.get("userIp") or "",
                "internet": auth.get("internet"),
                "checked": _fmt_ago(self.auth_ts),
                "error": self.errors.get("auth", ""),
            },
            "stability": stab,
            "health": health,
            "policy": self._policy(cfg),
            "config": cfg,
            "events": list(self.events)[-20:],
            "recent": self._recent_log_events(),
            "errors": dict(self.errors),
            "active_job": self._active_job.public() if self._active_job and self._active_job.state == "running" else None,
        }

    def snapshot(self) -> dict:
        with self.lock:
            return self._build_snapshot()

    def set_page(self, page: str) -> dict:
        self.page = (page or "overview").strip()
        return {"ok": True}

    def set_hidden(self, hidden: bool) -> dict:
        self.hidden = bool(hidden)
        return {"ok": True}

    def status_for_tray(self) -> str:
        with self.lock:
            if not self.light_ts:
                return "unknown"
            return "ok" if self.light.get("inet_ms") is not None else "bad"

    # ---------------- 任务入口
    def start_job(self, name: str, payload: dict | None = None) -> dict:
        with self._job_lock:
            if self._active_job and self._active_job.state == "running":
                return {"ok": False, "error": f"「{self._active_job.title}」还在进行，等它结束再点。"}
            job = Job(id=uuid.uuid4().hex[:8], name=name, title=self._job_title(name))
            self._jobs[job.id] = job
            self._active_job = job
            threading.Thread(target=self._run_job, args=(job, payload or {}), daemon=True).start()
            return {"ok": True, "id": job.id, "title": job.title}

    def job_status(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if not job:
            return {"ok": False, "error": "任务不存在"}
        return {"ok": True, **job.public()}

    def _job_title(self, name: str) -> str:
        return {
            "login": "立即登录",
            "self_heal": "一键修复",
            "restart_daemon": "重启守护",
            "start_daemon": "启动守护",
            "stop_daemon": "停止守护",
            "hotspot_on": "开热点",
            "hotspot_off": "关热点",
            "hotspot_check": "保畅体检",
            "hotspot_boost": "一键保畅",
            "set_policy": "修改网络策略",
            "set_mode": "修改网络模式",
            "save_settings": "保存设置",
            "wifi_scan": "扫描 WiFi",
            "wifi_connect": "连接 WiFi",
            "wifi_disconnect": "断开 WiFi",
            "diagnose": "一键体检",
            "ping_test": "稳定性压测",
            "flush_dns": "清 DNS 缓存",
            "restart_adapter": "重启网卡",
            "restore_metric": "还原跃点",
            "restore_powersave": "还原节能",
            "set_priority": "修改出口优先级",
            "disable_powersave": "关闭网卡节能",
            "set_task_enabled": "修改守护自启",
            "clean_dupes": "清理重复进程",
        }.get(name, name)

    def _run_job(self, job: Job, payload: dict) -> None:
        try:
            fn = getattr(self, f"_do_{job.name}", None)
            if not fn:
                job.fail(f"未知操作：{job.name}")
                return
            fn(job, payload)
        except Exception as e:
            job.fail(f"操作失败：{type(e).__name__}: {e}")
        finally:
            try:
                self._refresh_after_job(job)      # 内部只在对结果赋值时短暂加锁
            except Exception:
                pass
            with self._job_lock:
                if job.state != "running":
                    self._active_job = None

    def _refresh_after_job(self, job: Job) -> None:
        """动作结束后立刻刷新关键缓存，界面不用等下一轮轮询。"""
        try:
            if job.name in ("hotspot_on", "hotspot_off", "hotspot_boost", "hotspot_check"):
                hs = core.hotspot_status()
                if hs:
                    with self.lock:
                        self.hotspot, self.hotspot_ts = hs, _now()
                        self.errors["hotspot"] = ""
            if job.name in ("set_policy", "set_mode", "save_settings", "restart_daemon",
                            "start_daemon", "stop_daemon", "self_heal", "clean_dupes"):
                procs = core.count_daemon_procs() or []
                with self.lock:
                    self.procs = procs
                    self.procs_ok = True
                    self.procs_ts = _now()
                h = core.heavy_status()
                if h:
                    with self.lock:
                        self.heavy, self.heavy_ts = h, _now()
                        self.task_state = str(h.get("taskState") or "")
                        self.task_result = h.get("lastResult")
        except Exception:
            pass

    # ================================================================ 动作
    # ---- 守护
    def _do_start_daemon(self, job: Job, payload: dict) -> None:
        self._clear_stop_flag()
        if core.count_daemon_procs():
            job.done("守护已经在跑，不用重复启动")
            return
        job.say("正在启动计划任务…")
        core.start_daemon_task()
        time.sleep(3)
        n = len(core.count_daemon_procs())
        if n:
            with self.lock:
                self.procs, self.procs_ok, self.procs_ts = core.count_daemon_procs(), True, _now()
            job.done(f"守护已启动（{n} 个）")
        else:
            job.fail("守护没起来。看「日志」页，或到 Windows 任务计划程序里手动运行「校园网自动登录」。")

    def _do_stop_daemon(self, job: Job, payload: dict) -> None:
        job.say("正在停止计划任务和守护进程…")
        core.stop_daemon_task()
        n = core.kill_daemons()
        time.sleep(1)
        self._set_stop_flag()        # 明确记下「这是用户停的」，自愈不要抢回来
        with self.lock:
            self.procs, self.procs_ok, self.procs_ts = [], True, _now()
        job.done(f"已停止（结束 {n} 个进程）。断网后不会自动恢复，需要时再启动。")

    def _do_restart_daemon(self, job: Job, payload: dict) -> None:
        self._clear_stop_flag()
        job.say("正在重启守护（约 2~4 秒断线）…")
        res = core.restart_daemon()
        with self.lock:
            self.procs, self.procs_ok, self.procs_ts = core.count_daemon_procs(), True, _now()
        job.done(f"守护已重启，当前 {res}")

    def _set_stop_flag(self) -> None:
        try:
            self.stop_flag.write_text(f"{time.time():.0f}", encoding="utf-8")
        except Exception:
            pass

    def _clear_stop_flag(self) -> None:
        try:
            self.stop_flag.unlink()
        except Exception:
            pass

    def _do_clean_dupes(self, job: Job, payload: dict) -> None:
        procs = core.count_daemon_procs()
        if len(procs) <= 1:
            job.done("没有重复进程")
            return
        keep = min(procs, key=lambda x: x[2])[0]
        job.say(f"保留最早启动的 PID {keep}，结束其余 {len(procs) - 1} 个…")
        n = core.kill_daemons(exclude_pid=keep)
        time.sleep(1)
        job.done(f"已清理 {n} 个重复进程")

    # ---- 认证
    def _do_login(self, job: Job, payload: dict) -> None:
        job.say("正在检查并登录（已在线会直接返回）…")
        out = core.run_auto_login("--login", timeout=240)
        data = core.parse_json_from_output(out)
        if isinstance(data, dict):
            with self.lock:
                self.auth, self.auth_ts = data, _now()
            if data.get("online") is True:
                job.done(f"已在线：{data.get('userName') or ''} / {data.get('service') or ''}",
                         online=True)
                return
            if data.get("internet") is True:
                job.done("认证接口没查到在线记录，但外网是通的，网络可用", online=True)
                return
        job.fail("登录没成功。先看「日志」页最后几行；如果提示密码错误，去设置里改密码。\n" + (out or "")[-800:])

    def _do_self_heal(self, job: Job, payload: dict) -> None:
        steps = []
        job.say("检查守护进程…")
        procs = core.count_daemon_procs()
        if not procs:
            job.say("守护没在跑，正在拉起…")
            core.start_daemon_task()
            time.sleep(3)
            procs = core.count_daemon_procs()
            steps.append("守护进程没在跑 → 已自动启动" if procs else "守护启动失败")
        else:
            steps.append(f"守护进程正常（{len(procs)} 个）")

        if procs and core.tcp_ping_ms() is None:
            job.say("守护在，但外网不通；可能在退避，重启一次直接回到 3 秒一轮…")
            core.restart_daemon()
            time.sleep(2)
            steps.append("守护在退避 → 已重启")

        job.say("执行登录校验…")
        out = core.run_auto_login("--login", timeout=240)
        data = core.parse_json_from_output(out)
        if isinstance(data, dict):
            with self.lock:
                self.auth, self.auth_ts = data, _now()
            if data.get("online") is True:
                ms = core.tcp_ping_ms()
                steps.append(f"认证状态：已在线（{data.get('userName') or ''} / {data.get('service') or ''}）"
                             + (f"，外网 {ms:.0f} ms 正常" if ms else "，外网暂时不通"))
            elif data.get("internet") is True:
                steps.append("认证接口没查到在线记录，但外网是通的 → 网络可用")
            else:
                steps.append("认证与外网均未通过，需要看诊断报告")
        else:
            steps.append("登录脚本没有输出（可能超时）")

        ms = core.tcp_ping_ms()
        if ms:
            steps.append("结论：网络正常")
            job.done("一键修复完成：网络正常", report="\n".join(steps))
        else:
            steps.append("结论：外网仍不通 → 去「网络 → 诊断」看是哪一段")
            job.fail("一键修复完成，但外网仍不通", report="\n".join(steps))

    # ---- 热点
    def _do_hotspot_on(self, job: Job, payload: dict) -> None:
        cur = self.hotspot or {}
        if cur.get("state") == "On":
            job.done("热点本来就是开的")
            return
        w = self.wlan or {}
        if w.get("connected") and w.get("ssid"):
            job.say(f"注意：开热点会占用无线网卡，当前 WiFi「{w['ssid']}」会断开。")
        job.say("正在调用 Windows 移动热点接口（通常 2~5 秒）…")
        res = core.ps(core.hotspot_set_script(True), timeout=60)
        job.say(res or "脚本无输出")
        hs = core.hotspot_status()
        with self.lock:
            if hs:
                self.hotspot, self.hotspot_ts = hs, _now()
                self.errors["hotspot"] = ""
        if hs.get("state") == "On":
            job.done(f"热点已开：{hs.get('ssid') or ''}（{hs.get('band') or ''}）",
                     state="On", ssid=hs.get("ssid") or "")
        else:
            err = (hs or {}).get("err") or ""
            job.fail("热点没开起来。" + (f"系统返回：{err}" if err else "可能被安全软件拦了，或无线网卡正忙。")
                     + " 可以点「打开系统热点设置」手动开一次。", state="Off")

    def _do_hotspot_off(self, job: Job, payload: dict) -> None:
        if (self.hotspot or {}).get("state") != "On":
            job.done("热点本来就是关的")
            return
        job.say("正在关闭热点…")
        core.ps(core.hotspot_set_script(False), timeout=60)
        hs = core.hotspot_status()
        with self.lock:
            if hs:
                self.hotspot, self.hotspot_ts = hs, _now()
                self.errors["hotspot"] = ""
        if hs.get("state") == "Off":
            job.done("热点已关", state="Off")
        else:
            job.fail("热点没关掉，去系统设置里关一次。", state=hs.get("state") or "")

    def _do_hotspot_check(self, job: Job, payload: dict) -> None:
        hs = self.hotspot or {}
        if hs.get("state") != "On":
            job.fail("热点还没开，先打开热点再体检。")
            return
        lines = []
        devs = hs.get("devices") or []
        target = ""
        if devs:
            target = devs[0].get("ip") or ""
        job.say(f"正在 ping 平板（{target or '无设备'}）和外网各 10 包，约 12 秒…")
        results = {}

        def shot(key, host):
            if not host:
                return
            results[key] = core.run([str(core.PING), host, "-n", "10", "-l", "32", "-w", "1500"], timeout=30)

        ts = [threading.Thread(target=shot, args=("dev", target), daemon=True),
              threading.Thread(target=shot, args=("net", "223.5.5.5"), daemon=True)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

        qd = core.link_quality(core.ping_rtts(results.get("dev", "")), 10)
        qn = core.link_quality(core.ping_rtts(results.get("net", "")), 10)

        lines.append(f"频段：{hs.get('band') or '—'}")
        lines.append(f"共享出口：{hs.get('src') or '—'}")
        lines.append(f"已连设备：{len(devs)} 台")
        lines.append(f"网卡省电：{'已关' if hs.get('ps_mode') in ('0', 0, '', None) else '没关（' + str(hs.get('ps_mode')) + '）'}")
        lines.append(f"热点保护：{'已开' if self.config().get('wifi_freeze') else '没开'}")
        if target:
            if qd["got"]:
                lines.append(f"平板 → 本机：丢 {qd['loss']}/10 · 平均 {qd['avg']:.0f} ms · 抖动 ±{qd['jitter']:.0f} ms")
            else:
                lines.append("平板 → 本机：10 包全丢（平板可能休眠了，或离得太远）")
        if qn["got"]:
            lines.append(f"本机 → 外网：丢 {qn['loss']}/10 · 平均 {qn['avg']:.0f} ms · 抖动 ±{qn['jitter']:.0f} ms")
        else:
            lines.append("本机 → 外网：10 包全丢（电脑自己的出口就有问题）")

        bad = []
        if hs.get("band") == "TwoPointFourGigahertz":
            bad.append("频段改 5GHz")
        if hs.get("src") and "以太网" not in (hs.get("src") or ""):
            bad.append("改有线共享")
        if not self.config().get("wifi_freeze"):
            bad.append("开热点保护")
        if hs.get("ps_mode") not in ("0", 0, "", None):
            bad.append("关网卡节能")
        verdict = ("先改这几项：" + "、".join(bad)) if bad else "热点配置没问题；平板还卡就查平板自身或离远/隔墙。"
        lines.append("结论：" + verdict)
        job.done("体检完成", report="\n".join(lines))

    def _do_hotspot_boost(self, job: Job, payload: dict) -> None:
        hs = self.hotspot or {}
        if hs.get("state") != "On":
            job.fail("热点还没开，先打开热点。")
            return
        cfg = self.config()
        need_freeze = not cfg.get("wifi_freeze")
        need_ps = hs.get("ps_mode") not in ("0", 0, "", None)
        if not need_freeze and not need_ps:
            job.done("已经是保畅配置：热点保护已开、无线省电已关。")
            return
        job.say("先保存当前节能设置，保证能还原…")
        core.snapshot_powersave()
        lines = []
        if need_ps:
            job.say("正在关闭无线网卡 MIMO 省电（会弹一次管理员确认）…")
            res = core.ps_admin(
                "$ErrorActionPreference='Continue'\n"
                "try { Set-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword "
                "'MIMOPowerSaveMode' -RegistryValue 0 -ErrorAction Stop; "
                "$out='无线 MIMO 省电已关闭' } catch { $out='省电设置失败: ' + $_.Exception.Message }\n"
                "$out")
            lines.append(res or "省电设置无输出")
        if need_freeze:
            job.say("正在开启热点保护，并重启后台让它生效…")
            core.backup_config()
            core.ini_write([("portal", "wifi_freeze", "1")])
            core.restart_daemon()
            lines.append("热点保护已开，后台已重启")
        job.done("保畅已应用：" + "；".join(x for x in lines if x), report="\n".join(lines))

    # ---- 策略
    def _do_set_policy(self, job: Job, payload: dict) -> None:
        cfg = self.config()
        prev_dual = bool(cfg.get("dual_link"))
        auto = bool(payload.get("wifi_auto", cfg.get("wifi_auto")))
        freeze = bool(payload.get("wifi_freeze", cfg.get("wifi_freeze")))
        respect = bool(payload.get("wifi_respect_manual", cfg.get("wifi_respect_manual", True)))
        dual = bool(payload.get("dual", cfg.get("dual_link")))
        if freeze:
            auto, dual = False, False
        if dual:
            # 双通道：WiFi 必须自动连、不能冻结；为了让守护能强制连校园网，
            # 必须临时关掉「尊重手动」——否则你连过别的 WiFi 它就不去连校园网了。
            auto, freeze, respect = True, False, False
        elif prev_dual:
            # 离开双通道，把「尊重手动」还回去，别让这次切换悄悄改掉你的习惯
            respect = True
        changed = (auto != cfg.get("wifi_auto") or freeze != cfg.get("wifi_freeze")
                   or respect != cfg.get("wifi_respect_manual") or dual != prev_dual)
        if not changed:
            job.done("策略没有变化")
            return
        job.say("保存配置（先自动备份）…")
        core.backup_config()
        core.ini_write([
            ("portal", "wifi_auto", "1" if auto else "0"),
            ("portal", "wifi_freeze", "1" if freeze else "0"),
            ("portal", "wifi_respect_manual", "1" if respect else "0"),
            ("portal", "dual_link", "1" if dual else "0"),
        ])
        with self.lock:
            self._cfg_at = 0
        job.say("重启守护让新策略生效（约 2~4 秒）…")
        core.restart_daemon()
        label = ("双通道" if dual else
                 ("热点保护" if freeze else ("有线断了自动连校园 WiFi" if auto else "只走有线")))
        job.done(f"已切换：{label}")

    # 兼容旧入口
    def _do_set_mode(self, job: Job, payload: dict) -> None:
        mode = payload.get("mode") or "smart"
        if mode == "hotspot":
            self._do_set_policy(job, {"wifi_freeze": True})
        elif mode == "auto":
            self._do_set_policy(job, {"wifi_auto": True})
        else:
            self._do_set_policy(job, {"wifi_freeze": False, "wifi_auto": False})

    # ---- 设置
    def _do_save_settings(self, job: Job, payload: dict) -> None:
        cfg = self.config()
        uid = str(payload.get("user_id", cfg.get("user_id")) or "").strip()
        if not uid:
            job.fail("学号不能为空")
            return
        pwd = str(payload.get("password", "") or "").strip()
        if pwd:
            try:
                stored = core.encrypt_password(pwd)
                job.say("密码已用 Windows DPAPI 加密，只能在本机当前用户下解开。")
            except Exception as e:
                job.fail(f"密码加密失败：{e}")
                return
        else:
            stored = core.get_cfg("auth", "password", "")
            if not stored:
                job.fail("密码不能为空。第一次设置要填一次密码。")
                return
        svc = str(payload.get("service", cfg.get("service")) or "default")
        if svc not in ("default", "ctc", "cmcc", "unicom"):
            svc = "default"
        try:
            interval = max(10, min(3600, int(payload.get("check_interval", cfg.get("check_interval", 60)))))
            sticky = max(0, min(600, int(payload.get("wired_sticky_seconds", cfg.get("wired_sticky_seconds", 120)))))
            keep = max(1, min(365, int(payload.get("keep_days", cfg.get("keep_days", 14)))))
        except Exception:
            job.fail("数字项格式不对")
            return
        auto = bool(payload.get("wifi_auto", cfg.get("wifi_auto")))
        freeze = bool(payload.get("wifi_freeze", cfg.get("wifi_freeze")))
        respect = bool(payload.get("wifi_respect_manual", cfg.get("wifi_respect_manual", True)))
        if freeze:
            auto = False
        restart = bool(payload.get("restart", False))

        job.say("保存前先备份当前 config.ini…")
        name = core.backup_config()
        if name:
            job.say(f"备份：{name}")
        core.ini_write([
            ("auth", "user_id", uid),
            ("auth", "password", stored),
            ("auth", "service", svc),
            ("portal", "wifi_auto", "1" if auto else "0"),
            ("portal", "wifi_freeze", "1" if freeze else "0"),
            ("portal", "wifi_respect_manual", "1" if respect else "0"),
            ("behavior", "check_interval", str(interval)),
            ("behavior", "wired_sticky_seconds", str(sticky)),
            ("logging", "keep_days", str(keep)),
        ])
        with self.lock:
            self._cfg_at = 0
        if restart:
            job.say("重启守护让新设置生效…")
            core.restart_daemon()
            job.done("设置已保存，守护已重启")
        else:
            job.done("设置已保存（守护仍是旧配置，点「重启守护」后才生效）")

    # ---- WiFi
    def _do_wifi_scan(self, job: Job, payload: dict) -> None:
        job.say("正在扫描附近 WiFi…")
        out = core.decode_console(core.run_cmd_bytes([str(core.NETSH), "wlan", "show", "networks"]))
        ssids = []
        for s in re.findall(r"SSID \d+ : (.+)", out):
            s = s.strip()
            if s and s not in ssids:
                ssids.append(s)
        job.done(f"扫到 {len(ssids)} 个 WiFi", ssids=ssids)

    def _do_wifi_connect(self, job: Job, payload: dict) -> None:
        ssid = str(payload.get("ssid", "") or "").strip()
        if not ssid:
            job.fail("没有选择 WiFi")
            return
        job.say(f"正在连接「{ssid}」…（如果没连过，需要先在 Windows 设置里输一次密码）")
        core.run_cmd_bytes([str(core.NETSH), "wlan", "connect", f"name={ssid}", f"ssid={ssid}"])
        for _ in range(15):
            time.sleep(1)
            d = core.wlan_detail()
            if d.get("connected") and d.get("ssid") == ssid:
                with self.lock:
                    self.wlan, self.wlan_ts = d, _now()
                job.done(f"已连接「{ssid}」")
                return
        job.fail(f"15 秒内没连上「{ssid}」：可能密码不对、信号弱，或这个 WiFi 没保存过。"
                 " 到 Windows 的 WiFi 设置里连一次，再回来点。")

    def _do_wifi_disconnect(self, job: Job, payload: dict) -> None:
        job.say("正在断开 WiFi…")
        core.run_cmd_bytes([str(core.NETSH), "wlan", "disconnect"])
        time.sleep(1)
        with self.lock:
            self.wlan = core.wlan_detail()
            self.wlan_ts = _now()
        job.done("WiFi 已断开")

    # ---- 诊断
    def _do_diagnose(self, job: Job, payload: dict) -> None:
        job.say("正在体检（约 10 秒）…")
        out = core.ps(r"""
$e = Get-NetAdapter -Name '以太网' -ErrorAction SilentlyContinue
$w = Get-NetAdapter -Name 'WLAN' -ErrorAction SilentlyContinue
"有线: {0}  {1}" -f $e.Status, $e.LinkSpeed
"无线: {0}  {1}" -f $w.Status, $w.LinkSpeed
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } | ForEach-Object { "IP: {0} = {1}" -f $_.InterfaceAlias,$_.IPAddress }
Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -in @('以太网','WLAN') } | ForEach-Object { "DNS: {0} = {1}" -f $_.InterfaceAlias, ($_.ServerAddresses -join ',') }
""", timeout=25)
        lines = [out]
        ms = core.tcp_ping_ms()
        lines.append(f"外网连通：{'%.0f ms' % ms if ms else '不通'}")
        try:
            import psutil
            spd = int(psutil.net_if_stats().get("以太网").speed or 0)
        except Exception:
            spd = 0
        if spd:
            tip = ("（百兆跑满也就 11 MB/s；多半是网线只有 4 芯或学校端口限速，不是网卡问题）"
                   if spd <= 100 else "")
            lines.append(f"有线协商速率：{spd} Mbps{tip}")
        eth_ip = (self.light or {}).get("wired_ip") or ""
        if eth_ip:
            out2 = core.run([str(core.PING), "223.5.5.5", "-n", "4", "-w", "2000", "-S", eth_ip], timeout=25)
            ok = out2.count("TTL=") >= 2
            lines.append("有线直连外网：" + ("可以" if ok else "不行（多半没认证或链路问题）"))
        else:
            lines.append("有线直连外网：网线没插好或网口没起来")
        lines.append(core.ps(r"""
$c = (Get-WinEvent -LogName System -MaxEvents 300 -ErrorAction SilentlyContinue |
  Where-Object { $_.TimeCreated -gt (Get-Date).AddHours(-2) -and $_.LevelDisplayName -eq '错误' } | Measure-Object).Count
"近 2 小时系统错误事件: $c 条"
""", timeout=25))
        job.done("体检完成", report="\n".join(str(x) for x in lines))

    def _do_ping_test(self, job: Job, payload: dict) -> None:
        host = core.get_cfg("portal", "host", "")
        m = re.match(r"https?://([^/:]+)", host)
        if not m:
            job.done("config.ini 里还没填认证网关地址，没法压测", error=True)
            return
        gw = m.group(1)
        job.say(f"正在压测：认证网关 {gw} 和外网 223.5.5.5 各 30 包，约 30 秒…")
        res = {}

        def shot(target):
            res[target] = core.run([str(core.PING), target, "-n", "30", "-l", "32", "-w", "2000"],
                                   timeout=90)

        ts = [threading.Thread(target=shot, args=(t,), daemon=True) for t in (gw, "223.5.5.5")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        qgw = core.link_quality(core.ping_rtts(res.get(gw, "")), 30)
        qnet = core.link_quality(core.ping_rtts(res.get("223.5.5.5", "")), 30)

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
        job.done("压测完成", report="\n".join(lines))

    def _do_flush_dns(self, job: Job, payload: dict) -> None:
        job.say("正在清 DNS 缓存（会弹一次管理员确认）…")
        res = core.ps_admin("ipconfig /flushdns | Out-Null; Write-Output 'DNS 缓存已清空'")
        job.done(res or "DNS 缓存已清空")

    def _do_restart_adapter(self, job: Job, payload: dict) -> None:
        name = payload.get("name") or "WLAN"
        job.say(f"正在重启 {name}（会弹一次管理员确认）…")
        res = core.ps_admin(f"Restart-NetAdapter -Name '{name}' -Confirm:$false; "
                            f"Start-Sleep 3; (Get-NetAdapter -Name '{name}').Status")
        job.done(f"{name} 已重启：{res}")

    def _do_set_task_enabled(self, job: Job, payload: dict) -> None:
        enable = bool(payload.get("enable"))
        if enable:
            self._clear_stop_flag()
        else:
            self._set_stop_flag()
        word = "Enable-ScheduledTask" if enable else "Disable-ScheduledTask"
        job.say("正在修改守护的开机自启（会弹一次管理员确认）…")
        res = core.ps_admin(f"{word} -TaskName '{core.TASK_NAME}' | Out-Null; "
                            f"$t = Get-ScheduledTask -TaskName '{core.TASK_NAME}'; "
                            f"Write-Output ('开机自启: ' + $t.State)")
        job.done(res or ("已开启" if enable else "已关闭"))

    def _do_disable_powersave(self, job: Job, payload: dict) -> None:
        job.say("正在关闭网卡节能（会弹一次管理员确认）…")
        core.snapshot_powersave()
        res = core.ps_admin(r"""
$ErrorActionPreference='Continue'
$out = @()
try { Set-NetAdapterAdvancedProperty -Name 'WLAN' -RegistryKeyword 'MIMOPowerSaveMode' -RegistryValue 0 -ErrorAction Stop; $out += '无线 MIMO 省电已关闭' } catch { $out += '无线省电设置失败: ' + $_.Exception.Message }
try { Set-NetAdapterAdvancedProperty -Name '以太网' -RegistryKeyword 'EnableGreenEthernet' -RegistryValue 0 -ErrorAction Stop; $out += '有线环保节能已关闭' } catch { $out += '有线节能设置失败: ' + $_.Exception.Message }
try { Set-NetAdapterAdvancedProperty -Name '以太网' -RegistryKeyword 'PowerSavingMode' -RegistryValue 0 -ErrorAction Stop; $out += '有线省电模式已关闭' } catch {}
$out -join "`n"
""")
        job.done("节能设置完成", report=res)

    def _do_restore_metric(self, job: Job, payload: dict) -> None:
        f = APP_DIR / "metric_backup.json"
        if not f.exists():
            job.fail("没有跃点备份——说明还没改过跃点，或已经是原始状态。")
            return
        data = _load_json(f, {})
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
        lines.append('$out -join "`n"')
        job.say("正在还原跃点（会弹一次管理员确认）…")
        res = core.ps_admin("\n".join(lines))
        job.done("跃点已还原", report=res)

    def _do_restore_powersave(self, job: Job, payload: dict) -> None:
        f = APP_DIR / "powersave_backup.json"
        if not f.exists():
            job.fail("没有节能备份——说明还没改过节能，无需还原。")
            return
        data = _load_json(f, {})
        lines = ["$ErrorActionPreference='Continue'", "$out = @()"]
        for it in data.get("items", []):
            iface, kw, val = it["iface"], it["kw"], it["val"]
            lines.append(
                f"try {{ Set-NetAdapterAdvancedProperty -Name '{iface}' -RegistryKeyword '{kw}' "
                f"-RegistryValue {val} -ErrorAction Stop; $out += '{iface}.{kw} 已还原为 {val}' }} "
                f"catch {{ $out += '{iface}.{kw} 还原失败: ' + $_.Exception.Message }}")
        lines.append('$out -join "`n"')
        job.say("正在还原节能设置（会弹一次管理员确认）…")
        res = core.ps_admin("\n".join(lines))
        job.done("节能设置已还原", report=res)

    def _do_set_priority(self, job: Job, payload: dict) -> None:
        mode = payload.get("mode") or "eth"
        ip = (self.light or {}).get("wired_ip") or ""
        ok = False
        if ip:
            out = core.run([str(core.PING), "223.5.5.5", "-n", "4", "-w", "2000", "-S", ip], timeout=25)
            ok = out.count("TTL=") >= 2
        if mode == "eth" and not ok:
            job.fail("有线链路验证失败，没有切换。先确认网线插好、能通过认证。")
            return
        core.snapshot_metrics()
        if mode == "wifi":
            script = ("Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 40\n"
                      "Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 120\n"
                      "Write-Output '已设为无线优先'")
        else:
            script = ("Set-NetIPInterface -InterfaceAlias '以太网' -AddressFamily IPv4 -InterfaceMetric 5\n"
                      "Set-NetIPInterface -InterfaceAlias 'WLAN' -AddressFamily IPv4 -InterfaceMetric 60\n"
                      "Write-Output '已设为有线优先'")
        job.say("正在修改跃点（会弹一次管理员确认）…")
        res = core.ps_admin(script)
        job.done("切换完成", report=res)
