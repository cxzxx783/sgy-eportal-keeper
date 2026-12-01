/* 校园网控制台 v4 — 前端逻辑
   原则：界面只读 snapshot；所有点击走 job；成功/失败以系统实际状态为准。 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const PAGE_META = {
  overview: ['总览', '一眼看清现在走哪条网、通不通'],
  network: ['网络', '只改你点的那一项，不做“聪明”的自动跳转'],
  hotspot: ['热点', '给平板开热点，顺便看清频段、出口和流量'],
  settings: ['设置', '账号、守护参数与网络策略'],
  logs: ['日志', '后台每一步都写在这里'],
};

const state = {
  snap: null,
  page: 'overview',
  polling: false,
  failCount: 0,
  lastSnapAt: 0,
  lastEventId: 0,
  spark: [],
  job: null,
  jobTimer: null,
  settingsLoaded: false,
  settingsDirty: false,
  logDatesLoaded: false,
  currentLog: '',
  theme: localStorage.getItem('campus_theme') || 'dark',
  trayAutoLoaded: false,
};

const api = () => (window.pywebview && window.pywebview.api ? window.pywebview.api : null);

let _logging = false;
function jsLog(msg) {
  if (_logging) return;
  _logging = true;
  try {
    const a = api();
    if (a && a.js_log) a.js_log(String(msg).slice(0, 2500));
  } catch (e) { /* ignore */ }
  finally { _logging = false; }
}
window.addEventListener('error', (e) => {
  jsLog(`ERROR ${e.message} @ ${e.filename}:${e.lineno}:${e.colno}`);
});
window.addEventListener('unhandledrejection', (e) => {
  const r = e.reason;
  jsLog(`REJECT ${r && (r.stack || r.message) || r}`);
});

/* ---------------- 工具 ---------------- */
function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function txt(id, v) {
  const el = document.getElementById(id);
  if (el && el.textContent !== String(v)) el.textContent = v;
}
function html(id, v) {
  const el = document.getElementById(id);
  if (el) el.innerHTML = v;
}
function setClass(id, ...names) {
  const el = document.getElementById(id);
  if (!el) return;
  el.classList.remove('ok', 'warn', 'bad', 'accent', 'loading');
  names.filter(Boolean).forEach(n => el.classList.add(n));
}
function pct(v, digits = 0) {
  return (v == null || Number.isNaN(v)) ? '—' : `${Number(v).toFixed(digits)}%`;
}
function msText(v) {
  if (v == null) return '不通';
  const n = Number(v);
  if (n < 10) return `${n.toFixed(1)} ms`;
  return `${Math.round(n)} ms`;
}
function secText(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  if (sec < 60) return `${sec} 秒`;
  if (sec < 3600) return `${Math.floor(sec / 60)} 分钟`;
  return `${Math.floor(sec / 3600)} 小时 ${Math.floor((sec % 3600) / 60)} 分`;
}
function jobRunning(...names) {
  return !!(state.job && state.job.state === 'running' && names.includes(state.job.name));
}
function toast(message, level = 'info', title = '') {  const box = $('#toasts');
  const el = document.createElement('div');
  el.className = `toast ${level}`;
  el.innerHTML = `${title ? `<div class="tt">${esc(title)}</div>` : ''}${esc(message)}`;
  box.appendChild(el);
  while (box.children.length > 4) box.removeChild(box.firstChild);
  setTimeout(() => {
    el.style.transition = 'opacity .25s, transform .25s';
    el.style.opacity = '0';
    el.style.transform = 'translateY(6px)';
    setTimeout(() => el.remove(), 260);
  }, level === 'bad' ? 6000 : 4200);
}

/* ---------------- 主题 / 页面 ---------------- */
function applyTheme(theme, persist = true) {
  state.theme = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = state.theme;
  localStorage.setItem('campus_theme', state.theme);
  const use = document.querySelector('#themeBtn use');
  if (use) use.setAttribute('href', state.theme === 'dark' ? '#i-moon' : '#i-sun');
  const sel = $('#fTheme');
  if (sel) sel.value = state.theme;
  if (persist && api()) api().save_theme(state.theme);
}

function showPage(page) {
  if (!PAGE_META[page]) page = 'overview';
  state.page = page;
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.page === page));
  $$('.page').forEach(p => p.classList.toggle('active', p.id === `page-${page}`));
  txt('pageTitle', PAGE_META[page][0]);
  txt('pageSub', PAGE_META[page][1]);
  if (api()) api().set_page(page);
  if (page === 'logs') loadLogDates().then(() => loadLog());
  if (page === 'settings') refreshAutostart();
  document.getElementById('content').scrollTop = 0;
}

/* ---------------- 轮询 ---------------- */
async function poll() {
  if (state.polling) return;
  const a = api();
  if (!a) return;
  state.polling = true;
  try {
    const s = await a.snapshot();
    state.failCount = 0;
    state.lastSnapAt = Date.now();
    applySnapshot(s);
  } catch (e) {
    state.failCount += 1;
    jsLog(`poll failed (${state.failCount}): ${e && (e.stack || e.message) || e}`);
    if (state.failCount === 3) toast('后台没有响应，界面数据可能不是最新的。', 'warn', '连接中断');
    setRail('bad', '后台未响应', '稍后自动重试');
  } finally {
    state.polling = false;
  }
}

function applySnapshot(s) {
  const first = !state.snap;
  state.snap = s;
  if (first) {
    // 第一次不弹历史事件
    const evs = s.events || [];
    state.lastEventId = evs.length ? evs[evs.length - 1].id : 0;
    if (s.config && s.config.theme && !localStorage.getItem('campus_theme')) {
      applyTheme(s.config.theme, false);
    }
  }
  renderChrome(s);
  try {
    renderOverview(s);
    renderNetwork(s);
    renderHotspot(s);
    if (state.page === 'settings') fillSettings(s, first);
    handleEvents(s);
    updateJobFromSnapshot(s);
  } catch (e) {
    jsLog(`render failed: ${e && (e.stack || e.message) || e}`);
    throw e;
  }
}

