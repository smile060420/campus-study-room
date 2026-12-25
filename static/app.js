'use strict';

/* ============================== 基础工具 ============================== */
// 按选择器取第一个元素
const $ = (sel, root = document) => root.querySelector(sel);
// 按选择器取全部元素，转成数组
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
// 转义 HTML 特殊字符，拼模板字符串时防止注入
const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// 补足两位：9 变成 09
const pad = (n) => String(n).padStart(2, '0');
// Date 转成「年-月-日」
const isoOf = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const WEEK = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const STATUS_CN = {booked:'待签到', checked:'使用中', done:'已完成', cancelled:'已取消', missed:'已爽约'};

const S = {
  me: null, catalog: null, view: '',
  day: '', slot: 0, room: 0, keyword: '', status: '', filterDay: '',
  trendDays: 14,
};

// 统一的后端调用：带上 Cookie、把返回的 JSON 解析好、失败直接抛异常
async function api(path, opt = {}) {
  const init = {method: opt.method || 'GET', credentials: 'same-origin', headers: {}};
  if (opt.body) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opt.body); }
  const res = await fetch(path, init);
  const ct = res.headers.get('content-type') || '';
  if (!ct.includes('application/json')) throw {message: `请求失败（${res.status}）`};
  const out = await res.json();
  if (!out.ok) throw {message: out.message || '操作失败', code: out.code};
  return out.data;
}

let toastTimer = null;
// 右下角轻提示，bad 为真时显示成红色
function toast(msg, bad) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (bad ? ' bad' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, 2600);
}

// 弹出对话框：标题、副标题、内容区、确认回调
function sheet(title, sub, bodyHTML, onOk, okText = '确认', extra = '') {
  const m = $('#modal');
  m.innerHTML = `<div class="sheet"><h2>${esc(title)}</h2><p class="sub">${esc(sub || '')}</p>
    <div id="sheet-body">${bodyHTML}</div>
    <div class="ops">${extra}<button class="btn" id="sheet-cancel">取消</button>
    <button class="btn primary" id="sheet-ok">${esc(okText)}</button></div></div>`;
  m.classList.remove('hidden');
  $('#sheet-cancel').onclick = closeSheet;
  $('#sheet-ok').onclick = async () => {
    const btn = $('#sheet-ok');
    btn.disabled = true;
    try { const keep = await onOk(); if (keep !== false) closeSheet(); }
    catch (e) { toast(e.message || '操作失败', true); }
    finally { btn.disabled = false; }
  };
  const first = m.querySelector('input,textarea,select');
  if (first) setTimeout(() => first.focus(), 40);
}
// 关闭对话框
function closeSheet() { $('#modal').classList.add('hidden'); $('#modal').innerHTML = ''; }
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeSheet(); });

/* ============================== 图表（纯 SVG） ============================== */
// 折线图：按数据点画折线、坐标刻度和数据标签
function svgLine(box, rows, series, opt = {}) {
  const W = 720, H = opt.height || 210, P = {l: 42, r: 14, t: 14, b: 26};
  const max = Math.max(1, ...rows.flatMap((r) => series.map((s) => r[s.key])));
  const iw = W - P.l - P.r, ih = H - P.t - P.b;
  const step = rows.length > 1 ? iw / (rows.length - 1) : iw;
  const y = (v) => P.t + ih - (v / max) * ih;
  let g = '';
  for (let i = 0; i <= 4; i++) {
    const gy = P.t + (ih / 4) * i;
    g += `<line x1="${P.l}" y1="${gy}" x2="${W - P.r}" y2="${gy}" stroke="#eef2f1"/>`;
    g += `<text x="${P.l - 8}" y="${gy + 4}" text-anchor="end" font-size="11" fill="#8b9a96">${Math.round(max - (max / 4) * i)}</text>`;
  }
  let lines = '';
  series.forEach((s, si) => {
    const pts = rows.map((r, i) => `${P.l + step * i},${y(r[s.key])}`).join(' ');
    if (si === 0) {
      const area = `M${P.l},${P.t + ih} L${pts.replace(/ /g, ' L')} L${P.l + step * (rows.length - 1)},${P.t + ih} Z`;
      lines += `<path d="${area}" fill="${s.color}" opacity=".10"/>`;
    }
    lines += `<polyline points="${pts}" fill="none" stroke="${s.color}" stroke-width="2.4" stroke-linejoin="round"/>`;
    rows.forEach((r, i) => {
      lines += `<circle cx="${P.l + step * i}" cy="${y(r[s.key])}" r="3" fill="#fff" stroke="${s.color}" stroke-width="2"/>`;
    });
  });
  let labels = '';
  const skip = Math.ceil(rows.length / 10);
  rows.forEach((r, i) => {
    if (i % skip !== 0 && i !== rows.length - 1) return;
    labels += `<text x="${P.l + step * i}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#8b9a96">${r.day.slice(5)}</text>`;
  });
  const legend = series.map((s) => `<span style="display:inline-flex;align-items:center;gap:5px;margin-right:14px;font-size:12px;color:#5c6f6b">
      <i style="width:9px;height:9px;border-radius:2px;background:${s.color};display:inline-block"></i>${esc(s.name)}</span>`).join('');
  box.innerHTML = `<div class="chart"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">${g}${lines}${labels}</svg></div>
    <div style="margin-top:6px">${legend}</div>`;
}

// 柱状图：按数值画条形，末端标上数值
function svgBars(box, rows, key, labelKey, color = '#1d8d78', opt = {}) {
  const W = 720, H = opt.height || 200, P = {l: 38, r: 10, t: 12, b: 46};
  const max = Math.max(1, ...rows.map((r) => r[key]));
  const iw = W - P.l - P.r, n = rows.length || 1;
  const bw = Math.min(56, iw / n * 0.62);
  const step = iw / n;
  let g = '';
  for (let i = 0; i <= 3; i++) {
    const gy = P.t + (H - P.t - P.b) / 3 * i;
    g += `<line x1="${P.l}" y1="${gy}" x2="${W - P.r}" y2="${gy}" stroke="#eef2f1"/>`;
    g += `<text x="${P.l - 7}" y="${gy + 4}" text-anchor="end" font-size="11" fill="#8b9a96">${Math.round(max - max / 3 * i)}</text>`;
  }
  let bars = '';
  rows.forEach((r, i) => {
    const h = (r[key] / max) * (H - P.t - P.b);
    const x = P.l + step * i + (step - bw) / 2;
    const yy = H - P.b - h;
    bars += `<rect x="${x}" y="${yy}" width="${bw}" height="${Math.max(1, h)}" rx="4" fill="${color}" opacity=".88"/>`;
    bars += `<text x="${x + bw / 2}" y="${yy - 5}" text-anchor="middle" font-size="11" fill="#3f544f">${r[key]}${opt.pct ? '%' : ''}</text>`;
    const label = String(r[labelKey]);
    bars += `<text x="${P.l + step * i + step / 2}" y="${H - 26}" text-anchor="middle" font-size="11.5" fill="#5c6f6b">${esc(label)}</text>`;
    if (opt.sub) bars += `<text x="${P.l + step * i + step / 2}" y="${H - 11}" text-anchor="middle" font-size="10.5" fill="#9aaba6">${esc(opt.sub(r))}</text>`;
  });
  box.innerHTML = `<div class="chart"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">${g}${bars}</svg></div>`;
}

// 环形图：按占比切片，中间留空放汇总
function svgDonut(box, rows, colorAt) {
  const total = rows.reduce((a, b) => a + b.n, 0) || 1;
  const R = 78, r = 46, cx = 96, cy = 90;
  let a0 = -Math.PI / 2, paths = '';
  const palette = ['#1d8d78', '#4aa89a', '#8bc4ba', '#c9a227', '#bf4a41', '#93a29e', '#2c7a5a'];
  rows.forEach((row, i) => {
    const a1 = a0 + (row.n / total) * Math.PI * 2;
    const large = a1 - a0 > Math.PI ? 1 : 0;
    const p = (rad, ang) => `${cx + rad * Math.cos(ang)},${cy + rad * Math.sin(ang)}`;
    paths += `<path d="M${p(R, a0)} A${R},${R} 0 ${large} 1 ${p(R, a1)} L${p(r, a1)} A${r},${r} 0 ${large} 0 ${p(r, a0)} Z"
      fill="${(colorAt && colorAt(row, i)) || palette[i % palette.length]}" opacity=".9"/>`;
    a0 = a1;
  });
  const legend = rows.map((row, i) => `<div style="display:flex;align-items:center;gap:7px;font-size:12px;margin-bottom:6px">
      <i style="width:9px;height:9px;border-radius:2px;background:${(colorAt && colorAt(row, i)) || palette[i % palette.length]}"></i>
      <span style="color:#5c6f6b">${esc(row.label)}</span>
      <em style="margin-left:auto;font-style:normal;color:#1b2b29;font-weight:600">${row.n}</em></div>`).join('');
  box.innerHTML = `<div style="display:flex;gap:14px;align-items:center;flex-wrap:wrap">
      <svg viewBox="0 0 192 180" style="width:180px;flex:none">${paths}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="11" fill="#8b9a96">合计</text>
        <text x="${cx}" y="${cy + 17}" text-anchor="middle" font-size="17" font-weight="700" fill="#1b2b29">${total}</text>
      </svg><div style="flex:1;min-width:132px">${legend}</div></div>`;
}