function renderChrome(s) {
  const h = s.health || {};
  const level = h.level === 'ok' ? 'ok' : h.level === 'bad' ? 'bad' : h.level === 'warn' ? 'warn' : '';
  const n = s.procs?.count ?? 0;
  setRail(level, s.procs?.ready ? (n ? `守护 ${n} 个` : '守护未运行') : '守护检测中',
    s.net?.inet_ms == null ? '外网不通' : `延迟 ${Math.round(s.net.inet_ms)} ms`);
  txt('railSub', s.policy ? s.policy.label : '—');
  const age = Math.max(0, Math.round((Date.now() - state.lastSnapAt) / 1000));
  txt('updated', `更新于 ${age < 2 ? '刚刚' : age + ' 秒前'}`);
  if (s.errors?.heavy) $('#updated').title = s.errors.heavy;
}

function setRail(level, line, sub) {
  const dot = $('#railDot');
  dot.className = 'status-dot' + (level ? ' ' + level : '');
  txt('railDaemon', line);
  txt('railSub', sub);
}

/* ---------------- 总览 ---------------- */
function renderOverview(s) {
  const h = s.health || {};
  const n = s.net || {};
  const auth = s.auth || {};
  const level = h.level === 'ok' ? 'ok' : h.level === 'bad' ? 'bad' : h.level === 'warn' ? 'warn' : '';
  $('#orb').className = 'orb ' + level;
  txt('heroTitle', h.title || '检测中…');
  txt('heroSub', h.sub || '正在读取网卡状态');
  txt('heroHint', h.hint || '');

  const chips = [];
  if (n.wired_up) chips.push(`<span class="chip ok">有线 ${esc(n.wired_ip || '')}</span>`);
  if (n.wlan_up) chips.push(`<span class="chip accent">WiFi ${esc(s.wlan?.ssid || '已连接')}</span>`);
  if (auth.known) {
    if (auth.online) chips.push(`<span class="chip ok">已认证 · ${esc(auth.service || '')}</span>`);
    else if (auth.online === false) chips.push(`<span class="chip warn">未认证</span>`);
  } else {
    chips.push(`<span class="chip">认证查询中</span>`);
  }
  if (s.hotspot?.on) chips.push(`<span class="chip accent">热点 ${esc(s.hotspot.ssid || '已开')}</span>`);
  if (s.policy?.wifi_freeze) chips.push(`<span class="chip ok">热点保护</span>`);
  html('heroChips', chips.join(''));

  // 延迟
  const ms = n.inet_ms;
  const latVal = $('#latVal');
  txt('latVal', ms == null ? '不通' : Math.round(ms));
  latVal.style.color = ms == null ? 'var(--bad)' : ms < 50 ? 'var(--ok)' : ms < 120 ? 'var(--warn)' : 'var(--bad)';
  txt('latTag', ms == null ? '断' : ms < 50 ? '优' : ms < 120 ? '良' : '差');
  txt('latSub', ms == null ? '连不上 223.5.5.5:53' : 'TCP 握手 · 223.5.5.5:53');
  if (typeof ms === 'number') {
    state.spark.push(ms);
    if (state.spark.length > 60) state.spark = state.spark.slice(-60);
  }
  drawSpark();

  // 在线率
  const st = s.stability || {};
  if (st.samples >= 8 && st.online_rate != null) {
    txt('onlineRate', pct(st.online_rate));
    txt('onlineSub', `抖动 ±${Math.round(st.jitter || 0)} ms · 今日断 ${st.today_count || 0} 次`);
    $('#onlineRate').style.color = st.online_rate >= 99 ? 'var(--ok)' : st.online_rate >= 95 ? 'var(--warn)' : 'var(--bad)';
  } else {
    txt('onlineRate', '采样中');
    txt('onlineSub', `${st.samples || 0}/8 个样本`);
    $('#onlineRate').style.color = '';
  }

  // 守护
  const p = s.procs || {};
  if (!p.ready) {
    txt('daemonVal', '检测中'); txt('daemonSub', '正在确认进程'); $('#daemonVal').style.color = 'var(--muted)';
  } else if (!p.count) {
    txt('daemonVal', '未运行'); txt('daemonSub', '点「一键修复」拉起'); $('#daemonVal').style.color = 'var(--bad)';
  } else if (p.count > 1) {
    txt('daemonVal', `${p.count} 个 · 重复`); txt('daemonSub', '点「一键修复」清理'); $('#daemonVal').style.color = 'var(--bad)';
  } else {
    txt('daemonVal', '1 个 · 正常');
    const task = s.heavy?.taskState || '';
    txt('daemonSub', `自启${task && task !== 'Disabled' ? '开' : task ? '关' : '—'} · PID ${p.list?.[0]?.pid || '—'}`);
    $('#daemonVal').style.color = 'var(--ok)';
  }

  // 网关
  txt('gwVal', n.gateway_ok ? '可达' : n.gateway_ok === false ? '不可达' : '—');
  $('#gwVal').style.color = n.gateway_ok ? 'var(--ok)' : n.gateway_ok === false ? 'var(--bad)' : 'var(--muted)';
  txt('gwSub', n.gw_timeouts ? `今天超时 ${n.gw_timeouts} 次` : '192.168.8.1');

  // 状态拆解：六行证据 + 下方一句人话解释
  const wl = s.wlan || {};
  const p2 = s.procs || {};
  const evRows = [];
  const addEv = (k, v, sub, tone, label) => evRows.push({ k, v, sub, tone, label });
  addEv('有线链路', n.wired_up ? `已连接 ${n.wired_ip || ''}` : '未连接',
    n.wired_up && n.wired_speed ? `${n.wired_speed} Mbps` : '',
    n.wired_up ? 'ok' : '', n.wired_up ? '在线' : '断开');
  addEv('无线链路', wl.connected ? `${wl.ssid || '已连接'} ${n.wlan_ip || ''}` : '未连接',
    wl.connected && wl.signal ? `信号 ${wl.signal}` : '',
    wl.connected ? 'accent' : '', wl.connected ? '已连' : '空闲');
  addEv('校园认证', auth.online === true ? `${auth.userName || '—'} · ${auth.service || '—'}`
      : auth.online === false ? '未认证' : auth.known ? '查询中' : '尚未查询',
    auth.checked ? `刚查过 ${auth.checked}` : '',
    auth.online === true ? 'ok' : auth.online === false ? 'warn' : '', auth.online === true ? '在线' : auth.online === false ? '掉线' : '待定');
  addEv('外网探测', ms == null ? '不通' : `${Math.round(ms)} ms`,
    '223.5.5.5:53', ms == null ? 'bad' : ms < 50 ? 'ok' : ms < 120 ? 'warn' : 'bad',
    ms == null ? '断' : ms < 50 ? '优' : ms < 120 ? '良' : '差');
  addEv('网关探测', n.gateway_ok ? '可达' : n.gateway_ok === false ? '不可达' : '—',
    n.gw_timeouts ? `今日超时 ${n.gw_timeouts} 次` : '192.168.8.1',
    n.gateway_ok ? 'ok' : n.gateway_ok === false ? 'bad' : '', n.gateway_ok ? '正常' : n.gateway_ok === false ? '异常' : '待查');
  addEv('后台守护', p2.count ? `${p2.count} 个进程` : p2.ready ? '未运行' : '检测中',
    p2.count && p2.list?.[0]?.epoch ? `PID ${p2.list[0].pid} · 已运行 ${secText((Date.now() / 1000) - p2.list[0].epoch)}` : '断网后没人管',
    p2.count === 1 ? 'ok' : p2.count > 1 ? 'bad' : p2.ready ? 'bad' : '', p2.count === 1 ? '正常' : p2.count > 1 ? '重复' : p2.ready ? '停了' : '—');
  html('evidence', evRows.map(r =>
    `<div class="ev"><span class="ev-k">${r.k}</span><span class="ev-v">${esc(r.v)}${r.sub ? `<em>${esc(r.sub)}</em>` : ''}</span>${r.tone ? `<span class="pill ${r.tone}">${r.label}</span>` : ''}</div>`
  ).join(''));

  // 解释：只留前两条，多了就省略，避免把卡片撑爆
  const reasons = (h.reasons || []).slice(0, 2).map(r => {
    let cls = '';
    if (/失败|未运行|重复|断|超时|问题/.test(r)) cls = 'warn';
    if (/没在跑|都不通|坏了/.test(r)) cls = 'bad';
    if (/正常|在线|已认证/.test(r)) cls = 'ok';
    return `<li class="${cls}">${esc(r)}</li>`;
  });
  html('reasons', reasons.join('') || '<li>没有发现异常。后台每 60 秒检查一次，掉线会自己重连。</li>');
  txt('reasonsAt', `网络状态 ${s.stale?.light || '—'}`);

  // 时间线
  const recent = (s.recent && s.recent.length) ? s.recent : (s.events || []).slice(-8).map(e => ({
    time: new Date(e.ts * 1000).toTimeString().slice(0, 5), text: e.text, level: e.level === 'ok' ? 'ok' : e.level === 'warn' ? 'warn' : '',
  }));
  html('timeline', recent.length ? recent.map(r =>
    `<li><time>${esc(r.time)}</time><span class="${r.level === 'ok' ? 't-ok' : r.level === 'warn' ? 't-warn' : ''}">${esc(r.text)}</span></li>`
  ).join('') : '<li class="muted">今天还没有值得记的事。</li>');

  // 底栏
  const pid = p.list?.[0]?.pid;
  const up = p.list?.[0]?.epoch ? secText((Date.now() / 1000) - p.list[0].epoch) : '—';
  txt('footLine', p.count ? `守护 PID ${pid} · 已运行 ${up}` : '守护未运行');
  txt('footLine2', `上次检查 ${s.stale?.light || '—'} · 重数据 ${s.stale?.heavy || '—'}`);
}

function drawSpark() {
  const svg = $('#spark');
  if (!svg) return;
  const vals = state.spark.slice(-60);
  if (vals.length < 2) { svg.innerHTML = ''; return; }
  const w = 120, h = 36, pad = 2;
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = Math.max(1, max - min);
  const pts = vals.map((v, i) => {
    const x = pad + (i / (vals.length - 1)) * (w - pad * 2);
    const y = h - pad - ((v - min) / span) * (h - pad * 2);
    return [x, y];
  });
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
  const area = `${line} L${pts[pts.length - 1][0].toFixed(1)},${h} L${pts[0][0].toFixed(1)},${h} Z`;
  svg.innerHTML = `
    <defs><linearGradient id="sparkFill" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="var(--accent)" stop-opacity=".55"/>
      <stop offset="100%" stop-color="var(--accent)" stop-opacity="0"/>
    </linearGradient></defs>
    <path class="area" d="${area}"></path>
    <path class="line" d="${line}"></path>`;
}

/* ---------------- 网络 ---------------- */
function renderNetwork(s) {
  const p = s.policy || {};
  const n = s.net || {};
  txt('policyPill', p.label || '—');
  const active = p.wifi_freeze ? 'hotspot' : (p.mode === 'dual' ? 'dual' : (p.wifi_auto ? 'auto_wifi' : 'wired_only'));
  if (!jobRunning('set_policy', 'set_mode')) {
    $$('.choice').forEach(b => b.classList.toggle('active', b.dataset.policy === active));
  }
  let note = '';
  if (p.mode === 'dual') {
    note = '当前：双通道。有线 + 校园 WiFi 同时在线，热点保持开启。带宽不叠加——两条共用一个账号的出口限速，多出来的是“断一条还有另一条”，不是更快。';
  } else if (p.wifi_freeze) {
    note = '当前：热点保护。后台完全不碰无线网卡；网线断了也不会自动连 WiFi（避免顶掉你的热点）。';
  } else if (p.wifi_auto) {
    note = '当前：有线断了会自动连校园 WiFi。手动连的 WiFi 有外网就不动；它自己也断网超过 3 分钟，才会切回校园网兜底。';
  } else {
    note = '当前：只走有线。网线断了不会自动连 WiFi。这是最不容易误抢你网络的选项。';
  }
  txt('policyNote', note);

  const fz = $('#freezeSwitch');
  if (fz && !jobRunning('set_policy', 'set_mode') && document.activeElement !== fz) fz.checked = !!p.wifi_freeze;
  const rs = $('#respectSwitch');
  if (rs && !jobRunning('set_policy', 'set_mode') && document.activeElement !== rs) rs.checked = p.respect_manual !== false;

  // 路由表
  const rows = [];
  const ifaces = s.heavy?.ifaces || [];
  const net = n;
  for (const name of ['以太网', 'WLAN']) {
    const it = ifaces.find(x => x.a === name);
    const ip = name === '以太网' ? net.wired_ip : net.wlan_ip;
    const up = name === '以太网' ? net.wired_up : net.wlan_up;
    const metric = it ? it.m : '—';
    rows.push(`<tr><td>${esc(name)}</td><td><span class="pill ${up ? 'ok' : ''}">${up ? '已连接' : '未连接'}</span></td><td>${esc(ip || '—')}</td><td>${esc(metric)}</td></tr>`);
  }
  html('routeBody', rows.join(''));
  const routes = s.heavy?.routes || [];
  if (routes.length) {
    const r = routes[0];
    txt('routeHint', `默认出口：${r.a || '—'} → ${r.n || '—'}（跃点 ${r.m ?? '—'}）`);
  } else {
    txt('routeHint', '还没读到默认路由。');
  }
  txt('routeAt', `重数据 ${s.stale?.heavy || '—'}`);
}