// 排行条：名称、数值，再加一条按比例填充的进度条
function rankList(box, rows, nameKey, valKey, subFn) {
  const max = Math.max(1, ...rows.map((r) => r[valKey]));
  if (!rows.length) { box.innerHTML = '<div class="empty">暂无数据</div>'; return; }
  box.innerHTML = '<div class="rank">' + rows.map((r, i) => `<div class="rank-row">
      <span title="${esc(r[nameKey])}"><b style="color:${i < 3 ? '#1d8d78' : '#9aaba6'};margin-right:6px">${i + 1}</b>${esc(r[nameKey])}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.max(4, r[valKey] / max * 100)}%"></div></div>
      <em>${esc(subFn ? subFn(r) : r[valKey])}</em></div>`).join('') + '</div>';
}

/* ============================== 顶部导航 ============================== */
const NAV = {
  student: [['home', '预约选座'], ['mine', '我的预约'], ['credit', '信用中心'], ['feedback', '意见反馈'], ['notices', '通知公告']],
  admin: [['dash', '运营看板'], ['resv', '预约管理'], ['rooms', '自习室管理'], ['users', '用户管理'],
          ['viol', '违约记录'], ['fback', '反馈处理'], ['notice', '公告管理'], ['logs', '操作日志']],
};

// 重画顶栏：导航按当前角色给，右上角是登录人和信用分
function renderChrome() {
  const nav = $('#nav'), userbox = $('#userbox');
  const login = $('#login');
  if (!S.me) {
    nav.innerHTML = '';
    userbox.innerHTML = '<button class="btn primary sm" id="to-login">登录</button>';
    $('#to-login').onclick = renderLogin;
    document.body.style.overflow = 'hidden';
    return;
  }
  document.body.style.overflow = '';
  login.classList.add('hidden');
  const items = NAV[S.me.role] || [];
  nav.innerHTML = items.map(([k, label]) => `<a href="#${k}" data-view="${k}" class="${S.view === k ? 'on' : ''}">${label}</a>`).join('');
  $$('#nav a').forEach((a) => a.onclick = (e) => { e.preventDefault(); go(a.dataset.view); });
  userbox.innerHTML = `<div class="avatar">${esc(S.me.name.slice(0, 1))}</div>
    <div class="uname">${esc(S.me.name)}<small>${S.me.role === 'admin' ? '管理员' : '信用分 ' + S.me.credit_score}</small></div>
    <button class="btn sm" id="logout">退出</button>`;
  $('#logout').onclick = async () => {
    await api('/api/logout', {method: 'POST'});
    S.me = null; S.view = '';
    toast('已退出登录');
    renderChrome();
    renderLogin();
  };
}

/* ============================== 登录 / 注册 ============================== */
// 登录/注册面板，mode 决定显示哪一个
function renderLogin(mode) {
  const box = $('#login');
  const reg = mode === 'reg';
  box.classList.remove('hidden');
  const loginPane = `
      <div class="auth-head"><h3>登录</h3><p>使用注册账号登录</p></div>
      <div class="field"><label>账号</label>
        <input type="text" id="lg-user" maxlength="20" autocomplete="username" placeholder="注册时填写的账号"></div>
      <div class="field"><label>密码</label>
        <input type="password" id="lg-pass" autocomplete="current-password" placeholder="请输入密码"></div>
      <button class="btn primary" style="width:100%;padding:11px" id="lg-submit">登录</button>
      <div class="demo-hint">演示账号&nbsp;&nbsp;学生 <b>student</b> / <b>Study123!</b>&nbsp;&nbsp;｜&nbsp;&nbsp;管理员 <b>admin</b> / <b>Admin123!</b>
        <br><a id="fill-demo">一键填入学生账号</a></div>
      <div class="switch-line">还没有账号？<a id="to-reg">注册学生账号</a></div>`;
  const regPane = `
      <div class="auth-head"><h3>注册学生账号</h3><p>注册后返回登录页</p></div>
      <div class="field"><label>账号</label>
        <input type="text" id="rg-user" maxlength="20" autocomplete="username" placeholder="如 linzhixia2023">
        <small class="rule">4–20 位，字母/数字/下划线，注册后用于登录</small></div>
      <div class="field"><label>姓名</label>
        <input type="text" id="rg-name" maxlength="20" placeholder="如 林知夏">
        <small class="rule">2–20 字，中文或字母，不能含数字</small></div>
      <div class="field"><label>学号</label>
        <input type="text" id="rg-no" maxlength="20" inputmode="numeric" placeholder="如 2023141531001">
        <small class="rule">选填，6–20 位数字，不可重复</small></div>
      <div class="field"><label>密码</label>
        <input type="password" id="rg-pass" maxlength="64" autocomplete="new-password" placeholder="设置密码">
        <small class="rule">8–64 位，须同时含字母和数字</small></div>
      <div class="field"><label>确认密码</label>
        <input type="password" id="rg-confirm" maxlength="64" autocomplete="new-password" placeholder="再次输入密码">
        <small class="rule">须与密码一致</small></div>
      <button class="btn primary" style="width:100%;padding:11px" id="rg-submit">注册</button>
      <div class="switch-line">已经有账号？<a id="to-login">返回登录</a></div>`;
  box.innerHTML = `<div class="login-card">
    <div class="login-left">
      <h2>知行空间</h2>
      <p>校园自习室预约管理系统<br>按楼栋、时段与座位在线预约，到场签到，履约记录与信用分自动结算。</p>
      <div class="feat">
        <span><b>1</b>七日内选座预约，座位冲突由数据库唯一约束拦截</span>
        <span><b>2</b>签到窗口内到场确认，超时未到自动记违约</span>
        <span><b>3</b>管理员看板统计使用率、时段热度与履约率</span>
      </div>
      <div class="glow"></div>
    </div>
    <div class="login-right">${reg ? regPane : loginPane}</div>
  </div>`;
  if (reg) {
    $('#to-login').onclick = () => { history.replaceState(null, '', location.pathname); renderLogin('login'); };
    $('#rg-submit').onclick = doRegister;
    ['rg-user', 'rg-name', 'rg-no', 'rg-pass', 'rg-confirm'].forEach((id) => {
      $(`#${id}`).onkeydown = (e) => { if (e.key === 'Enter') doRegister(); };
    });
    $('#rg-user').focus();
    return;
  }
  $('#to-reg').onclick = () => { history.replaceState(null, '', '#register'); renderLogin('reg'); };
  $('#fill-demo').onclick = () => { $('#lg-user').value = 'student'; $('#lg-pass').value = 'Study123!'; };
  $('#lg-submit').onclick = doLogin;
  $('#lg-user').onkeydown = (e) => { if (e.key === 'Enter') doLogin(); };
  $('#lg-pass').onkeydown = (e) => { if (e.key === 'Enter') doLogin(); };
  $('#lg-user').focus();
}

// 提交登录，成功后直接进到对应角色的首页
async function doLogin() {
  const btn = $('#lg-submit');
  btn.disabled = true;
  try {
    const me = await api('/api/login', {method: 'POST', body: {username: $('#lg-user').value.trim(), password: $('#lg-pass').value}});
    S.me = me;
    await boot();
    toast(`欢迎回来，${me.name}`);
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; }
}