/* ---------------- 热点 ---------------- */
function renderHotspot(s) {
  const h = s.hotspot || {};
  const on = !!h.on;
  const known = h.state === 'On' || h.state === 'Off';
  txt('hsState', on ? '已开启' : known ? '已关闭' : '读取不到状态');
  $('#hsState').style.color = on ? 'var(--ok)' : known ? 'var(--text)' : 'var(--warn)';
  let desc = '';
  if (on) desc = `平板搜「${h.ssid || '—'}」 · ${h.band_text || '—'} · 出口 ${h.src || '—'}`;
  else if (known) desc = `现在没开。点右边开关，通常 2~5 秒能开；开了平板就能搜到「${h.ssid || '热点'}」。`;
  else desc = h.error ? '上次读取失败，显示的是上一次成功的状态；点下面「保畅体检」再试。' : '正在读取 Windows 热点状态…';
  txt('hsDesc', desc);

  const t = $('#hsToggle');
  const pending = state.job && state.job.state === 'running' && ['hotspot_on', 'hotspot_off'].includes(state.job.name);
  if (t) {
    if (!pending) t.checked = !!on;     // 切换过程中保留用户刚点的位置，不回弹
    t.disabled = !!pending;
    $('#hsSwitch').classList.toggle('pending', !!pending);
  }
  txt('hsSwitchLabel', pending ? '切换中…' : on ? '已开' : '已关');

  txt('hsSsid', h.ssid || '—');
  txt('hsBand', h.band_text || '—');
  txt('hsSrc', h.src || '—');
  txt('hsClients', on ? `${h.clients ?? 0} 台` : '—');
  txt('hsClientsSub', on && h.clients ? '正在用你的网' : on ? '暂无设备' : '热点未开');
  txt('hsRateAt', `采样 ${s.stale?.light || '—'}`);
  txt('hsRx', on ? (h.rx_text || '0 B/s') : '—');
  txt('hsTx', on ? (h.tx_text || '0 B/s') : '—');
  txt('hsToday', `今日 ↓ ${h.today_rx_text || '0 B'} ↑ ${h.today_tx_text || '0 B'}`);

  const devs = h.devices || [];
  html('hsDevices', devs.length ? devs.map(d =>
    `<div class="device-line"><span>${esc(d.ip || '—')}</span><span>${esc(d.mac || '')}</span></div>`
  ).join('') : `<span class="muted">${on ? '还没有设备连上来' : '热点开了才会显示设备'}</span>`);

  // 检查项
  const checks = [];
  const bandOk = h.band === 'FiveGigahertz';
  checks.push([bandOk, bandOk ? '5 GHz' : `频段 ${h.band_text || '—'}（建议 5 GHz）`]);
  const srcOk = (h.src || '').includes('以太网') || (h.src || '').toLowerCase().includes('ethernet');
  checks.push([srcOk, srcOk ? '出口是有线' : `出口 ${h.src || '—'}（建议有线）`]);
  const psOk = h.ps_mode === '0' || h.ps_mode === 0 || h.ps_mode === '';
  checks.push([psOk, psOk ? '无线省电已关' : '无线省电没关']);
  checks.push([true, '本机热点：守护检测到后会自动让开无线网卡']);
  html('hsChecks', checks.map(([ok, text]) =>
    `<li><span class="mark ${ok ? 'ok' : 'warn'}">${ok ? '✓' : '!'}</span>${esc(text)}</li>`
  ).join(''));
  const bad = checks.filter(x => !x[0]).length;
  txt('hsHealth', !on ? '热点未开' : bad ? `${bad} 项建议` : '配置良好');
  const pill = $('#hsHealth');
  pill.className = 'pill ' + (!on ? '' : bad ? 'warn' : 'ok');
}

/* ---------------- 设置 ---------------- */
function fillSettings(s, force = false) {
  const c = s.config || {};
  if (jobRunning('save_settings')) return;
  if (state.settingsLoaded && !force && state.settingsDirty) return;
  if (!state.settingsLoaded || force) {
    $('#fUid').value = c.user_id || '';
    $('#fPwd').value = '';
    $('#fService').value = c.service || 'default';
    $('#fInterval').value = c.check_interval || 60;
    $('#fSticky').value = c.wired_sticky_seconds ?? 120;
    $('#fKeep').value = c.keep_days || 14;
    $('#fWifiAuto').checked = !!c.wifi_auto;
    $('#fFreeze').checked = !!c.wifi_freeze;
    $('#fRespect').checked = c.wifi_respect_manual !== false;
    $('#fTaskAuto').checked = (s.heavy?.taskState || '') !== 'Disabled';
    $('#fTheme').value = state.theme;
    txt('pwdPill', c.password_set ? (c.password_enc ? '已加密' : '明文') : '未设置');
    $('#pwdPill').className = 'pill ' + (c.password_enc ? 'ok' : c.password_set ? 'warn' : 'bad');
    txt('pwdNote', c.password_set
      ? (c.password_enc ? '已加密保存。想改密码就在这里重输，保存后重启守护生效。' : '当前是明文，建议重输一次密码，保存时会自动加密。')
      : '还没设置密码。填上学号和密码后保存。');
    state.settingsLoaded = true;
    state.settingsDirty = false;
  }
  if (!$('#fTaskAuto').matches(':focus')) $('#fTaskAuto').checked = (s.heavy?.taskState || '') !== 'Disabled';
  if (!state.trayAutoLoaded) refreshAutostart();
}

async function refreshAutostart() {
  if (!api()) return;
  try {
    const r = await api().autostart_enabled();
    if (r.ok) {
      state.trayAutoLoaded = true;
      if (!$('#fTrayAuto').matches(':focus')) $('#fTrayAuto').checked = !!r.enabled;
    }
  } catch (e) { /* ignore */ }
}

function collectSettings(restart) {
  return {
    user_id: $('#fUid').value.trim(),
    password: $('#fPwd').value,
    service: $('#fService').value,
    check_interval: Number($('#fInterval').value || 60),
    wired_sticky_seconds: Number($('#fSticky').value || 120),
    keep_days: Number($('#fKeep').value || 14),
    wifi_auto: $('#fWifiAuto').checked,
    wifi_freeze: $('#fFreeze').checked,
    wifi_respect_manual: $('#fRespect').checked,
    restart: !!restart,
  };
}

/* ---------------- 日志 ---------------- */
async function loadLogDates() {
  if (!api()) return;
  try {
    const r = await api().log_dates();
    if (!r.ok) return;
    const sel = $('#logDate');
    const cur = sel.value;
    sel.innerHTML = r.dates.map(d =>
      `<option value="${esc(d.date)}">${esc(d.date)}（${(d.size / 1024).toFixed(0)} KB）</option>`
    ).join('') || '<option value="">没有日志</option>';
    if (cur && r.dates.some(d => d.date === cur)) sel.value = cur;
    state.logDatesLoaded = true;
  } catch (e) { /* ignore */ }
}

async function loadLog() {
  if (!api()) return;
  const date = $('#logDate').value;
  if (!date) return;
  try {
    const r = await api().get_logs(date);
    if (!r.ok) { toast('读取日志失败', 'bad'); return; }
    state.currentLog = r.text || '';
    renderLog(state.currentLog);
  } catch (e) { toast('读取日志失败：' + e, 'bad'); }
}

function renderLog(text) {
  const el = $('#logView');
  if (!text) { el.textContent = '这一天还没有日志。'; return; }
  const lines = text.split(/\r?\n/);
  el.innerHTML = lines.map(line => {
    let cls = '';
    if (/失败|错误|不可达|超时|断开|异常/.test(line)) cls = 'lb';
    else if (/已在线|恢复|成功|已切到/.test(line)) cls = 'lo';
    else if (/检测到|提醒|退避|等待/.test(line)) cls = 'lw';
    const m = line.match(/^(\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\])\s*(.*)$/);
    if (m) {
      return `<span class="${cls}"><span class="lt">${esc(m[1])}</span> ${esc(m[2])}</span>`;
    }
    return `<span class="${cls}">${esc(line)}</span>`;
  }).join('\n');
  if ($('#logFollow').checked) el.scrollTop = el.scrollHeight;
}

/* ---------------- 任务 ---------------- */
async function runJob(name, payload = {}) {
  const a = api();
  if (!a) return;
  if (state.job && state.job.state === 'running') {
    toast(`「${state.job.title}」还在进行，等它结束。`, 'warn');
    return;
  }
  const r = await a.start_job(name, payload);
  if (!r.ok) { toast(r.error || '启动失败', 'warn'); return; }
  state.job = { id: r.id, name, title: r.title, state: 'running', lines: [], message: '' };
  showJobbar();
  clearInterval(state.jobTimer);
  state.jobTimer = setInterval(pollJob, 600);
  pollJob();
}