// 提交注册，注册完顺手登录
async function doRegister() {
  const user = $('#rg-user').value.trim();
  const name = $('#rg-name').value.trim();
  const no = $('#rg-no').value.trim();
  const pass = $('#rg-pass').value;
  const confirm = $('#rg-confirm').value;
  if (!/^[A-Za-z0-9_]{4,20}$/.test(user)) return toast('账号须为 4–20 位字母、数字或下划线', true);
  if (name.length < 2 || name.length > 20) return toast('姓名须为 2–20 字', true);
  if (!/^[ \u4e00-\u9fa5A-Za-z·.'-]{2,20}$/.test(name) || !/[\u4e00-\u9fa5A-Za-z]/.test(name))
    return toast('姓名只能含中文或字母，不能含数字', true);
  if (no && !/^[0-9]{6,20}$/.test(no)) return toast('学号须为 6–20 位数字', true);
  if (pass.length < 8 || pass.length > 64) return toast('密码须为 8–64 位', true);
  if (!/[A-Za-z]/.test(pass) || !/[0-9]/.test(pass)) return toast('密码须同时含字母和数字', true);
  if (pass !== confirm) return toast('两次输入的密码不一致', true);

  const btn = $('#rg-submit');
  btn.disabled = true;
  try {
    await api('/api/register', {method: 'POST', body: {username: user, name: name, student_no: no, password: pass}});
    renderLogin('login');
    $('#lg-user').value = user;
    $('#lg-pass').focus();
    toast('注册成功，请用刚设置的账号登录');
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; }
}

/* ============================== 视图分发 ============================== */
const VIEWS = {};
// 切换视图：先画顶栏，再把内容区交给对应的渲染函数
async function go(view, keepScroll = false) {
  S.view = view;
  renderChrome();
  const fn = VIEWS[view];
  const root = $('#view');
  if (!fn) { root.innerHTML = '<div class="empty">页面不存在</div>'; return; }
  root.innerHTML = '<div class="empty">加载中…</div>';
  try { await fn(root); }
  catch (e) { root.innerHTML = `<div class="empty">${esc(e.message || '加载失败')}</div>`; }
  location.hash = '#' + view;
  if (!keepScroll) window.scrollTo({top: 0});
}

// 启动：管理员进看板，学生进选座页
async function boot() {
  renderChrome();
  if (S.me.role === 'admin') return go('dash');
  return go('home');
}

/* ============================== 学生端：选座 ============================== */
// 学生首页：选日期、时段、自习室，然后挑座预约
VIEWS.home = async (root) => {
  const cat = await api('/api/catalog');
  S.catalog = cat;
  if (!S.day) S.day = cat.today;
  if (!S.slot) {
    const nowMin = new Date().getHours() * 60 + new Date().getMinutes();
    const upcoming = cat.slots.find((s) => hm(s.start_time) > nowMin);
    if (S.day === cat.today && !upcoming) {
      const next = new Date(cat.today + 'T00:00:00');
      next.setDate(next.getDate() + 1);
      S.day = isoOf(next);
      S.slot = cat.slots[0].id;
    } else {
      S.slot = (S.day === cat.today && upcoming ? upcoming : cat.slots[0]).id;
    }
  }
  if (!S.room) S.room = cat.rooms[0] ? cat.rooms[0].id : 0;

  root.innerHTML = `
    <div class="page-head">
      <div><h1>预约选座</h1><p>开放未来 ${cat.window_days} 天预约，同一时段仅可预约一个座位</p></div>
      <div class="inline" style="flex:none"><span class="badge b-booked">信用分 ${S.me.credit_score}</span></div>
    </div>
    <section class="card" style="margin-bottom:16px">
      <h3>选择日期 <span class="hint" id="day-hint"></span></h3>
      <div class="days" id="days"></div>
    </section>
    <div class="grid grid-2" style="grid-template-columns:1.35fr .65fr;margin-bottom:16px">
      <section class="card"><h3>选择时段 <span class="hint">灰色为已开始时段</span></h3><div class="slots" id="slots"></div></section>
      <section class="card"><h3>公告速览</h3><div id="mini-notices"></div></section>
    </div>
    <section class="card" style="margin-bottom:16px">
      <h3>选择自习室 <span class="hint">${cat.now_slot ? '今日 ' + esc(cat.now_slot) + ' 时段使用率（仅参考，不随所选时段变化）' : '今日非开放时段，暂无使用率'}</span></h3>
      <div class="rooms" id="rooms"></div>
    </section>
    <section class="card">
      <h3><span id="board-title">座位图</span><span class="hint" id="board-sub"></span></h3>
      <div class="legend">
        <span><i style="background:#fff;border:1px solid #dfe7e4"></i>可预约</span>
        <span><i style="background:#f2f4f4"></i>已占用</span>
        <span><i style="background:#b9801f"></i>我的预约</span>
        <span><i style="background:#f7f7f7;border:1px dashed #c2ccca"></i>停用</span>
        <span><i style="background:var(--gold);border-radius:50%;width:8px;height:8px"></i>带电源</span>
      </div>
      <div class="seatmap" id="seatmap"></div>
    </section>`;

  $('#mini-notices').innerHTML = cat.notices.slice(0, 3).map((n) => `
    <div style="padding:9px 0;border-bottom:1px solid var(--line)">
      <b style="font-size:13px">${esc(n.title)}</b>
      <div style="color:var(--sub);font-size:12px;margin-top:3px">${esc(n.body.slice(0, 46))}${n.body.length > 46 ? '…' : ''}</div>
    </div>`).join('') || '<div class="empty">暂无公告</div>';

  renderDays();
  renderSlots();
  renderRooms();
  await renderBoard();
};

// 时刻转成当天第几分钟，比较先后时省事
const hm = (s) => { const [h, m] = s.split(':').map(Number); return h * 60 + m; };

// 日期条：从现在往后 7 天，标出今天
function renderDays() {
  const t = new Date(S.catalog.today + 'T00:00:00');
  const list = [];
  for (let i = 0; i < S.catalog.window_days; i++) {
    const d = new Date(t); d.setDate(t.getDate() + i);
    list.push(d);
  }
  $('#days').innerHTML = list.map((d) => {
    const iso = isoOf(d);
    return `<div class="day ${iso === S.day ? 'on' : ''}" data-day="${iso}">
      <b>${d.getMonth() + 1}/${d.getDate()}</b><small>${iso === S.catalog.today ? '今天' : WEEK[d.getDay()]}</small></div>`;
  }).join('');
  $$('#days .day').forEach((el) => el.onclick = async () => {
    S.day = el.dataset.day;
    renderDays(); renderSlots();
    await renderBoard();
  });
  const nowMin = new Date().getHours() * 60 + new Date().getMinutes();
  const todayLeft = S.catalog.slots.some((s) => hm(s.start_time) > nowMin);
  $('#day-hint').textContent = S.day === S.catalog.today
    ? (todayLeft ? '今日开放' : '今日时段已结束，已切到明天')
    : `${S.day} 可预约`;
}

// 时段条：列出开放的时段
function renderSlots() {
  const nowMin = new Date().getHours() * 60 + new Date().getMinutes();
  const isToday = S.day === S.catalog.today;
  $('#slots').innerHTML = S.catalog.slots.map((s) => {
    const past = isToday && hm(s.start_time) <= nowMin;
    return `<div class="slot ${s.id === S.slot ? 'on' : ''} ${past ? 'past' : ''}" data-slot="${s.id}">
      <b>${esc(s.name)}</b><small>${s.start_time}–${s.end_time}</small></div>`;
  }).join('');
  $$('#slots .slot').forEach((el) => el.onclick = async () => {
    if (el.classList.contains('past')) return toast('该时段已开始，无法预约', true);
    S.slot = Number(el.dataset.slot);
    renderSlots(); await renderBoard();
  });
}

// 自习室选择列表
function renderRooms() {
  const rooms = S.catalog.rooms;
  if (!rooms.length) { $('#rooms').innerHTML = '<div class="empty">暂无开放自习室</div>'; return; }
  $('#rooms').innerHTML = rooms.map((r) => `<div class="room ${r.id === S.room ? 'on' : ''}" data-room="${r.id}">
      <b>${esc(r.name)}</b>
      <small>${esc(r.building_name)} · ${r.floor}F · ${r.seat_count} 座</small>
      <div class="usage"><div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, r.today_usage)}%"></div></div>
        <span class="pct">${r.today_usage}%</span></div>
    </div>`).join('');
  $$('#rooms .room').forEach((el) => el.onclick = async () => {
    S.room = Number(el.dataset.room);
    renderRooms(); await renderBoard();
  });
}

let BOARD = null;
// 画座位图：按空闲、已占、我的、停用给座位分色，点一下选中
async function renderBoard() {
  if (!S.room || !S.slot) return;
  const data = await api(`/api/board?room_id=${S.room}&slot_id=${S.slot}&day=${S.day}`);
  BOARD = data;
  const room = S.catalog.rooms.find((r) => r.id === S.room);
  $('#board-title').textContent = `${room ? room.name : '座位图'} · ${data.slot.name}`;
  const free = data.seats.filter((s) => s.state === 'free').length;
  const total = data.seats.filter((s) => s.state !== 'disabled').length;
  $('#board-sub').textContent = `${S.day}　${data.slot.start_time}–${data.slot.end_time}　空闲 ${free}/${total}`;
  $('#seatmap').innerHTML = data.seats.map((s) => {
    const mine = s.state === 'occupied' && s.owner_id === S.me.id;
    const cls = mine ? 'mine' : s.state;
    return `<div class="seat ${cls}" data-id="${s.id}" data-state="${s.state}" title="${esc(s.code)} · ${esc(s.zone)}${s.power ? ' · 带电源' : ''}">
      ${s.power ? '<span class="dot"></span>' : ''}<b>${esc(s.code)}</b><span>${esc(s.zone)}</span></div>`;
  }).join('');
  $$('#seatmap .seat').forEach((el) => el.onclick = () => pickSeat(el.dataset.id, el.dataset.state));
}

// 选中座位，同时在按钮上给出提示
function pickSeat(id, state) {
  const seat = BOARD.seats.find((s) => s.id === Number(id));
  if (state === 'occupied') return toast('该座位已被预约', true);
  if (state === 'disabled') return toast('该座位已停用', true);
  sheet('确认预约', `${BOARD.room.name} · ${seat.code} 座位`, `
    <div class="card tight" style="box-shadow:none;background:#fafcfb">
      <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>日期</span><b>${S.day}</b></div>
      <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>时段</span><b>${esc(BOARD.slot.name)} ${BOARD.slot.start_time}–${BOARD.slot.end_time}</b></div>
      <div style="display:flex;justify-content:space-between;margin-bottom:6px"><span>座位</span><b>${esc(seat.code)}（${esc(seat.zone)}${seat.power ? ' · 带电源' : ''}）</b></div>
      <div style="display:flex;justify-content:space-between"><span>签到窗口</span><b>${BOARD.slot.start_time} 前 10 分钟至后 15 分钟</b></div>
    </div>
    <p style="color:var(--sub);font-size:12.5px;margin:12px 0 0">超时未签到将记录一次违约并扣减 2 分信用分。</p>`,
    async () => {
      await api('/api/reservations', {method: 'POST', body: {seat_id: Number(id), slot_id: S.slot, day: S.day}});
      toast('预约成功，请按时到场签到');
      await renderBoard();
      await refreshCreditBadge();
    }, '确认预约');
}

// 刷新顶栏的信用分角标
async function refreshCreditBadge() {
  const me = await api('/api/me');
  if (me) { S.me = me; renderChrome(); }
}

/* ============================== 我的预约 ============================== */
// 我的预约：进行中的直接给操作按钮，历史记录分页
VIEWS.mine = async (root) => {
  if (!S.minePage) S.minePage = 1;
  const data = await api('/api/reservations/mine?page=' + S.minePage);
  const live = data.live;
  const history = data.history;
  root.innerHTML = `
    <div class="page-head"><div><h1>我的预约</h1><p>进行中 ${live.length} 条，历史 ${data.total} 条，信用分 ${data.credit}</p></div>
      <button class="btn" id="go-book">去预约</button></div>
    <section class="card" style="margin-bottom:16px">
      <h3>进行中 <span class="hint">待签到与使用中的预约</span></h3>
      <div id="live"></div>
    </section>
    <section class="card">
      <h3>历史记录 <span class="hint">共 ${data.total} 条，第 ${data.page} / ${data.pages} 页</span></h3>
      <div id="history"></div>
      <div class="pager" id="pager"></div>
    </section>`;
  $('#go-book').onclick = () => go('home');

  const line = (r, ops) => `<div class="res">
      <div class="time">${r.day.slice(5)}<br>${esc(r.slot_name)}<br><span style="font-size:11px">${r.start_time}</span></div>
      <div class="main"><b>${esc(r.room_name)} · ${esc(r.seat_code)}</b>
        <small>${esc(r.building_name)} ${r.floor}F · ${esc(r.zone)}${r.power ? ' · 带电源' : ''}</small></div>
      <span class="badge b-${r.status}">${STATUS_CN[r.status]}</span>
      <div class="ops">${ops}</div></div>`;

  const nowMs = Date.now();
  const localDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const todayKey = localDay(new Date());
  const timing = (r) => {
    const start = new Date(`${r.day}T${r.start_time}:00`).getTime();
    return {started: nowMs >= start, open: nowMs >= start - 600000 && nowMs <= start + 900000, start};
  };
  const opsOf = (r) => {
    const b = [];
    if (r.status === 'booked') {
      const t = timing(r);
      if (t.open) {
        b.push(`<button class="btn sm primary" data-act="checkin" data-id="${r.id}">签到</button>`);
      } else if (!t.started) {
        const openAt = new Date(t.start - 600000);
        const hhmm = `${String(openAt.getHours()).padStart(2, '0')}:${String(openAt.getMinutes()).padStart(2, '0')}`;
        const dayText = r.day === todayKey ? hhmm : `${r.day.slice(5)} ${hhmm}`;
        b.push(`<span class="wait">${dayText} 开放签到</span>`);
      }
      if (!t.started) {
        b.push(`<button class="btn sm" data-act="move" data-id="${r.id}">换座</button>`);
        b.push(`<button class="btn sm danger" data-act="cancel" data-id="${r.id}">取消</button>`);
      }
    }
    if (r.status === 'checked') b.push(`<button class="btn sm" data-act="checkout" data-id="${r.id}">签退</button>`);
    return b.join('');
  };
  $('#live').innerHTML = live.length ? live.map((r) => line(r, opsOf(r))).join('') :
    '<div class="empty">暂无进行中的预约</div>';
  $('#history').innerHTML = history.length ? history.map((r) => line(r, '')).join('') :
    '<div class="empty">暂无历史记录</div>';

  const pager = $('#pager');
  if (data.pages > 1) {
    pager.innerHTML = `<button class="btn sm" id="pg-prev"${data.page <= 1 ? ' disabled' : ''}>上一页</button>
      <span>${data.page} / ${data.pages}</span>
      <button class="btn sm" id="pg-next"${data.page >= data.pages ? ' disabled' : ''}>下一页</button>`;
    $('#pg-prev').onclick = () => { S.minePage = data.page - 1; VIEWS.mine(root); };
    $('#pg-next').onclick = () => { S.minePage = data.page + 1; VIEWS.mine(root); };
  } else {
    pager.innerHTML = '';
  }

  const moveSheet = async (r) => {
    const data = await api(`/api/board?room_id=${r.room_id}&slot_id=${r.slot_id}&day=${r.day}`);
    let picked = 0;
    sheet('换座', `${r.day} · ${esc(r.slot_name)} ${r.start_time}–${r.end_time} · ${esc(r.room_name)}`,
      `<p style="margin:0 0 10px;color:var(--sub);font-size:12.5px">在同一时段、同一自习室内调整座位，原座位立即释放。</p>
       <div class="seatmap" id="mv-map">${data.seats.map((s) => {
        const mine = s.state === 'occupied' && s.owner_id === S.me.id;
        return `<div class="seat ${mine ? 'mine' : s.state}" data-id="${s.id}" data-code="${esc(s.code)}"
          data-state="${s.state}" title="${esc(s.code)} · ${esc(s.zone)}"><b>${esc(s.code)}</b><span>${esc(s.zone)}</span></div>`;
      }).join('')}</div>
       <p class="hint" id="mv-tip" style="margin:10px 0 0">当前座位 ${esc(r.seat_code)}，点击白色座位选择新座位。</p>`,
      async () => {
        if (!picked) { toast('请先点击一个空闲座位', true); return false; }
        await api(`/api/reservations/${r.id}/move`, {method: 'POST', body: {seat_id: picked}});
        toast('换座成功，座位已更新');
        await VIEWS.mine(root);
      }, '确认换座');
    $$('#mv-map .seat').forEach((el) => el.onclick = () => {
      if (el.classList.contains('mine')) { toast('这是当前座位', true); return; }
      if (el.dataset.state !== 'free') { toast('该座位不可选', true); return; }
      picked = Number(el.dataset.id);
      $$('#mv-map .seat').forEach((x) => x.classList.remove('sel'));
      el.classList.add('sel');
      $('#mv-tip').textContent = '已选择 ' + el.dataset.code;
    });
  };

  $$('[data-act]').forEach((el) => el.onclick = async () => {
    const id = el.dataset.id, act = el.dataset.act;
    if (act === 'move') {
      const target = live.find((r) => r.id === Number(id));
      if (target) await moveSheet(target);
      return;
    }
    const names = {checkin: '签到', checkout: '签退', cancel: '取消预约'};
    if (act === 'cancel' && !confirm('确定取消该预约？取消后座位将立即释放。')) return;
    try {
      await api(`/api/reservations/${id}/${act}`, {method: 'POST'});
      toast(names[act] + '成功');
      await VIEWS.mine(root);
      await refreshCreditBadge();
    } catch (e) { toast(e.message, true); }
  });
};

/* ============================== 信用中心 ============================== */
// 信用中心：信用分、履约概览、违约明细
VIEWS.credit = async (root) => {
  const data = await api('/api/reservations/mine?size=5');
  const score = data.credit;
  const level = score >= 90 ? ['信用优良', '#2c7a5a'] : score >= 75 ? ['信用良好', '#1d8d78']
    : score >= 60 ? ['信用受限', '#b9801f'] : ['预约已暂停', '#bf4a41'];
  const total = data.summary.all_count;
  const done = data.summary.done;
  const miss = data.summary.missed;
  const percent = score;
  root.innerHTML = `
    <div class="page-head"><div><h1>信用中心</h1><p>爽约一次扣 2 分，低于 60 分暂停预约权限</p></div></div>
    <div class="grid grid-2" style="grid-template-columns:.9fr 1.1fr;margin-bottom:16px">
      <section class="card" style="display:flex;flex-direction:column;align-items:center;padding:26px">
        <svg viewBox="0 0 200 132" style="width:210px">
          <path d="M20 110 A80 80 0 0 1 180 110" fill="none" stroke="#eef2f1" stroke-width="14"/>
          <path d="M20 110 A80 80 0 0 1 180 110" fill="none" stroke="${level[1]}" stroke-width="14"
            stroke-dasharray="${percent * 2.51} 251" stroke-linecap="round"/>
          <text x="100" y="96" text-anchor="middle" font-size="38" font-weight="700" fill="#1b2b29">${score}</text>
          <text x="100" y="118" text-anchor="middle" font-size="12" fill="#8b9a96">信用分</text>
        </svg>
        <span class="badge" style="background:${level[1]}18;color:${level[1]}">${level[0]}</span>
      </section>
      <section class="card">
        <h3>履约概览</h3>
        <div class="grid grid-3" style="gap:10px">
          <div class="kpi"><span class="label">累计预约</span><span class="val">${total}</span></div>
          <div class="kpi"><span class="label">正常完成</span><span class="val" style="color:var(--ok)">${done}</span></div>
          <div class="kpi"><span class="label">违约次数</span><span class="val" style="color:var(--danger)">${miss}</span></div>
        </div>
        <p style="color:var(--sub);font-size:12.5px;margin:14px 0 0">
          履约率 ${(done + miss) ? ((done / (done + miss)) * 100).toFixed(1) : '0.0'}%（已完成 / 已完成与爽约之和）。信用分低于 60 分时，
          数据库触发器会直接拒绝新的预约请求。</p>
      </section>
    </div>
    <section class="card">
      <h3>违约明细 <span class="hint">由触发器自动写入</span></h3>
      <div id="vio"></div>
    </section>`;
  $('#vio').innerHTML = data.violations.length ? data.violations.map((v) => `
      <div class="res"><div class="time">${String(v.created_at).slice(5, 10)}<br><span style="font-size:11px">${String(v.created_at).slice(11, 16)}</span></div>
        <div class="main"><b>${v.type === 'absent' ? '超时未签到' : '其他违规'}</b><small>${esc(v.reason)}${v.day ? ' · ' + v.day.slice(5) + ' ' + esc(v.slot_name || '') : ''}</small></div>
        <span class="badge b-missed">-${v.points} 分</span></div>`).join('') : '<div class="empty">暂无违约记录，继续保持</div>';
};

/* ============================== 意见反馈 ============================== */
// 意见反馈：提交评价，也能看到管理员的回复
VIEWS.feedback = async (root) => {
  const data = await api('/api/feedback');
  root.innerHTML = `
    <div class="page-head"><div><h1>意见反馈</h1><p>对自习室环境与设施提出建议，管理员会在后台回复</p></div></div>
    <div class="grid grid-2" style="grid-template-columns:.85fr 1.15fr">
      <section class="card">
        <h3>提交反馈</h3>
        <div class="field"><label>自习室</label><select id="fb-room">
          ${data.rooms.map((r) => `<option value="${r.id}">${esc(r.building_name)} · ${esc(r.name)}</option>`).join('')}
        </select></div>
        <div class="field"><label>满意度评分</label><select id="fb-rating">
          <option value="5">5 分 · 非常满意</option><option value="4">4 分 · 满意</option>
          <option value="3">3 分 · 一般</option><option value="2">2 分 · 有待改进</option>
          <option value="1">1 分 · 不满意</option></select></div>
        <div class="field"><label>反馈内容</label><textarea id="fb-text" placeholder="5–300 字，请描述具体问题或建议"></textarea></div>
        <button class="btn primary" style="width:100%" id="fb-submit">提交反馈</button>
      </section>
      <section class="card"><h3>我的反馈 <span class="hint">${data.items.length} 条</span></h3><div id="fb-list"></div></section>
    </div>`;
  $('#fb-list').innerHTML = data.items.length ? data.items.map((f) => `
      <div style="padding:12px 0;border-bottom:1px solid var(--line)">
        <div style="display:flex;gap:8px;align-items:center;margin-bottom:4px">
          <b style="font-size:13px">${esc(f.room_name)}</b>
          <span style="color:var(--gold)">${'★'.repeat(f.rating)}${'☆'.repeat(5 - f.rating)}</span>
          <span class="badge ${f.status === 'replied' ? 'b-done' : 'b-booked'}" style="margin-left:auto">${f.status === 'replied' ? '已回复' : '待处理'}</span>
        </div>
        <div style="color:var(--sub);font-size:12.5px">${esc(f.content)}</div>
        ${f.reply ? `<div style="margin-top:6px;padding:8px 10px;background:var(--brand-soft);border-radius:8px;font-size:12.5px">
          <b>管理员回复：</b>${esc(f.reply)}</div>` : ''}
      </div>`).join('') : '<div class="empty">还没有提交过反馈</div>';
  $('#fb-submit').onclick = async () => {
    try {
      await api('/api/feedback', {method: 'POST', body: {
        room_id: Number($('#fb-room').value), rating: Number($('#fb-rating').value), content: $('#fb-text').value.trim(),
      }});
      toast('反馈已提交');
      await VIEWS.feedback(root);
    } catch (e) { toast(e.message, true); }
  };
};

/* ============================== 通知公告 ============================== */
// 通知公告
VIEWS.notices = async (root) => {
  const rows = await api('/api/notices');
  root.innerHTML = `<div class="page-head"><div><h1>通知公告</h1><p>共 ${rows.length} 条</p></div></div>
    <div class="grid" id="nl"></div>`;
  $('#nl').innerHTML = rows.map((n) => `<section class="card">
      <h3>${esc(n.title)} <span class="hint">${String(n.created_at).slice(0, 16).replace('T', ' ')} · ${esc(n.author)}</span></h3>
      <p style="margin:0;color:var(--sub);font-size:13px;line-height:1.9;white-space:pre-wrap">${esc(n.body)}</p>
    </section>`).join('') || '<div class="empty">暂无公告</div>';
};

/* ============================== 管理端：看板 ============================== */
// 管理端看板：指标卡加四张统计图
VIEWS.dash = async (root) => {
  const d = await api('/api/admin/dashboard');
  const o = d.overview;
  root.innerHTML = `
    <div class="page-head"><div><h1>运营看板</h1><p>实时统计与近 30 天履约分析</p></div>
      <div class="toolbar" style="margin:0">
        <button class="btn" id="exp">导出预约 CSV</button>
        <button class="btn" id="bak">导出数据库备份</button>
      </div></div>
    <div class="grid grid-5" style="margin-bottom:16px">
      <div class="card tight kpi"><span class="label">今日预约</span><span class="val">${o.today_booked}<small>笔</small></span><span class="foot">容量 ${o.capacity_today} 座次</span></div>
      <div class="card tight kpi"><span class="label">当前上座率</span><span class="val">${o.today_usage}<small>%</small></span><span class="foot">${o.now_slot ? o.now_slot + '时段' : '非开放时段'} · 在馆 ${o.in_use} 人</span></div>
      <div class="card tight kpi"><span class="label">30 天履约率</span><span class="val">${o.attend_rate}<small>%</small></span><span class="foot">到馆 ${o.attended_30d} 次</span></div>
      <div class="card tight kpi"><span class="label">30 天爽约</span><span class="val" style="color:var(--danger)">${o.missed_30d}<small>次</small></span><span class="foot">取消 ${o.cancelled_30d} 次</span></div>
      <div class="card tight kpi"><span class="label">活跃学生</span><span class="val">${o.active_students}<small>人</small></span><span class="foot">待处理反馈 ${o.pending_feedback}</span></div>
    </div>
    <section class="card" style="margin-bottom:16px">
      <h3>近 14 天预约趋势 <span class="hint">上方折线为预约总量，下方折线为实际到馆（今日截至当前）</span></h3>
      <div id="ch-trend"></div>
    </section>
    <div class="grid grid-2" style="margin-bottom:16px">
      <section class="card"><h3>自习室使用率 <span class="hint">近 30 天</span></h3><div id="ch-rooms"></div></section>
      <section class="card"><h3>时段热度 <span class="hint">近 30 天预约量</span></h3><div id="ch-slots"></div></section>
    </div>
    <div class="grid grid-2">
      <section class="card"><h3>信用分分布</h3><div id="ch-credit"></div></section>
      <section class="card"><h3>预约达人 TOP 10 <span class="hint">按预约总量</span></h3><div id="rk-users"></div></section>
    </div>`;

  $('#exp').onclick = () => { location.href = '/api/admin/export.csv?days=30'; };
  $('#bak').onclick = () => { location.href = '/api/admin/backup.sql'; };

  svgLine($('#ch-trend'), d.trend, [
    {key: 'total', name: '预约总量', color: '#c9a227'},
    {key: 'attended', name: '实际到馆', color: '#1d8d78'},
  ], {height: 220});
  svgBars($('#ch-rooms'), d.rooms.map((r) => ({...r, label: r.room_name.replace('空间', '')})), 'usage', 'label', '#1d8d78',
    {sub: (r) => `${r.total} 次`, pct: true});
  svgBars($('#ch-slots'), d.slots.map((s) => ({...s, label: s.slot_name})), 'total', 'label', '#4aa89a',
    {sub: (r) => `履约 ${r.attend_rate}%`});
  svgDonut($('#ch-credit'), d.violations.credit_band.map((c) => ({label: c.band, n: c.n})));
  rankList($('#rk-users'), d.violations.top_users.map((u) => ({...u, name: u.name})), 'name', 'n',
    (u) => `${u.n} 次`);
};

/* ============================== 管理端：预约管理 ============================== */
// 管理端预约管理：多条件筛选，支持强制签到、标记完成、强制取消
VIEWS.resv = async (root) => {
  const cat = await api('/api/catalog');
  const todayISO = isoOf(new Date());
  let page = 1;
  root.innerHTML = `
    <div class="page-head"><div><h1>预约管理</h1><p>查询、强制签到、取消与结束预约</p></div></div>
    <div class="toolbar">
      <input type="text" id="f-kw" placeholder="搜索姓名 / 学号 / 座位号" style="max-width:240px">
      <select id="f-status" style="max-width:150px">
        <option value="">全部状态</option><option value="booked">待签到</option><option value="checked">使用中</option>
        <option value="done">已完成</option><option value="cancelled">已取消</option><option value="missed">已爽约</option>
      </select>
      <select id="f-room" style="max-width:190px"><option value="">全部自习室</option>
        ${cat.rooms.map((r) => `<option value="${r.id}">${esc(r.name)}</option>`).join('')}</select>
      <input type="date" id="f-day" title="按日期筛选" style="max-width:150px">
      <button class="btn primary" id="f-go">查询</button>
      <button class="btn ghost" id="f-reset">重置</button>
    </div>
    <div class="pager" id="f-pager" style="margin-bottom:10px"></div>
    <div class="table-wrap"><div id="tbl"></div></div>`;
  const load = async () => {
    const params = new URLSearchParams({page: String(page), size: '20'});
    if ($('#f-kw').value.trim()) params.set('keyword', $('#f-kw').value.trim());
    if ($('#f-status').value) params.set('status', $('#f-status').value);
    if ($('#f-room').value) params.set('room_id', $('#f-room').value);
    if ($('#f-day').value.trim()) params.set('day', $('#f-day').value.trim());
    const data = await api('/api/admin/reservations?' + params.toString());
    const rows = data.items;
    $('#tbl').innerHTML = rows.length ? `<table><thead><tr>
        <th>日期</th><th>时段</th><th>自习室</th><th>座位</th><th>学生</th><th>学号</th><th>状态</th><th>操作</th>
      </tr></thead><tbody>${rows.map((r) => `<tr>
        <td>${r.day}</td><td>${esc(r.slot_name)} ${r.start_time}</td><td>${esc(r.room_name)}</td><td>${esc(r.seat_code)}</td>
        <td>${esc(r.user_name)}</td><td>${esc(r.student_no || '-')}</td><td><span class="badge b-${r.status}">${STATUS_CN[r.status]}</span></td>
        <td>${r.status === 'booked' ? `${r.day === todayISO
              ? `<button class="btn sm primary" data-a="checkin" data-id="${r.id}">强制签到</button>`
              : '<span class="hint">仅当日可强制签到</span>'}
              <button class="btn sm danger" data-a="cancel" data-id="${r.id}">取消</button>` :
              r.status === 'checked' ? `<button class="btn sm" data-a="complete" data-id="${r.id}">标记完成</button>
              <button class="btn sm danger" data-a="cancel" data-id="${r.id}">取消</button>` : '-'}</td></tr>`).join('')}
      </tbody></table>` : '<div class="empty">没有符合条件的预约</div>';
    $('#f-pager').innerHTML = `<span>共 ${data.total} 条 · 第 ${data.page}/${data.pages} 页</span>
      <div><button class="btn sm" id="pg-prev"${data.page <= 1 ? ' disabled' : ''}>上一页</button>
      <button class="btn sm" id="pg-next"${data.page >= data.pages ? ' disabled' : ''}>下一页</button></div>`;
    $('#pg-prev').onclick = () => { page = Math.max(1, page - 1); load(); };
    $('#pg-next').onclick = () => { page += 1; load(); };
    $$('[data-a]').forEach((el) => el.onclick = async () => {
      try {
        await api(`/api/admin/reservations/${el.dataset.id}/${el.dataset.a}`, {method: 'POST'});
        toast('操作成功');
        await load();
      } catch (e) { toast(e.message, true); }
    });
  };
  $('#f-go').onclick = () => { page = 1; load(); };
  $('#f-reset').onclick = () => { $('#f-kw').value = ''; $('#f-status').value = ''; $('#f-room').value = ''; $('#f-day').value = ''; page = 1; load(); };
  $('#f-kw').onkeydown = (e) => { if (e.key === 'Enter') { page = 1; load(); } };
  await load();
};

/* ============================== 管理端：自习室与座位 ============================== */
// 管理端自习室与座位：楼栋、自习室、座位三级维护
VIEWS.rooms = async (root) => {
  const data = await api('/api/admin/rooms');
  root.innerHTML = `
    <div class="page-head"><div><h1>自习室管理</h1><p>维护教学楼、自习室与座位资源</p></div>
      <button class="btn primary" id="add-room">新增自习室</button></div>
    <div class="grid grid-2" style="grid-template-columns:1fr 1fr;margin-bottom:16px">
      <section class="card"><h3>教学楼 <span class="hint">${data.buildings.length} 栋</span></h3><div id="bl"></div>
        <button class="btn sm" style="margin-top:12px" id="add-building">新增教学楼</button></section>
      <section class="card"><h3>资源概览</h3>
        <div class="grid grid-2" style="gap:10px">
          <div class="kpi"><span class="label">自习室</span><span class="val">${data.rooms.length}</span></div>
          <div class="kpi"><span class="label">在册座位</span><span class="val">${data.rooms.reduce((a, r) => a + r.seat_total, 0)}</span></div>
          <div class="kpi"><span class="label">启用座位</span><span class="val">${data.rooms.reduce((a, r) => a + r.seat_active, 0)}</span></div>
          <div class="kpi"><span class="label">停用座位</span><span class="val">${data.rooms.reduce((a, r) => a + r.seat_total - r.seat_active, 0)}</span></div>
        </div></section>
    </div>
    <div class="table-wrap"><div id="rt"></div></div>`;
  $('#bl').innerHTML = data.buildings.map((b) => `<div class="res" style="padding:9px 0">
      <div class="main"><b style="font-size:13px">${esc(b.name)}</b><small>${esc(b.campus)} · ${b.room_count} 间自习室</small></div>
      <span class="badge ${b.active ? 'b-done' : 'b-cancelled'}">${b.active ? '启用' : '停用'}</span>
      <div class="ops"><button class="btn sm" data-btoggle="${b.id}">${b.active ? '停用' : '启用'}</button>
        <button class="btn sm" data-bedit="${b.id}">编辑</button>
        <button class="btn sm danger" data-bdel="${b.id}">删除</button></div></div>`).join('');
  $('#rt').innerHTML = `<table><thead><tr><th>自习室</th><th>教学楼</th><th>楼层</th><th>座位（启用/总数）</th><th>状态</th><th>操作</th></tr></thead>
    <tbody>${data.rooms.map((r) => `<tr>
      <td><b>${esc(r.name)}</b><br><small style="color:var(--sub)">${esc(r.description)}</small></td>
      <td>${esc(r.building_name)}</td><td>${r.floor}F</td>
      <td>${r.seat_active}/${r.seat_total}</td>
      <td><span class="badge ${r.active ? 'b-done' : 'b-cancelled'}">${r.active ? '开放' : '停用'}</span></td>
      <td><button class="btn sm" data-rtoggle="${r.id}">${r.active ? '停用' : '启用'}</button>
          <button class="btn sm" data-edit="${r.id}">编辑</button>
          <button class="btn sm" data-seat="${r.id}">座位</button>
          <button class="btn sm danger" data-del="${r.id}">删除</button></td></tr>`).join('')}</tbody></table>`;

  const roomById = (id) => data.rooms.find((r) => r.id === Number(id));
  $('#add-room').onclick = () => roomForm(data.buildings, null, root);
  const buildingForm = (building) => sheet(building ? '编辑教学楼' : '新增教学楼', '填写名称与所属校区', `
      <div class="field"><label>名称</label><input type="text" id="b-name" value="${building ? esc(building.name) : ''}" placeholder="如 格致楼"></div>
      <div class="field"><label>校区</label><input type="text" id="b-campus" value="${building ? esc(building.campus) : ''}" placeholder="如 望江校区"></div>`,
    async () => {
      await api('/api/admin/buildings', {method: 'POST', body: {
        id: building ? building.id : null, name: $('#b-name').value.trim(), campus: $('#b-campus').value.trim(),
      }});
      toast(building ? '已保存' : '已新增教学楼'); await VIEWS.rooms(root);
    });
  $('#add-building').onclick = () => buildingForm(null);
  $$('[data-btoggle]').forEach((el) => el.onclick = async () => {
    const b = data.buildings.find((x) => x.id === Number(el.dataset.btoggle));
    if (!b) return;
    if (b.active && !confirm('停用后该教学楼下的自习室不再对学生开放，确定停用？')) return;
    try {
      await api('/api/admin/buildings', {method: 'POST', body: {
        id: b.id, name: b.name, campus: b.campus, active: !b.active,
      }});
      toast(b.active ? '已停用' : '已启用'); await VIEWS.rooms(root);
    } catch (e) { toast(e.message, true); }
  });
  $$('[data-bedit]').forEach((el) => el.onclick = () =>
    buildingForm(data.buildings.find((b) => b.id === Number(el.dataset.bedit))));
  $$('[data-bdel]').forEach((el) => el.onclick = async () => {
    if (!confirm('删除该教学楼？下面还有自习室时会拒绝删除。')) return;
    try {
      await api(`/api/admin/buildings/${el.dataset.bdel}`, {method: 'DELETE'});
      toast('已删除'); await VIEWS.rooms(root);
    } catch (e) { toast(e.message, true); }
  });
  $$('[data-rtoggle]').forEach((el) => el.onclick = async () => {
    const r = roomById(el.dataset.rtoggle);
    if (!r) return;
    if (r.active && !confirm('停用后该自习室不再出现在学生端，已有预约不受影响，确定停用？')) return;
    try {
      await api('/api/admin/rooms', {method: 'POST', body: {
        id: r.id, building_id: r.building_id, name: r.name, floor: r.floor,
        description: r.description, active: !r.active,
      }});
      toast(r.active ? '已停用' : '已启用'); await VIEWS.rooms(root);
    } catch (e) { toast(e.message, true); }
  });
  $$('[data-edit]').forEach((el) => el.onclick = () => roomForm(data.buildings, roomById(el.dataset.edit), root));
  $$('[data-seat]').forEach((el) => el.onclick = () => seatPanel(roomById(el.dataset.seat)));
  $$('[data-del]').forEach((el) => el.onclick = async () => {
    if (!confirm('删除该自习室及其全部座位？有历史预约的自习室会被拒绝删除，可改为停用。')) return;
    try {
      await api(`/api/admin/rooms/${el.dataset.del}`, {method: 'DELETE'});
      toast('已删除'); await VIEWS.rooms(root);
    } catch (e) { toast(e.message, true); }
  });
};

// 自习室的新增/编辑表单
function roomForm(buildings, room, root) {
  sheet(room ? '编辑自习室' : '新增自习室', '自习室归属教学楼，同楼内名称不可重复', `
    <div class="field"><label>所属教学楼</label><select id="r-b">${buildings.map((b) =>
      `<option value="${b.id}" ${room && room.building_id === b.id ? 'selected' : ''}>${esc(b.name)}（${esc(b.campus)}）</option>`).join('')}</select></div>
    <div class="inline"><div class="field"><label>名称</label><input type="text" id="r-n" value="${room ? esc(room.name) : ''}" placeholder="如 静读空间 A"></div>
      <div class="field"><label>楼层</label><input type="text" id="r-f" value="${room ? room.floor : 2}"></div></div>
    <div class="field"><label>描述</label><input type="text" id="r-d" value="${room ? esc(room.description) : ''}" placeholder="如 安静阅读 · 自然采光"></div>`,
    async () => {
      await api('/api/admin/rooms', {method: 'POST', body: {
        id: room ? room.id : null, building_id: Number($('#r-b').value), name: $('#r-n').value.trim(),
        floor: Number($('#r-f').value), description: $('#r-d').value.trim(),
      }});
      toast('已保存'); await VIEWS.rooms(root);
    });
}

// 座位面板：列出座位，支持单个维护和批量生成
async function seatPanel(room) {
  const seats = await api(`/api/admin/seats?room_id=${room.id}`);
  sheet(`${room.name} · 座位管理`, `共 ${seats.length} 个座位，带电源标记用于筛选提示`, `
    <div class="toolbar" style="margin-bottom:12px">
      <input type="text" id="s-code" placeholder="座位号 如 A01" style="max-width:130px">
      <select id="s-zone" style="max-width:110px"><option>靠窗</option><option>中间</option><option>内侧</option></select>
      <label class="chk"><input type="checkbox" id="s-power" checked>带电源</label>
      <button class="btn sm primary" id="s-add">添加</button>
    </div>
    <div class="toolbar" style="margin-bottom:12px">
      <input type="text" id="s-prefix" value="A" style="max-width:70px" placeholder="前缀">
      <input type="text" id="s-count" value="20" style="max-width:80px" placeholder="数量">
      <button class="btn sm" id="s-batch">批量生成</button>
    </div>
    <div class="table-wrap" style="max-height:300px"><div id="s-list"></div></div>`,
    async () => {}, '关闭',
    '<button class="btn ghost" id="s-refresh" style="margin-right:auto">刷新</button>');

  const draw = (rows) => {
    $('#s-list').innerHTML = rows.length ? `<table><thead><tr><th>座位</th><th>区域</th><th>电源</th><th>状态</th><th></th></tr></thead>
      <tbody>${rows.map((s) => `<tr><td>${esc(s.code)}</td><td>${esc(s.zone)}</td><td>${s.power ? '有' : '-'}</td>
        <td><span class="badge ${s.active ? 'b-done' : 'b-cancelled'}">${s.active ? '启用' : '停用'}</span></td>
        <td><button class="btn sm" data-st="${s.id}">${s.active ? '停用' : '启用'}</button>
            <button class="btn sm danger" data-sd="${s.id}">删除</button></td></tr>`).join('')}</tbody></table>` : '<div class="empty">暂无座位</div>';
    $$('[data-st]').forEach((el) => el.onclick = async () => {
      const s = rows.find((x) => x.id === Number(el.dataset.st));
      try {
        await api('/api/admin/seats', {method: 'POST', body: {id: s.id, room_id: room.id, code: s.code, zone: s.zone, power: !!s.power, active: !s.active}});
        await refreshSeats();
      } catch (e) { toast(e.message, true); }
    });
    $$('[data-sd]').forEach((el) => el.onclick = async () => {
      if (!confirm('删除该座位？有历史预约的座位会被拒绝删除，可改为停用。')) return;
      try { await api(`/api/admin/seats/${el.dataset.sd}`, {method: 'DELETE'}); await refreshSeats(); }
      catch (e) { toast(e.message, true); }
    });
  };
  const refreshSeats = async () => { const rows = await api(`/api/admin/seats?room_id=${room.id}`); draw(rows); };
  draw(seats);
  $('#s-add').onclick = async () => {
    try {
      await api('/api/admin/seats', {method: 'POST', body: {room_id: room.id, code: $('#s-code').value.trim().toUpperCase(), zone: $('#s-zone').value, power: $('#s-power').checked}});
      $('#s-code').value = '';
      await refreshSeats(); toast('已添加座位');
    } catch (e) { toast(e.message, true); }
  };
  $('#s-batch').onclick = async () => {
    try {
      const r = await api('/api/admin/seats/batch', {method: 'POST', body: {room_id: room.id, count: Number($('#s-count').value), prefix: $('#s-prefix').value.trim().toUpperCase()}});
      await refreshSeats(); toast(`已生成 ${r.created} 个座位`);
    } catch (e) { toast(e.message, true); }
  };
  $('#s-refresh').onclick = refreshSeats;
}

/* ============================== 管理端：用户管理 ============================== */
// 管理端用户管理：启停用账号、调整信用分
VIEWS.users = async (root) => {
  root.innerHTML = `
    <div class="page-head"><div><h1>用户管理</h1><p>启用停用账号、调整信用分</p></div></div>
    <div class="toolbar"><input type="text" id="u-kw" placeholder="搜索姓名 / 账号 / 学号" style="max-width:260px">
      <button class="btn primary" id="u-go">查询</button></div>
    <div class="table-wrap"><div id="ul"></div></div>`;
  const load = async () => {
    const kw = $('#u-kw').value.trim();
    const rows = await api('/api/admin/users' + (kw ? '?keyword=' + encodeURIComponent(kw) : ''));
    $('#ul').innerHTML = `<table><thead><tr><th>姓名</th><th>账号</th><th>学号</th><th>角色</th><th>信用分</th><th>预约</th><th>违约</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>${rows.map((u) => `<tr>
        <td>${esc(u.name)}</td><td>${esc(u.username)}</td><td>${esc(u.student_no || '-')}</td>
        <td>${u.role === 'admin' ? '管理员' : '学生'}</td>
        <td><b style="color:${u.credit_score < 60 ? 'var(--danger)' : u.credit_score < 75 ? 'var(--warn)' : 'var(--ok)'}">${u.credit_score}</b></td>
        <td class="num">${u.res_count}</td><td class="num">${u.vio_count}</td>
        <td><span class="badge ${u.active ? 'b-done' : 'b-missed'}">${u.active ? '正常' : '停用'}</span></td>
        <td>${u.role === 'admin' ? '-' :
          `<button class="btn sm" data-credit="${u.id}" data-score="${u.credit_score}">调整信用分</button>
           <button class="btn sm ${u.active ? 'danger' : ''}" data-toggle="${u.id}" data-active="${u.active ? 1 : 0}">${u.active ? '停用' : '启用'}</button>`}</td>
      </tr>`).join('')}</tbody></table>`;
    $$('[data-toggle]').forEach((el) => el.onclick = async () => {
      if (el.dataset.active === '1' && !confirm('停用后该学生不能登录、预约和签到，确定停用？')) return;
      try {
        await api(`/api/admin/users/${el.dataset.toggle}`, {method: 'POST', body: {active: el.dataset.active === '0'}});
        toast('已更新'); await load();
      } catch (e) { toast(e.message, true); }
    });
    $$('[data-credit]').forEach((el) => el.onclick = () => sheet('调整信用分', '0–100 分，低于 60 分暂停预约权限', `
        <div class="field"><label>信用分</label><input type="text" id="c-score" value="${el.dataset.score}"></div>`,
      async () => {
        await api(`/api/admin/users/${el.dataset.credit}`, {method: 'POST', body: {credit_score: Number($('#c-score').value)}});
        toast('已调整'); await load();
      }));
  };
  $('#u-go').onclick = load;
  $('#u-kw').onkeydown = (e) => { if (e.key === 'Enter') load(); };
  await load();
};

/* ============================== 管理端：违约记录 ============================== */
// 管理端违约记录
VIEWS.viol = async (root) => {
  let page = 1;
  root.innerHTML = `<div class="page-head"><div><h1>违约记录</h1><p>由触发器在预约转为爽约时自动写入</p></div></div>
    <div class="pager" id="v-pager" style="margin-bottom:10px"></div>
    <div class="table-wrap"><div id="vt"></div></div>`;
  const load = async () => {
    const data = await api(`/api/admin/violations?page=${page}&size=20`);
    $('#vt').innerHTML = data.items.length ? `<table><thead><tr><th>时间</th><th>学生</th><th>学号</th><th>类型</th><th>扣分</th><th>原因</th><th>预约</th><th>当前信用分</th></tr></thead>
      <tbody>${data.items.map((v) => `<tr>
        <td>${String(v.created_at).slice(0, 16).replace('T', ' ')}</td>
        <td>${esc(v.name)}</td><td>${esc(v.student_no || '-')}</td>
        <td>${v.type === 'absent' ? '超时未签到' : '其他违规'}</td>
        <td class="num">-${v.points}</td><td>${esc(v.reason)}</td>
        <td>${v.day ? v.day + ' ' + esc(v.slot_name || '') + ' ' + esc(v.room_name || '') : '-'}</td>
        <td><b style="color:${v.credit_score < 60 ? 'var(--danger)' : 'var(--ok)'}">${v.credit_score}</b></td></tr>`).join('')}</tbody></table>`
      : '<div class="empty">暂无违约记录</div>';
    $('#v-pager').innerHTML = `<span>共 ${data.total} 条 · 第 ${data.page}/${data.pages} 页</span>
      <div><button class="btn sm" id="v-prev"${data.page <= 1 ? ' disabled' : ''}>上一页</button>
      <button class="btn sm" id="v-next"${data.page >= data.pages ? ' disabled' : ''}>下一页</button></div>`;
    $('#v-prev').onclick = () => { page = Math.max(1, page - 1); load(); };
    $('#v-next').onclick = () => { page += 1; load(); };
  };
  await load();
};

/* ============================== 管理端：反馈处理 ============================== */
// 管理端反馈处理：查看并回复
VIEWS.fback = async (root) => {
  const rows = await api('/api/admin/feedback');
  const pending = rows.filter((r) => r.status === 'pending');
  root.innerHTML = `<div class="page-head"><div><h1>反馈处理</h1><p>待处理 ${pending.length} 条 / 共 ${rows.length} 条</p></div></div>
    <div class="grid" id="fl"></div>`;
  $('#fl').innerHTML = rows.length ? rows.map((f) => `<section class="card">
      <h3>${esc(f.room_name)} <span class="hint">${esc(f.name)} · ${String(f.created_at).slice(0, 16).replace('T', ' ')}</span></h3>
      <div style="color:var(--gold);margin-bottom:6px">${'★'.repeat(f.rating)}${'☆'.repeat(5 - f.rating)}</div>
      <p style="margin:0 0 10px;font-size:13px;color:var(--sub)">${esc(f.content)}</p>
      ${f.reply ? `<div style="padding:9px 11px;background:var(--brand-soft);border-radius:9px;font-size:12.5px;margin-bottom:10px">
          <b>回复：</b>${esc(f.reply)}</div>` : ''}
      <div class="toolbar" style="margin:0">
        <span class="badge ${f.status === 'replied' ? 'b-done' : 'b-booked'}">${f.status === 'replied' ? '已回复' : '待处理'}</span>
        <button class="btn sm" data-reply="${f.id}" style="margin-left:auto">${f.status === 'replied' ? '修改回复' : '回复'}</button>
      </div></section>`).join('') : '<div class="empty">暂无反馈</div>';
  $$('[data-reply]').forEach((el) => el.onclick = () => sheet('回复反馈', '回复内容将展示给学生', `
      <div class="field"><label>回复内容</label><textarea id="rp-text" placeholder="2–300 字"></textarea></div>`,
    async () => {
      await api(`/api/admin/feedback/${el.dataset.reply}/reply`, {method: 'POST', body: {reply: $('#rp-text').value.trim()}});
      toast('已回复'); await VIEWS.fback(root);
    }, '提交回复'));
};

/* ============================== 管理端：公告管理 ============================== */
// 管理端公告管理
VIEWS.notice = async (root) => {
  const rows = await api('/api/admin/announcements');
  root.innerHTML = `<div class="page-head"><div><h1>公告管理</h1><p>共 ${rows.length} 条</p></div>
      <button class="btn primary" id="na">发布公告</button></div>
    <div class="grid" id="nl"></div>`;
  $('#nl').innerHTML = rows.map((n) => `<section class="card">
      <h3>${esc(n.title)} <span class="hint">${String(n.created_at).slice(0, 10)} · ${esc(n.author)}</span></h3>
      <p style="margin:0 0 10px;color:var(--sub);font-size:13px">${esc(n.body)}</p>
      <div class="toolbar" style="margin:0">
        <span class="badge ${n.active ? 'b-done' : 'b-cancelled'}">${n.active ? '展示中' : '已撤下'}</span>
        <button class="btn sm" data-en="${n.id}" style="margin-left:auto">编辑</button>
        ${n.active ? `<button class="btn sm danger" data-hide="${n.id}">撤下</button>` :
          `<button class="btn sm primary" data-show="${n.id}">重新发布</button>`}
      </div></section>`).join('') || '<div class="empty">暂无公告</div>';

  const form = (row) => sheet(row ? '编辑公告' : '发布公告', '标题 4–40 字，正文 10–500 字', `
      <div class="field"><label>标题</label><input type="text" id="an-t" value="${row ? esc(row.title) : ''}"></div>
      <div class="field"><label>正文</label><textarea id="an-b" style="min-height:120px">${row ? esc(row.body) : ''}</textarea></div>`,
    async () => {
      await api('/api/admin/announcements', {method: 'POST', body: {
        id: row ? row.id : null, title: $('#an-t').value.trim(), body: $('#an-b').value.trim(),
      }});
      toast('已保存'); await VIEWS.notice(root);
    }, row ? '保存' : '发布');
  $('#na').onclick = () => form(null);
  $$('[data-en]').forEach((el) => el.onclick = () => form(rows.find((x) => x.id === Number(el.dataset.en))));
  $$('[data-hide]').forEach((el) => el.onclick = async () => {
    try { await api(`/api/admin/announcements/${el.dataset.hide}`, {method: 'DELETE'}); toast('已撤下'); await VIEWS.notice(root); }
    catch (e) { toast(e.message, true); }
  });
  $$('[data-show]').forEach((el) => el.onclick = () => {
    const row = rows.find((x) => x.id === Number(el.dataset.show));
    if (!row) return;
    sheet('重新发布公告', '确认标题和正文后重新展示给学生', `
      <div class="field"><label>标题</label><input type="text" id="an-t" value="${esc(row.title)}"></div>
      <div class="field"><label>正文</label><textarea id="an-b" style="min-height:120px">${esc(row.body)}</textarea></div>`,
    async () => {
      await api('/api/admin/announcements', {method: 'POST', body: {
        id: row.id, title: $('#an-t').value.trim(), body: $('#an-b').value.trim(), active: true,
      }});
      toast('已重新发布'); await VIEWS.notice(root);
    }, '重新发布');
  });
};

/* ============================== 管理端：操作日志 ============================== */
const ACTION_CN = {
  login: '登录', register: '注册', create_reservation: '创建预约', checkin: '签到',
  checkout: '签退', cancel_reservation: '取消预约', save_room: '保存自习室', delete_room: '删除自习室',
  save_seat: '保存座位', batch_seats: '批量生成座位', delete_seat: '删除座位', save_building: '保存教学楼',
  toggle_user: '启停账号', adjust_credit: '调整信用分', reply_feedback: '回复反馈',
  publish_announcement: '发布公告', update_announcement: '编辑公告', hide_announcement: '撤下公告',
  create_feedback: '提交反馈', force_complete: '标记完成', export_csv: '导出 CSV',
  move_reservation: '换座',
};

// 管理端操作日志
VIEWS.logs = async (root) => {
  const rows = await api('/api/admin/logs');
  root.innerHTML = `<div class="page-head"><div><h1>操作日志</h1><p>最近 ${rows.length} 条审计记录</p></div></div>
    <div class="table-wrap" style="max-height:600px"><div id="lt"></div></div>`;
  $('#lt').innerHTML = rows.length ? `<table><thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>说明</th></tr></thead>
    <tbody>${rows.map((l) => `<tr>
      <td>${String(l.created_at).slice(0, 19).replace('T', ' ')}</td>
      <td>${esc(l.actor_name || '系统')}</td>
      <td>${esc(ACTION_CN[l.action] || l.action)}</td>
      <td style="color:var(--sub)">${esc(l.entity)}#${l.entity_id}</td>
      <td style="color:var(--sub)">${esc(l.detail)}</td></tr>`).join('')}</tbody></table>`
    : '<div class="empty">暂无日志</div>';
};

/* ============================== 启动 ============================== */
(async function init() {
  try {
    const me = await api('/api/me');
    if (me) { S.me = me; await boot(); }
    else renderLogin(location.hash === '#register' ? 'reg' : 'login');
  } catch (e) {
    toast(e.message || '无法连接服务', true);
    renderLogin(location.hash === '#register' ? 'reg' : 'login');
  }
  window.addEventListener('hashchange', () => {
    const v = location.hash.replace('#', '');
    if (v && v !== S.view && VIEWS[v]) go(v, true);
  });
})();