async function pollJob() {
  if (!state.job || state.job.state !== 'running') return;
  const a = api();
  if (!a) return;
  try {
    const r = await a.job_status(state.job.id);
    if (!r.ok) return;
    state.job = { ...state.job, ...r, name: state.job.name };
    updateJobbar();
    if (r.state !== 'running') {
      clearInterval(state.jobTimer);
      const level = r.state === 'error' ? 'bad' : 'ok';
      toast(r.message || (r.state === 'error' ? '操作失败' : '操作完成'), level, r.title);
      if (r.result && r.result.report) openReport(r.title, r.result.report);
      if (r.result && r.result.ssids) openWifiPicker(r.result.ssids);
      if (r.name === 'save_settings' || state.job.name === 'save_settings') {
        state.settingsDirty = false;
        state.settingsLoaded = false;
      }
      setTimeout(poll, 200);
    }
  } catch (e) { /* ignore */ }
}

function updateJobFromSnapshot(s) {
  if (state.job && state.job.state === 'running' && s.active_job && s.active_job.id === state.job.id) {
    state.job.lines = s.active_job.lines || state.job.lines;
    updateJobbar();
  }
}

function showJobbar() {
  $('#jobbar').classList.remove('hidden');
  updateJobbar();
}
function updateJobbar() {
  const j = state.job;
  if (!j) return;
  txt('jobTitle', j.title || '任务');
  const running = j.state === 'running';
  txt('jobState', running ? '进行中' : j.state === 'error' ? '失败' : '完成');
  const sp = $('#jobSpinner');
  sp.className = 'spinner' + (running ? '' : j.state === 'error' ? ' error' : ' done');
  const last = (j.lines && j.lines.length) ? j.lines[j.lines.length - 1] : (j.message || '准备中…');
  txt('jobLine', last);
  $('#jobExpand').style.display = (j.lines && j.lines.length) || j.message ? '' : 'none';
}
function openJobOutput() {
  const j = state.job;
  if (!j) return;
  const body = (j.lines && j.lines.length)
    ? `<pre>${esc(j.lines.join('\n'))}</pre>`
    : `<p>${esc(j.message || '没有输出')}</p>`;
  openModal({ title: j.title + ' · 输出', body, actions: [{ label: '关闭', kind: 'ghost' }] });
}
function openReport(title, report) {
  openModal({ title, body: `<pre>${esc(report)}</pre>`, actions: [{ label: '知道了', kind: 'primary' }] });
}

/* ---------------- 弹窗 ---------------- */
function openModal({ title, body, actions = [] }) {
  const dlg = $('#modal');
  txt('modalTitle', title || '提示');
  html('modalBody', body || '');
  const box = $('#modalActions');
  box.innerHTML = '';
  for (const a of actions) {
    const b = document.createElement('button');
    b.className = 'btn ' + (a.kind || 'ghost');
    b.textContent = a.label;
    b.onclick = () => {
      if (a.onClick) {
        const keep = a.onClick();
        if (keep === false) return;
      }
      dlg.close();
    };
    box.appendChild(b);
  }
  if (!actions.length) {
    const b = document.createElement('button');
    b.className = 'btn primary'; b.textContent = '知道了';
    b.onclick = () => dlg.close();
    box.appendChild(b);
  }
  // 已经有一个弹窗开着时再 showModal 会抛 InvalidStateError（比如任务完成
  // 弹报告，而 WiFi 选择框还没关）。先收掉旧的。
  if (dlg.open) dlg.close();
  dlg.showModal();
}

function confirmDialog(title, body, okLabel = '确定', danger = false) {
  return new Promise(resolve => {
    const dlg = $('#modal');
    txt('modalTitle', title);
    html('modalBody', body);
    const box = $('#modalActions');
    box.innerHTML = '';
    let settled = false;
    const finish = (v) => {
      if (settled) return;
      settled = true;
      dlg.removeEventListener('close', onClose);
      resolve(v);
    };
    // 按 ESC、点右上角 X、点遮罩都会直接关掉弹窗。
    // 以前这里没有兜底，Promise 永远不 resolve，调用方的 await 一直挂着：
    // 开关停在半截、后面的操作也点不动。
    const onClose = () => finish(false);
    dlg.addEventListener('close', onClose);
    const cancel = document.createElement('button');
    cancel.className = 'btn ghost'; cancel.textContent = '取消';
    cancel.onclick = () => { finish(false); dlg.close(); };
    const ok = document.createElement('button');
    ok.className = 'btn ' + (danger ? 'danger' : 'primary'); ok.textContent = okLabel;
    ok.onclick = () => { finish(true); dlg.close(); };
    box.append(cancel, ok);
    if (dlg.open) dlg.close();
    dlg.showModal();
  });
}

function openWifiPicker(ssids) {
  if (!ssids || !ssids.length) { toast('没扫到 WiFi', 'warn'); return; }
  const body = `
    <p>选择要连接的 WiFi。没保存过密码的，先到 Windows 设置里连一次。</p>
    <div class="modal-list" id="wifiList">
      ${ssids.map((s, i) => `<button class="btn" data-ssid="${esc(s)}">${esc(s)}</button>`).join('')}
    </div>`;
  const dlg = $('#modal');
  txt('modalTitle', '连接 WiFi');
  html('modalBody', body);
  const box = $('#modalActions');
  box.innerHTML = '';
  const cancel = document.createElement('button');
  cancel.className = 'btn ghost'; cancel.textContent = '取消';
  cancel.onclick = () => dlg.close();
  box.appendChild(cancel);
  dlg.showModal();
  $$('#wifiList button').forEach(b => {
    b.onclick = () => {
      dlg.close();
      runJob('wifi_connect', { ssid: b.dataset.ssid });
    };
  });
}

/* ---------------- 事件 ---------------- */
function handleEvents(s) {
  const evs = s.events || [];
  for (const e of evs) {
    if (e.id > state.lastEventId) {
      state.lastEventId = e.id;
      toast(e.text, e.level === 'ok' ? 'ok' : e.level === 'bad' ? 'bad' : e.level === 'warn' ? 'warn' : 'info');
    }
  }
}

/* ---------------- 绑定 ---------------- */
function bind() {
  $$('.nav-item').forEach(b => b.addEventListener('click', () => showPage(b.dataset.page)));

  document.addEventListener('click', async (ev) => {
    const jobBtn = ev.target.closest('[data-job]');
    if (jobBtn) {
      ev.preventDefault();
      let payload = {};
      if (jobBtn.dataset.payload) {
        try { payload = JSON.parse(jobBtn.dataset.payload); } catch (e) { payload = {}; }
      }
      runJob(jobBtn.dataset.job, payload);
      return;
    }
    const actBtn = ev.target.closest('[data-action]');
    if (actBtn) {
      ev.preventDefault();
      await doAction(actBtn.dataset.action);
      return;
    }
    const policy = ev.target.closest('[data-policy]');
    if (policy) {
      ev.preventDefault();
      await choosePolicy(policy.dataset.policy);
    }
  });

  $('#refreshBtn').addEventListener('click', () => {
    const b = $('#refreshBtn'); b.classList.add('spin'); setTimeout(() => b.classList.remove('spin'), 900);
    poll();
    if (state.page === 'logs') loadLog();
  });
  $('#themeBtn').addEventListener('click', () => applyTheme(state.theme === 'dark' ? 'light' : 'dark'));

  // 网络页开关
  $('#freezeSwitch').addEventListener('change', async (e) => {
    const on = e.target.checked;
    const ok = await confirmDialog(
      on ? '开启热点保护？' : '关闭热点保护？',
      on
        ? '<p>后台会完全不碰无线网卡：不连 WiFi、也不会断你的热点。网线断了不会自动连 WiFi。</p><p>会重启守护，约 2~4 秒不能上网。</p>'
        : '<p>关闭后，后台会按「网线断了怎么办」里的策略处理 WiFi；如果你正开着热点，认证掉线可能把热点顶掉。</p><p>会重启守护，约 2~4 秒不能上网。</p>',
      on ? '开启' : '关闭', !on);
    if (!ok) { e.target.checked = !on; return; }
    runJob('set_policy', { wifi_freeze: on, wifi_auto: on ? false : state.snap?.policy?.wifi_auto, wifi_respect_manual: state.snap?.policy?.respect_manual });
  });

  $('#respectSwitch').addEventListener('change', async (e) => {
    const on = e.target.checked;
    if (!on) {
      const ok = await confirmDialog('关掉「尊重手动连接」？',
        '<p>关掉后，程序为了认证可能把你从手机热点切回校园 WiFi，会断掉你正在用的网络。</p><p>只建议在“我就想让它自己管”的时候关。</p>',
        '仍然关闭', true);
      if (!ok) { e.target.checked = true; return; }
    }
    runJob('set_policy', { wifi_freeze: state.snap?.policy?.wifi_freeze, wifi_auto: state.snap?.policy?.wifi_auto, wifi_respect_manual: on });
  });

  // 热点开关
  $('#hsToggle').addEventListener('change', async (e) => {
    const want = e.target.checked;
    const cur = !!state.snap?.hotspot?.on;
    if (want === cur) return;
    e.target.disabled = true;
    $('#hsSwitch').classList.add('pending');
    txt('hsSwitchLabel', '切换中…');
    runJob(want ? 'hotspot_on' : 'hotspot_off');
  });

  // 设置表单
  $('#settingsForm').addEventListener('input', () => { state.settingsDirty = true; });
  $('#settingsForm').addEventListener('change', () => { state.settingsDirty = true; });
  $('#fFreeze').addEventListener('change', (e) => {
    if (e.target.checked) {
      $('#fWifiAuto').checked = false;
      toast('热点保护会强制关掉“自动连校园 WiFi”。', 'info');
    }
  });
  $('#fTheme').addEventListener('change', (e) => applyTheme(e.target.value));
  $('#fTrayAuto').addEventListener('change', async (e) => {
    const r = await api().set_autostart(e.target.checked);
    if (!r.ok) { toast('设置失败：' + (r.message || ''), 'bad'); e.target.checked = !e.target.checked; }
    else toast(e.target.checked ? '开机自启已开启' : '开机自启已关闭', 'ok');
  });
  $('#fTaskAuto').addEventListener('change', async (e) => {
    const on = e.target.checked;
    const ok = await confirmDialog(on ? '开启守护开机自启？' : '关闭守护开机自启？',
      on ? '<p>开机后计划任务会自动拉起守护。会弹一次管理员确认。</p>'
         : '<p>关掉后，开机不会自动登录校园网；断网也不会自动恢复。会弹一次管理员确认。</p>',
      on ? '开启' : '关闭', !on);
    if (!ok) { e.target.checked = !on; return; }
    runJob('set_task_enabled', { enable: on });
  });
  $('#saveOnly').addEventListener('click', () => runJob('save_settings', collectSettings(false)));
  $('#saveRestart').addEventListener('click', () => runJob('save_settings', collectSettings(true)));

  // 日志
  $('#logDate').addEventListener('change', loadLog);
  $('#logRefresh').addEventListener('click', loadLog);
  $('#logFollow').addEventListener('change', () => { if ($('#logFollow').checked) loadLog(); });

  // 任务条
  $('#jobExpand').addEventListener('click', openJobOutput);
  $('#jobClose').addEventListener('click', () => $('#jobbar').classList.add('hidden'));
  $('#modalX').addEventListener('click', () => $('#modal').close());
  $('#modal').addEventListener('click', (e) => {
    if (e.target === $('#modal')) $('#modal').close();
  });
}

async function choosePolicy(mode) {
  const cur = state.snap?.policy?.mode;
  if (mode === 'auto_wifi' && cur === 'hotspot') {
    toast('先关掉「热点保护」，才能自动连校园 WiFi。', 'warn');
    return;
  }
  if (mode === cur) return;
  if (mode === 'dual') {
    const body = '<p>有线 + 校园 WiFi <b>同时在线</b>，并自动开启本机热点（平板/手机就能连）。</p>'
      + '<p>注意：两条链路<b>不会叠加带宽</b>，它们共用一个账号的出口限速，这个模式买到的是“一条断了另一条还在”，不是更快。</p>'
      + '<p>开启期间会临时关掉「尊重手动连的 WiFi」——不关掉它，后台不会去连校园网。切回其它模式会自动还原。</p>'
      + '<p>切换会重启守护，约 2~4 秒不能上网。</p>';
    const ok = await confirmDialog('开启双通道？', body, '开启');
    if (!ok) return;
    runJob('set_policy', { wifi_auto: true, wifi_freeze: false, wifi_respect_manual: false, dual: true });
    return;
  }
  const body = mode === 'auto_wifi'
    ? '<p>网线断了，后台会自动连你配置的校园网 WiFi（<b>sgySnet</b>）。</p><p>它只连校园网 SSID；你手动连了手机热点等别的 WiFi，它仍然不动。</p><p>切换会重启守护，约 2~4 秒不能上网。</p>'
    : '<p>网线断了就断网，后台不会连任何 WiFi。最不容易误抢你正在用的网络。</p><p>切换会重启守护，约 2~4 秒不能上网。</p>';
  const ok = await confirmDialog(mode === 'auto_wifi' ? '开启自动连校园 WiFi？' : '改成只走有线？', body,
    mode === 'auto_wifi' ? '开启' : '确定');
  if (!ok) return;
  runJob('set_policy', {
    wifi_auto: mode === 'auto_wifi',
    wifi_freeze: false,
    wifi_respect_manual: state.snap?.policy?.respect_manual !== false,
  });
}

async function doAction(action) {
  const a = api();
  switch (action) {
    case 'open-wifi-settings': a.open_uri('ms-settings:network-wifi'); break;
    case 'open-hotspot-settings': a.open_uri('ms-settings:network-mobilehotspot'); break;
    case 'open-logs': a.open_path('logs'); break;
    case 'open-backup': a.open_path('backup'); break;
    case 'open-old-panel': {
      const ok = await confirmDialog('打开旧版面板？', '<p>旧版是 Tkinter 界面，功能还在，但已停止更新。新版和旧版共用同一份配置，不要同时打开两个。</p>', '打开');
      if (ok) a.open_old_panel();
      break;
    }
    case 'copy-diag': {
      const r = await a.diag_text();
      if (r.ok) {
        const c = await a.copy_text(r.text);
        toast(c.ok ? '诊断信息已复制' : '复制失败，可以到日志目录手动取', c.ok ? 'ok' : 'bad');
      }
      break;
    }
    case 'copy-log': {
      if (!state.currentLog) { toast('当前没有日志', 'warn'); break; }
      const c = await a.copy_text(state.currentLog);
      toast(c.ok ? '日志已复制' : '复制失败', c.ok ? 'ok' : 'bad');
      break;
    }
    case 'refresh-all': poll(); break;
    default: break;
  }
}

/* ---------------- 启动 ---------------- */
let _pollTimer = null;
function pollTick() {
  clearTimeout(_pollTimer);
  // 窗口在托盘里 / 页面不可见时，数据没人看，2 秒一次纯属浪费；
  // 放慢到 30 秒（后端 120 秒无请求才判黑屏，这里留够余量）。
  // 重新显示时 focus 事件会立刻补一次。
  const slow = !!(state.snap && state.snap.hidden) || document.hidden;
  const delay = slow ? 30000 : 2000;
  _pollTimer = setTimeout(async () => {
    try { await poll(); } catch (e) { /* ignore */ }
    pollTick();
  }, delay);
}

async function boot() {
  if (!api()) return;
  bind();
  applyTheme(state.theme, false);
  await poll();
  pollTick();
  document.addEventListener('visibilitychange', () => { pollTick(); if (!document.hidden) poll(); });
  window.addEventListener('focus', () => { poll(); });
  setInterval(() => {
    const age = Math.max(0, Math.round((Date.now() - state.lastSnapAt) / 1000));
    if (state.lastSnapAt) txt('updated', `更新于 ${age < 2 ? '刚刚' : age + ' 秒前'}`);
    if (state.page === 'logs' && $('#logFollow').checked) {
      const el = $('#logView');
      if (el) el.scrollTop = el.scrollHeight;
    }
  }, 1000);
  setInterval(() => { if (state.page === 'logs' && $('#logFollow').checked) loadLog(); }, 5000);
}

function waitForApi() {
  if (api()) { boot(); return; }
  let n = 0;
  const t = setInterval(() => {
    if (api()) { clearInterval(t); boot(); }
    else if (++n > 80) { clearInterval(t); $('#updated').textContent = '后台未连接'; }
  }, 100);
}

window.addEventListener('pywebviewready', () => { if (!window.__booted) { window.__booted = true; boot(); } });
document.addEventListener('DOMContentLoaded', () => {
  setTimeout(() => { if (!window.__booted) { window.__booted = true; waitForApi(); } }, 50);
});
