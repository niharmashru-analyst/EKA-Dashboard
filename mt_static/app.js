/* CORMATE · Modern Trade — single front-end script.
 * Flow: check session -> login screen or app shell -> role-based navigation -> views.
 */
'use strict';

// ------------------------------------------------------------------ utilities
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const INR = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 });
const money = (v) => INR.format(Number(v || 0));
const num = (v) => Number(v || 0).toLocaleString('en-IN');
const sum = (arr, f) => arr.reduce((a, x) => a + Number(f(x) || 0), 0);

function moneyShort(v) {
  const n = Number(v || 0), a = Math.abs(n);
  if (a >= 1e7) return '₹' + (n / 1e7).toFixed(2) + ' Cr';
  if (a >= 1e5) return '₹' + (n / 1e5).toFixed(1) + ' L';
  if (a >= 1e3) return '₹' + (n / 1e3).toFixed(1) + 'K';
  return money(n);
}
function monthLabel(m) {
  if (!m) return '—';
  const [y, mo] = m.split('-').map(Number);
  return new Date(y, mo - 1, 1).toLocaleString('en-IN', { month: 'short', year: '2-digit' }).replace(' ', " '");
}
const monthRange = (arr) => (arr && arr.length ? `${monthLabel(arr[0])} – ${monthLabel(arr[arr.length - 1])}` : 'No completed months');
function fmtDateTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}
function normalize(s) {
  return String(s || '').toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
}
function toast(text, kind = 'ok', ms = 4500) {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = text;
  $('toast-host').appendChild(el);
  setTimeout(() => el.remove(), ms);
}
function setMsg(id, text, kind = '') {
  const el = $(id);
  el.className = 'message ' + kind;
  el.textContent = text || '';
}
function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

class ApiError extends Error {}
async function api(url, opts = {}) {
  const init = { credentials: 'same-origin', cache: 'no-store', ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || 'POST';
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(opts.json);
  }
  const r = await fetch(url, init);
  const d = await r.json().catch(() => ({}));
  if (r.status === 401 && state.session) { showLogin('Your session ended. Please sign in again.'); }
  if (!r.ok) throw new ApiError(d.error || `Request failed (${r.status})`);
  return d;
}

// Chart defaults: thin marks, recessive axes
const COLORS = { blue: '#2a78d6', blueSoft: 'rgba(42,120,214,.10)', gray: '#9aa3b2', grid: '#eef1f5', ink: '#52514e' };
const SEQ = ['#eef1f5', '#cde2fb', '#9ec5f4', '#5598e7', '#2a78d6', '#1c5cab', '#0d366b'];
if (window.Chart) {
  Chart.defaults.font.family = 'Inter, system-ui, sans-serif';
  Chart.defaults.font.size = 11;
  Chart.defaults.color = COLORS.ink;
  Chart.defaults.plugins.legend.display = false;
  Chart.defaults.maintainAspectRatio = false;
}
if (window.Chart && window.ChartDataLabels) {
  Chart.register(ChartDataLabels);
  Chart.defaults.set('plugins.datalabels', { display: false }); // each chart turns its labels on explicitly
}
const charts = {};
function drawChart(id, config) {
  if (!window.Chart || !$(id)) return;
  if (charts[id]) charts[id].destroy();
  charts[id] = new Chart($(id), config);
}
function hBar(id, labels, values, { fmt = num, onClick, colors } = {}) {
  drawChart(id, {
    type: 'bar',
    data: { labels, datasets: [{ data: values, backgroundColor: colors || COLORS.blue, borderRadius: 4, borderSkipped: 'start', barThickness: 14, maxBarThickness: 18 }] },
    options: {
      indexAxis: 'y',
      layout: { padding: { right: 8 } },
      scales: { x: { beginAtZero: true, grace: '18%', grid: { color: COLORS.grid }, ticks: { precision: 0, callback: (v) => fmt(v) } }, y: { grid: { display: false } } },
      plugins: {
        tooltip: { callbacks: { label: (c) => fmt(c.parsed.x) } },
        datalabels: { display: true, anchor: 'end', align: 'end', offset: 4, clamp: true, color: '#0f1b2d', font: { size: 11, weight: 600 }, formatter: (v) => fmt(v) },
      },
      onClick: onClick ? (e, items) => items.length && onClick(items[0].index) : undefined,
      onHover: (e, items) => { e.native.target.style.cursor = onClick && items.length ? 'pointer' : 'default'; },
    },
  });
}

// ------------------------------------------------------------------ state
const state = {
  session: null,
  sales: null,           // /api/data payload
  searchIndex: [],
  selected: null,
  compare: new Set(),
  vac: null,             // /api/vacancy payload
  vacSort: { key: 'vacancy', dir: -1 },
  vacFiltered: [],
  hrOutlets: [],
  lookup: null,          // current outlet in Vacancy Management
  admin: { requests: [], logs: [] },
  loaded: {},
};
const VIEWS = {
  sales: { title: 'Tertiary Analysis', eyebrow: 'Sales · tertiary (sell-out) performance', allowed: (s) => s.sales_access },
  dispatch: { title: 'Primary & Dispatch', eyebrow: 'Sales · dispatch tracker, primary = invoice value', allowed: (s) => s.dispatch_access },
  tester: { title: 'Tester Request', eyebrow: 'Sales · build a chain tester request from PO + requirement', allowed: (s) => s.tester_access },
  vacancy: { title: 'Vacancy Dashboard', eyebrow: 'HR · BA headcount & vacancies', allowed: (s) => s.vacancy_access },
  manage: { title: 'Vacancy Management', eyebrow: 'HR · submit vacancy updates', allowed: (s) => s.hr_edit },
  requests: { title: 'My Requests', eyebrow: 'HR · request tracking', allowed: (s) => s.hr_edit },
  cost: { title: 'Cost Analysis', eyebrow: 'HR · BA CTC vs sales & potential', allowed: (s) => s.cost_access },
  admin: { title: 'Admin Panel', eyebrow: 'Admin · approvals, audit & data', allowed: (s) => s.admin },
};

// ------------------------------------------------------------------ clock
function tickClock() {
  $('ist-clock').textContent = new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', hour12: true }).format(new Date()) + ' IST';
}
setInterval(tickClock, 15000);
tickClock();

// ------------------------------------------------------------------ auth
function showLogin() {
  // The platform login (email + OTP) lives at /login; there is no separate sign-in on this workspace any more.
  location.replace('/login?next=' + encodeURIComponent('/mt/'));
}

async function enterApp(s) {
  state.session = s;
  $('app-shell').classList.remove('hidden');
  const u = s.user || {};
  $('user-name').textContent = u.Name || '';
  $('user-avatar').textContent = (u.Name || '?').trim().charAt(0).toUpperCase();
  const PAGE_NAMES = { sales: 'Tertiary', vacancy: 'Vacancy', manage: 'Vacancy Mgmt', cost: 'Cost', dispatch: 'Primary', tester: 'Tester' };
  const roles = s.admin ? ['Admin · all pages'] : Object.entries(s.rights || {}).filter(([, v]) => v).map(([k, v]) => `${PAGE_NAMES[k]} ${v[0].toUpperCase()}${v.slice(1)}`);
  $('user-role').textContent = roles.join(' · ');
  Object.keys(VIEWS).forEach((v) => $('nav-' + v).classList.toggle('hidden', !VIEWS[v].allowed(s)));
  // show a group heading only when at least one page in that group is visible
  document.querySelectorAll('.nav-group').forEach((g) => {
    g.classList.toggle('hidden', !document.querySelector(`.nav-item[data-group="${g.dataset.group}"]:not(.hidden)`));
  });
  const fromHash = location.hash.replace('#', '');
  const first = Object.keys(VIEWS).find((v) => VIEWS[v].allowed(s));
  await showView(VIEWS[fromHash] && VIEWS[fromHash].allowed(s) ? fromHash : first);
  if (s.admin) refreshPendingBadge();
}

$('logout-btn').addEventListener('click', async () => {
  closeNav();
  try { await fetch('/mt/api/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
  location.replace('/logout');
});
$('switch-btn')?.addEventListener('click', () => { location.href = '/choose'; });

// ------------------------------------------------------------------ navigation
async function showView(view, opts = {}) {
  if (!VIEWS[view]) return;
  currentView = view;
  document.querySelectorAll('.view').forEach((el) => el.classList.toggle('hidden', el.id !== 'view-' + view));
  document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  $('page-title').textContent = VIEWS[view].title;
  $('page-eyebrow').textContent = VIEWS[view].eyebrow;
  if (location.hash !== '#' + view) history.replaceState(null, '', '#' + view);
  try {
    if (view === 'sales') await loadSales();
    if (view === 'vacancy') await loadVacancy(opts.reload);
    if (view === 'manage') await loadManage(opts.code);
    if (view === 'cost') await loadCost();
    if (view === 'dispatch') await loadDispatch();
    if (view === 'tester') await loadTester();
    if (view === 'requests') await loadMyRequests();
    if (view === 'admin') await loadAdmin();
  } catch (err) {
    if (!(err instanceof ApiError) || state.session) toast(err.message, 'error', 8000);
  }
  Object.entries(charts).forEach(([id, c]) => {
    if (c.canvas && c.canvas.isConnected) c.resize();
    else { c.destroy(); delete charts[id]; } // canvas was replaced (e.g. outlet profile) — drop the stale chart
  });
  if (view === 'vacancy' && map.instance) setTimeout(() => map.instance.invalidateSize(), 50);
}
document.querySelectorAll('.nav-item').forEach((b) => b.addEventListener('click', () => { closeNav(); showView(b.dataset.view); }));

// ---- mobile: sidebar slides in from the left
function setNav(open) {
  $('app-shell').classList.toggle('nav-open', open);
  $('menu-btn').setAttribute('aria-expanded', String(open));
  document.body.classList.toggle('no-scroll', open);
}
function closeNav() { setNav(false); }
$('menu-btn').addEventListener('click', () => setNav(!$('app-shell').classList.contains('nav-open')));
$('nav-backdrop').addEventListener('click', closeNav);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeNav(); });
window.addEventListener('resize', () => { if (window.innerWidth > 820) closeNav(); });

// ---- Refresh / sync button (all users)
let currentView = null;
$('refresh-btn').addEventListener('click', async () => {
  const btn = $('refresh-btn');
  if (btn.disabled) return;
  btn.disabled = true;
  btn.classList.add('loading');
  try {
    const d = await api('/mt/api/refresh', { method: 'POST' });
    state.loaded = {};
    state.vacLoadedAt = 0;
    if (state.session?.admin) refreshPendingBadge();
    await showView(currentView || location.hash.replace('#', ''), { reload: true });
    if (d.source_mode === 'seed') toast('Refreshed, but the live Excel still could not be loaded — showing sample data. ' + (d.source_error || ''), 'warn', 9000);
    else toast(`Data refreshed · ${d.source} · loaded ${fmtDateTime(d.updated)}${d.throttled ? ' (latest copy from the last minute)' : ''}`);
  } catch (e) {
    toast(e.message, 'error');
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
  }
});

let bannerDismissed = false;
function setSourceChip(source, updated, error, mode) {
  const chip = $('source-chip');
  chip.textContent = source ? `${source}${updated ? ' · loaded ' + fmtDateTime(updated) : ''}` : '';
  const warn = mode === 'seed' || /sample|unavailable|override|Uploaded/i.test(source || '');
  chip.classList.toggle('warn', warn);
  chip.title = error ? 'Why? ' + error : '';
  const showBanner = mode === 'seed' && !bannerDismissed;
  $('source-banner').classList.toggle('hidden', !showBanner);
  $('source-banner-text').textContent = error ? 'Reason: ' + error : '';
  $('source-banner-fix').classList.toggle('hidden', !state.session?.admin);
}
$('source-chip').onclick = () => { if ($('source-chip').classList.contains('warn')) { bannerDismissed = false; $('source-banner').classList.remove('hidden'); } };
$('source-banner-close').onclick = () => { bannerDismissed = true; $('source-banner').classList.add('hidden'); };
$('source-banner-fix').onclick = () => {
  showView('admin').then(() => document.querySelector('#admin-tabs .tab[data-tab="data"]').click());
};

// ================================================================== SALES
async function loadSales(force) {
  if (state.loaded.sales && !force) return renderSales();
  $('result-count').textContent = 'Loading outlets…';
  const d = await api('/mt/api/data');
  state.sales = d;
  state.searchIndex = d.outlets.map((o) => {
    const fields = {
      code: normalize(o.outlet_code), name: normalize(o.outlet_name), city: normalize(o.city), state: normalize(o.state),
      region: normalize(o.region), other: normalize([o.outlet_type, o.distributor, o.gt_mt, o.supervisor, o.ba_name, o.db_code, o.category].join(' ')),
    };
    const all = Object.values(fields).join(' ');
    return { o, fields, all, words: [...new Set(all.split(' ').filter((w) => w.length > 1))] };
  });
  fillSelect('f-region', uniq(d.outlets, 'region'));
  fillSelect('f-state', uniq(d.outlets, 'state'));
  fillSelect('f-city', uniq(d.outlets, 'city'));
  fillSelect('f-type', uniq(d.outlets, 'outlet_type'));
  state.loaded.sales = true;
  setSourceChip(d.source, d.updated, d.source_error, d.source_mode);
  renderSales();
}
const uniq = (rows, key) => [...new Set(rows.map((r) => r[key]).filter((v) => v && v !== '-'))].sort((a, b) => a.localeCompare(b));
function fillSelect(id, values) {
  const el = $(id), keep = el.value, first = el.options[0].outerHTML;
  el.innerHTML = first + values.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
  if (values.includes(keep)) el.value = keep;
}

// --- search: exact/prefix code match first; otherwise every word must match (typos tolerated)
function similarity(a, b) {
  if (a === b) return 1;
  const m = a.length, n = b.length;
  if (!m || !n) return 0;
  let prev = Array.from({ length: n + 1 }, (_, j) => j);
  for (let i = 1; i <= m; i++) {
    const cur = [i];
    for (let j = 1; j <= n; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    prev = cur;
  }
  return 1 - prev[n] / Math.max(m, n);
}
function scoreOutlet(entry, q, tokens) {
  const f = entry.fields;
  // Outlet-code style query: "OL0360", "ol 360", "0360", "360"
  const codeQ = q.replace(/\s+/g, '');
  if (/^(ol)?\d{2,}$/.test(codeQ)) {
    const digits = codeQ.replace(/^ol/, ''), codeDigits = f.code.replace(/^ol/, '');
    if (f.code === codeQ || codeDigits === digits || Number(codeDigits) === Number(digits)) return 1000;
    if (codeDigits.startsWith(digits) || f.code.startsWith(codeQ)) return 500;
    return 0;
  }
  let score = 0;
  for (const t of tokens) {
    let best = 0;
    if (f.name.split(' ').includes(t)) best = 30;
    else if (f.name.includes(t)) best = 22;
    else if ([f.city, f.state, f.region].some((x) => x.split(' ').includes(t))) best = 20;
    else if (entry.all.includes(t)) best = 12;
    else if (t.length >= 4) {
      const sim = Math.max(...entry.words.map((w) => similarity(t, w.slice(0, Math.max(t.length, 4) + 1))));
      if (sim >= 0.75) best = 8 * sim;
    }
    if (!best) return 0; // every word must match something
    score += best;
  }
  return score;
}

function salesFiltered() {
  const v = (id) => $(id).value;
  const [region, st, city, status, type, manned] = ['f-region', 'f-state', 'f-city', 'f-status', 'f-type', 'f-manned'].map(v);
  let rows = state.searchIndex.filter(({ o }) => (!region || o.region === region) && (!st || o.state === st) && (!city || o.city === city)
    && (!status || (o.status || '').toLowerCase() === status.toLowerCase()) && (!type || o.outlet_type === type) && (!manned || o.manned_cat === manned));
  const q = normalize($('search').value);
  let scored;
  if (q) {
    const tokens = q.split(' ').filter(Boolean);
    scored = rows.map((e) => ({ e, s: scoreOutlet(e, q, tokens) })).filter((x) => x.s > 0);
  } else {
    scored = rows.map((e) => ({ e, s: 0 }));
  }
  const sort = $('sort').value;
  const by = { code: (a, b) => a.e.o.outlet_code.localeCompare(b.e.o.outlet_code), l3: (a, b) => b.e.o.l3m_avg - a.e.o.l3m_avg,
    l6: (a, b) => b.e.o.l6m_avg - a.e.o.l6m_avg, last: (a, b) => b.e.o.last_month_sales - a.e.o.last_month_sales,
    relevance: (a, b) => b.s - a.s || (a.e.o.outlet_name || '').localeCompare(b.e.o.outlet_name || '') };
  scored.sort(by[sort] || by.relevance);
  return { all: rows.map((e) => e.o), list: scored.map((x) => x.e.o) };
}

function renderSales() {
  const d = state.sales;
  if (!d) return;
  const { all, list } = salesFiltered();
  // KPIs reflect the filters (not the search box) so they describe a segment
  const active = all.filter((o) => (o.status || '').toLowerCase() === 'active');
  const lastM = d.completed_months[d.completed_months.length - 1];
  const lastAch = sum(all, (o) => o.sales[lastM]?.ach), lastTgt = sum(all, (o) => o.sales[lastM]?.target);
  $('k-total').textContent = num(all.length);
  $('k-total-note').textContent = all.length === d.outlets.length ? 'All outlets in master' : `of ${num(d.outlets.length)} (filtered)`;
  $('k-active').textContent = num(active.length);
  $('k-active-note').textContent = `${num(all.length - active.length)} closed`;
  $('k-l3').textContent = moneyShort(sum(all, (o) => o.l3m_avg));
  $('k-l3-period').textContent = monthRange(d.l3m_period);
  $('k-l6').textContent = moneyShort(sum(all, (o) => o.l6m_avg));
  $('k-l6-period').textContent = monthRange(d.l6m_period);
  $('k-last').textContent = moneyShort(lastAch);
  $('k-last-note').textContent = `${monthLabel(lastM)} · ${lastTgt ? Math.round((lastAch / lastTgt) * 100) + '% of target' : 'no target'}`;
  renderTrend(all);
  renderOutletList(list);
  if (state.compare.size >= 2 && $('profile-panel').dataset.mode === 'compare') renderCompare();
  else renderProfile(state.selected ? d.outlets.find((o) => o.outlet_code === state.selected) : null);
}

function renderTrend(rows) {
  const months = state.sales.completed_months.slice(-18);
  const ach = months.map((m) => sum(rows, (o) => o.sales[m]?.ach));
  const tgt = months.map((m) => sum(rows, (o) => o.sales[m]?.target));
  $('trend-sub').textContent = `Target vs achievement · ${num(rows.length)} outlets · last ${months.length} completed months`;
  drawChart('trend-chart', lineConfig(months, ach, tgt));
}
function lineConfig(months, ach, tgt) {
  return {
    type: 'line',
    data: {
      labels: months.map(monthLabel),
      datasets: [
        { label: 'Achievement', data: ach, borderColor: COLORS.blue, backgroundColor: COLORS.blueSoft, fill: true, borderWidth: 2, cubicInterpolationMode: 'monotone', pointRadius: 0, pointHoverRadius: 5 },
        { label: 'Target', data: tgt, borderColor: COLORS.gray, borderDash: [5, 4], borderWidth: 2, fill: false, cubicInterpolationMode: 'monotone', pointRadius: 0, pointHoverRadius: 4 },
      ],
    },
    options: {
      interaction: { mode: 'index', intersect: false },
      layout: { padding: { top: 18, right: 30, left: 6 } },
      plugins: {
        datalabels: {
          display: 'auto', clamp: true, font: { size: 10, weight: 600 }, formatter: (v) => moneyShort(v).replace(' ', ''),
          color: (c) => (c.datasetIndex === 0 ? '#1c5cab' : '#6b778c'),
          align: (c) => { const o = c.chart.data.datasets[1 - c.datasetIndex]?.data[c.dataIndex] ?? 0; return c.dataset.data[c.dataIndex] >= o ? 'top' : 'bottom'; },
          offset: 4,
        },
        tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${money(c.parsed.y)}`,
        afterBody: (items) => { const a = items.find((i) => i.datasetIndex === 0), t = items.find((i) => i.datasetIndex === 1); return a && t && t.parsed.y ? `Achieved: ${Math.round((a.parsed.y / t.parsed.y) * 100)}%` : ''; } } } },
      scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 12 } }, y: { beginAtZero: true, grid: { color: COLORS.grid }, ticks: { callback: (v) => moneyShort(v) } } },
    },
  };
}

function renderOutletList(list) {
  const shown = list.slice(0, 200);
  const q = $('search').value.trim();
  $('result-count').textContent = list.length
    ? `${num(list.length)} outlet${list.length === 1 ? '' : 's'}${list.length > shown.length ? ` · showing first ${shown.length}` : ''}`
    : '';
  $('compare-bar').classList.toggle('hidden', state.compare.size === 0);
  $('compare-count').textContent = `${state.compare.size} selected`;
  $('compare-btn').disabled = state.compare.size < 2;
  if (!list.length) {
    $('outlet-list').innerHTML = `<div class="empty">No outlets match${q ? ` “${esc(q)}”` : ''}. Try fewer words or reset the filters.</div>`;
    return;
  }
  $('outlet-list').innerHTML = shown.map((o) => {
    const active = (o.status || '').toLowerCase() === 'active';
    return `<div class="outlet-card ${o.outlet_code === state.selected ? 'selected' : ''}" data-code="${esc(o.outlet_code)}" tabindex="0">
      <div class="oc-top"><div><div class="oc-name">${esc(o.outlet_name || '(no name)')}</div><div class="oc-code">${esc(o.outlet_code)} · ${esc([o.city, o.state].filter(Boolean).join(', '))}</div></div>
        <span class="pill ${active ? 'good' : 'muted'}">${esc(o.status || '—')}</span></div>
      <div class="oc-meta">${esc([o.region, shortType(o.outlet_type), o.manned_cat].filter(Boolean).join(' · '))}</div>
      <div class="oc-foot"><span>L3M <b>${moneyShort(o.l3m_avg)}</b></span><span>L6M <b>${moneyShort(o.l6m_avg)}</b></span>
        <label class="cmp" title="Add to comparison"><input type="checkbox" class="cmp-box" ${state.compare.has(o.outlet_code) ? 'checked' : ''}> Compare</label></div>
    </div>`;
  }).join('');
}
const shortType = (t) => String(t || '').replace(/^Modern Trade \(MT\)\s*_\s*/i, '').trim();

$('outlet-list').addEventListener('click', (e) => {
  const card = e.target.closest('.outlet-card');
  if (!card) return;
  const code = card.dataset.code;
  if (e.target.closest('.cmp')) {
    if (e.target.classList.contains('cmp-box')) {
      e.target.checked ? state.compare.add(code) : state.compare.delete(code);
      renderOutletList(salesFiltered().list);
    }
    return;
  }
  state.selected = code;
  $('profile-panel').dataset.mode = 'single';
  document.querySelectorAll('.outlet-card.selected').forEach((c) => c.classList.remove('selected'));
  card.classList.add('selected');
  renderProfile(state.sales.outlets.find((o) => o.outlet_code === code));
  if (window.innerWidth < 1100) $('profile-panel').scrollIntoView({ behavior: 'smooth' });
});
$('outlet-list').addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.classList.contains('outlet-card')) e.target.click(); });

function renderProfile(o) {
  const p = $('profile-panel');
  if (!o) {
    p.innerHTML = `<div class="profile-empty"><div class="empty-icon">⌖</div><h3>Select an outlet</h3><p>Pick an outlet on the left to see its sales trend, monthly performance and details. Tick “Compare” on two or more to compare them side by side.</p></div>`;
    if (charts['outlet-chart']) { charts['outlet-chart'].destroy(); delete charts['outlet-chart']; }
    return;
  }
  const months = state.sales.completed_months;
  const s = (m) => o.sales[m] || { target: 0, ach: 0 };
  const l3 = state.sales.l3m_period;
  const l3t = sum(l3, (m) => s(m).target), l3a = sum(l3, (m) => s(m).ach);
  const best = months.reduce((b, m) => (s(m).ach > (b ? s(b).ach : -1) ? m : b), null);
  const active = (o.status || '').toLowerCase() === 'active';
  const details = [['Region', o.region], ['State', o.state], ['City', o.city], ['Outlet type', shortType(o.outlet_type)], ['GT / MT', o.gt_mt],
    ['Manned', o.manned], ['Supervisor', o.supervisor], ['BA name', o.ba_name], ['Approved BA', o.ba_count], ['Category', o.category],
    ['Started', o.start_date], ['Closed', o.close_date], ['Distributor / MT name', o.distributor], ['DB / portal code', o.db_code]];
  p.innerHTML = `
    <div class="profile-head"><div><h2>${esc(o.outlet_name || o.outlet_code)}</h2><div class="muted">${esc(o.outlet_code)} · ${esc([o.city, o.state].filter(Boolean).join(', '))}</div></div>
      <div class="ph-right"><span class="pill ${active ? 'good' : 'muted'}">${esc(o.status || '—')}</span><button class="icon-btn" id="close-profile" title="Close">×</button></div></div>
    <div class="mini-kpis">
      <div class="mini-kpi"><label>L3M avg / month</label><strong>${money(o.l3m_avg)}</strong><span>${monthRange(l3)}</span></div>
      <div class="mini-kpi"><label>L6M avg / month</label><strong>${money(o.l6m_avg)}</strong><span>${monthRange(state.sales.l6m_period)}</span></div>
      <div class="mini-kpi"><label>Last completed month</label><strong>${money(o.last_month_sales)}</strong><span>${monthLabel(o.latest_month)}</span></div>
      <div class="mini-kpi"><label>L3M achievement</label><strong>${l3t ? Math.round((l3a / l3t) * 100) + '%' : '—'}</strong><span>Best month: ${best && s(best).ach ? monthLabel(best) + ' · ' + moneyShort(s(best).ach) : '—'}</span></div>
    </div>
    <div class="card-head"><h3>Monthly target vs achievement</h3><div class="legend"><span><i class="sw sw-ach"></i>Achievement</span><span><i class="sw sw-tgt"></i>Target</span></div></div>
    <div class="chart-box"><canvas id="outlet-chart"></canvas></div>
    <details class="profile-section" open><summary>Outlet details</summary>
      <div class="details-grid">${details.map(([k, v]) => `<div><label>${esc(k)}</label><b>${esc(v || '—')}</b></div>`).join('')}</div></details>
    <details class="profile-section"><summary>Month-by-month table</summary>
      <div class="table-wrap short"><table class="data-table"><thead><tr><th>Month</th><th class="num">Target</th><th class="num">Achievement</th><th class="num">Ach. %</th></tr></thead><tbody>
      ${months.slice().reverse().map((m) => { const t = s(m).target, a = s(m).ach; return `<tr><td>${monthLabel(m)}</td><td class="num">${money(t)}</td><td class="num">${money(a)}</td><td class="num">${t ? Math.round((a / t) * 100) + '%' : '—'}</td></tr>`; }).join('')}
      </tbody></table></div></details>`;
  const ms = months.slice(-18);
  drawChart('outlet-chart', lineConfig(ms, ms.map((m) => s(m).ach), ms.map((m) => s(m).target)));
  $('close-profile').onclick = () => { state.selected = null; renderProfile(null); document.querySelectorAll('.outlet-card.selected').forEach((c) => c.classList.remove('selected')); };
}

function renderCompare() {
  const outlets = state.sales.outlets.filter((o) => state.compare.has(o.outlet_code));
  const p = $('profile-panel');
  p.dataset.mode = 'compare';
  if (charts['outlet-chart']) { charts['outlet-chart'].destroy(); delete charts['outlet-chart']; }
  const lastM = state.sales.completed_months.slice(-1)[0];
  const rows = [['City', (o) => o.city], ['State', (o) => o.state], ['Region', (o) => o.region], ['Outlet type', (o) => shortType(o.outlet_type)],
    ['Manned', (o) => o.manned], ['Status', (o) => o.status], ['L3M avg / month', (o) => money(o.l3m_avg)], ['L6M avg / month', (o) => money(o.l6m_avg)],
    [`Sales ${monthLabel(lastM)}`, (o) => money(o.last_month_sales)],
    ['L3M achievement', (o) => { const t = sum(state.sales.l3m_period, (m) => o.sales[m]?.target), a = sum(state.sales.l3m_period, (m) => o.sales[m]?.ach); return t ? Math.round((a / t) * 100) + '%' : '—'; }]];
  p.innerHTML = `<div class="profile-head"><div><h2>Comparing ${outlets.length} outlets</h2><div class="muted">L3M = ${monthRange(state.sales.l3m_period)}</div></div><button class="icon-btn" id="close-profile" title="Close">×</button></div>
    <div class="table-wrap"><table class="data-table compare"><thead><tr><th></th>${outlets.map((o) => `<th>${esc(o.outlet_name)}<small>${esc(o.outlet_code)}</small></th>`).join('')}</tr></thead>
    <tbody>${rows.map(([k, f]) => `<tr><th>${esc(k)}</th>${outlets.map((o) => `<td>${esc(f(o) || '—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  $('close-profile').onclick = () => { p.dataset.mode = 'single'; renderProfile(null); };
}

['f-region', 'f-state', 'f-city', 'f-status', 'f-type', 'f-manned', 'sort'].forEach((id) => $(id).addEventListener('change', renderSales));
$('search').addEventListener('input', debounce(() => renderOutletList(salesFiltered().list), 120));
$('clear-search').onclick = () => { $('search').value = ''; renderOutletList(salesFiltered().list); $('search').focus(); };
$('f-reset').onclick = () => { ['f-region', 'f-state', 'f-city', 'f-status', 'f-type', 'f-manned'].forEach((id) => ($(id).value = '')); $('search').value = ''; renderSales(); };
$('compare-btn').onclick = renderCompare;
$('compare-clear').onclick = () => { state.compare.clear(); $('profile-panel').dataset.mode = 'single'; renderSales(); };

// ================================================================== VACANCY DASHBOARD
async function loadVacancy(force) {
  // Re-fetch if older than 60 s so newly submitted / approved requests show up
  if (state.loaded.vacancy && !force && Date.now() - state.vacLoadedAt < 60000) return renderVacancy();
  const d = await api('/mt/api/vacancy');
  state.vac = d;
  state.vacLoadedAt = Date.now();
  state.loaded.vacancy = true;
  const rows = d.vacancies;
  fillSelect('v-region', uniq(rows, 'region'));
  fillSelect('v-state', uniq(rows, 'state'));
  fillSelect('v-city', uniq(rows, 'city'));
  fillSelect('v-channel', uniq(rows, 'channel'));
  $('th-last').textContent = d.last_completed_month ? monthLabel(d.last_completed_month) + ' sales' : 'Last month';
  $('c-high-sub').textContent = `L3M sales avg / month (${monthRange(d.l3m_period)})`;
  setSourceChip(d.source, d.updated, d.source_error, d.source_mode);
  renderVacancy();
  initMap();
}
const AGE_BUCKETS = ['0-15', '16-30', '31-60', '61-90', '90+', 'No date'];
const ageBucket = (d) => (d === null || d === undefined ? 'No date' : d <= 15 ? '0-15' : d <= 30 ? '16-30' : d <= 60 ? '31-60' : d <= 90 ? '61-90' : '90+');

function statusMatch(r, st) {
  if (st === 'pending') return pendingFor(r.outlet_code).length > 0;
  if (st === 'vacant') return r.vacancy > 0;
  if (st === 'filled') return r.vacancy === 0;
  if (st === 'closed30') return r.closed_days_ago != null && r.closed_days_ago <= 30;
  if (st === 'closed90') return r.closed_days_ago != null && r.closed_days_ago <= 90;
  return true;
}
const pendingFor = (code) => (state.vac?.pending || {})[code] || [];
function vacFiltered(list = state.vac.vacancies) {
  const v = (id) => $(id).value;
  const q = normalize(v('v-search'));
  return list.filter((r) => (!v('v-region') || r.region === v('v-region')) && (!v('v-state') || r.state === v('v-state'))
    && (!v('v-city') || r.city === v('v-city')) && (!v('v-manned') || r.manned_cat === v('v-manned'))
    && (!v('v-channel') || r.channel === v('v-channel'))
    && (!v('v-status') || statusMatch(r, v('v-status')))
    && (!v('v-age') || (r.vacancy > 0 && ageBucket(r.ageing_days) === v('v-age')))
    && (!q || normalize([r.outlet_code, r.outlet_name, r.city, r.state, r.region].join(' ')).includes(q)));
}

function renderVacancy() {
  if (!state.vac) return;
  const rows = vacFiltered();
  state.vacFiltered = rows;
  const open = rows.filter((r) => r.vacancy > 0);
  const approved = sum(rows, (r) => r.approved_ba), vac = sum(rows, (r) => r.vacancy);
  const kpis = [
    ['Open vacancies', num(vac), `${num(open.length)} outlets affected`, 'accent'],
    ['Vacancy rate', approved ? ((100 * vac) / approved).toFixed(1) + '%' : '—', `${num(vac)} vacant of ${num(approved)} approved BA`],
    ['Avg vacancy age', (() => { const d = open.filter((r) => r.ageing_days != null); return d.length ? Math.round(sum(d, (r) => r.ageing_days) / d.length) + ' days' : '—'; })(),
      `${open.filter((r) => r.ageing_days > 60).length} open > 60 days${open.some((r) => r.ageing_days == null) ? ` · ${open.filter((r) => r.ageing_days == null).length} without date` : ''}`],
    ['Active BA', num(sum(rows, (r) => r.active_ba)), `${num(approved)} approved`],
    ['On notice / leave', `${num(sum(rows, (r) => r.on_notice))} / ${num(sum(rows, (r) => r.on_leave))}`, 'Upcoming risk'],
    ['Offered / joining', num(sum(rows, (r) => r.offered)), 'Pipeline to fill'],
    (() => { const c = rows.filter((r) => r.closed_days_ago != null && r.closed_days_ago <= 30); const t = c.filter((r) => r.days_to_fill != null);
      return ['Closed in last 30 days', num(c.length), t.length ? `Avg ${Math.round(sum(t, (r) => r.days_to_fill) / t.length)} days to fill` : 'Close dates come from HR updates']; })(),
  ];
  $('vac-kpis').innerHTML = kpis.map(([l, v, n, cls]) => `<div class="kpi ${cls || ''}"><span class="kpi-label">${esc(l)}</span><strong>${esc(v)}</strong><span class="kpi-note">${esc(n)}</span></div>`).join('');

  const group = (key) => {
    const g = {};
    rows.forEach((r) => { const k = r[key] || 'Unassigned'; g[k] = (g[k] || 0) + r.vacancy; });
    return Object.entries(g).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  };
  const ch = group('channel');
  hBar('c-vac-channel', ch.map((x) => x[0]), ch.map((x) => x[1]), { onClick: (i) => { $('v-channel').value = ch[i][0]; renderVacancy(); } });
  const buckets = AGE_BUCKETS;
  const ages = buckets.map((b) => sum(open.filter((r) => ageBucket(r.ageing_days) === b), (r) => r.vacancy));
  hBar('c-age', buckets.map((b) => (b === 'No date' ? 'No date' : b + ' days')), ages, { colors: [SEQ[2], SEQ[3], SEQ[4], SEQ[5], SEQ[6], '#b8bfca'], onClick: (i) => { $('v-age').value = buckets[i]; renderVacancy(); } });
  renderApprovedVsVacancy(rows);
  renderChannelReport(rows);
  const st = group('state').slice(0, 10);
  hBar('c-vac-state', st.map((x) => x[0]), st.map((x) => x[1]), { onClick: (i) => { $('v-state').value = st[i][0]; renderVacancy(); } });
  const high = open.slice().sort((a, b) => b.l3m_avg - a.l3m_avg).slice(0, 8);
  hBar('c-high', high.map((r) => truncate(r.outlet_name || r.outlet_code, 28)), high.map((r) => r.l3m_avg), { fmt: moneyShort });

  renderVacTable();
  renderMap();
}
// ---- Approved BA vs vacancy (grouped bars, rate in the label)
function renderApprovedVsVacancy(rows) {
  const key = $('avv-group').value;
  const g = {};
  rows.forEach((r) => {
    const k = r[key] || 'Unassigned';
    const x = (g[k] ||= { approved: 0, vacancy: 0 });
    x.approved += r.approved_ba; x.vacancy += r.vacancy;
  });
  const entries = Object.entries(g).filter(([, x]) => x.approved > 0 || x.vacancy > 0)
    .sort((a, b) => b[1].vacancy - a[1].vacancy || b[1].approved - a[1].approved).slice(0, 15);
  const rate = (x) => (x.approved ? (100 * x.vacancy) / x.approved : 0);
  $('avv-box').style.height = Math.max(220, entries.length * 44 + 50) + 'px';
  const tot = sum(rows, (r) => r.approved_ba), vac = sum(rows, (r) => r.vacancy);
  $('avv-sub').textContent = `Vacancy rate = open vacancies ÷ approved BA · overall ${tot ? ((100 * vac) / tot).toFixed(1) : 0}% (${num(vac)} of ${num(tot)})${entries.length === 15 ? ' · top 15 by vacancies' : ''}`;
  const filterKey = { region: 'v-region', channel: 'v-channel', state: 'v-state' }[key];
  drawChart('c-avv', {
    type: 'bar',
    data: {
      labels: entries.map(([k, x]) => [k, `${rate(x).toFixed(1)}% vacant`]),
      datasets: [
        { label: 'Approved BA', data: entries.map(([, x]) => x.approved), backgroundColor: '#2a78d6', borderRadius: 4, barPercentage: 0.9, categoryPercentage: 0.75 },
        { label: 'Vacancy', data: entries.map(([, x]) => x.vacancy), backgroundColor: '#eb6834', borderRadius: 4, barPercentage: 0.9, categoryPercentage: 0.75 },
      ],
    },
    options: {
      indexAxis: 'y',
      scales: { x: { beginAtZero: true, grace: '10%', grid: { color: COLORS.grid }, ticks: { precision: 0 } },
        y: { grid: { display: false }, ticks: { color: (c) => (c.index !== undefined && rate(entries[c.index][1]) >= 10 ? '#b42323' : COLORS.ink) } } },
      plugins: {
        tooltip: { callbacks: { title: (it) => entries[it[0].dataIndex][0], afterBody: (it) => `Vacancy rate: ${rate(entries[it[0].dataIndex][1]).toFixed(1)}%` } },
        datalabels: { display: true, anchor: 'end', align: 'end', offset: 3, color: '#0f1b2d', font: { size: 11, weight: 600 }, formatter: (v) => num(v) },
      },
      onClick: filterKey ? (e, items) => { if (items.length) { $(filterKey).value = entries[items[0].index][0]; renderVacancy(); } } : undefined,
      onHover: (e, items) => { e.native.target.style.cursor = filterKey && items.length ? 'pointer' : 'default'; },
    },
  });
}
$('avv-group').addEventListener('change', () => renderApprovedVsVacancy(state.vacFiltered));

// ---- Channel-wise vacancy report
function channelRows(rows) {
  const g = {};
  rows.forEach((r) => {
    const x = (g[r.channel || 'Other'] ||= { channel: r.channel || 'Other', outlets: 0, withVac: 0, approved: 0, active: 0, vacancy: 0, notice: 0, offered: 0, ageSum: 0, ageN: 0, sales: 0, b: Object.fromEntries(AGE_BUCKETS.map((k) => [k, 0])) });
    x.outlets++; x.approved += r.approved_ba; x.active += r.active_ba; x.vacancy += r.vacancy; x.notice += r.on_notice; x.offered += r.offered;
    if (r.vacancy > 0) { x.withVac++; if (r.ageing_days != null) { x.ageSum += r.ageing_days; x.ageN++; } x.b[ageBucket(r.ageing_days)] += r.vacancy; x.sales += r.l3m_avg; }
  });
  return Object.values(g).sort((a, b) => b.vacancy - a.vacancy || b.approved - a.approved);
}
function renderChannelReport(rows) {
  const list = channelRows(rows);
  const T = list.reduce((t, x) => { ['outlets', 'withVac', 'approved', 'active', 'vacancy', 'notice', 'offered', 'ageSum', 'ageN', 'sales'].forEach((k) => (t[k] += x[k])); AGE_BUCKETS.forEach((k) => (t.b[k] += x.b[k])); return t; },
    { outlets: 0, withVac: 0, approved: 0, active: 0, vacancy: 0, notice: 0, offered: 0, ageSum: 0, ageN: 0, sales: 0, b: Object.fromEntries(AGE_BUCKETS.map((k) => [k, 0])) });
  const sel = $('v-channel').value;
  const line = (x, tag = 'td') => { const rate = x.approved ? (100 * x.vacancy) / x.approved : 0; return `
    <${tag}>${esc(x.channel || 'Total')}</${tag}><td class="num">${num(x.outlets)}</td><td class="num">${num(x.withVac)}</td>
    <td class="num">${num(x.approved)}</td><td class="num">${num(x.active)}</td><td class="num ${x.vacancy ? 'vac-hot' : ''}">${num(x.vacancy)}</td>
    <td class="num ${rate >= 10 ? 'rate-hi' : ''}">${rate.toFixed(1)}%</td><td class="num">${x.ageN ? Math.round(x.ageSum / x.ageN) : '—'}</td>
    ${AGE_BUCKETS.map((k) => `<td class="num">${x.b[k] || '—'}</td>`).join('')}
    <td class="num">${num(x.notice)}</td><td class="num">${num(x.offered)}</td><td class="num">${moneyShort(x.sales)}</td>`; };
  $('channel-table').innerHTML = `<thead><tr><th>Channel</th><th class="num">Outlets</th><th class="num">With vacancy</th><th class="num">Approved BA</th><th class="num">Active BA</th><th class="num">Vacancy</th><th class="num">Vacancy %</th><th class="num">Avg age (days)</th>
    ${AGE_BUCKETS.map((k) => `<th class="num">${k === 'No date' ? 'No date' : k + ' d'}</th>`).join('')}<th class="num">On notice</th><th class="num">Offered</th><th class="num" title="Monthly L3M sales of outlets that have a vacancy">Sales at risk (L3M/mo)</th></tr></thead>
    <tbody>${list.map((x) => `<tr data-channel="${esc(x.channel)}" class="${x.channel === sel ? 'active-row' : ''}">${line(x)}</tr>`).join('') || '<tr><td colspan="17" class="empty">No data.</td></tr>'}</tbody>
    <tfoot><tr>${line({ ...T, channel: 'Total' })}</tr></tfoot>`;
  state.channelReport = { list, T };
}
$('channel-table').addEventListener('click', (e) => {
  const tr = e.target.closest('tbody tr[data-channel]');
  if (!tr) return;
  $('v-channel').value = $('v-channel').value === tr.dataset.channel ? '' : tr.dataset.channel;
  renderVacancy();
});
$('channel-export').onclick = () => {
  const { list, T } = state.channelReport || { list: [] };
  const head = ['Channel', 'Outlets', 'Outlets with vacancy', 'Approved BA', 'Active BA', 'Vacancy', 'Vacancy %', 'Avg age (days)', ...AGE_BUCKETS.map((k) => k + ' days'), 'On notice', 'Offered', 'L3M sales/month of outlets with vacancy'];
  const row = (x) => [x.channel, x.outlets, x.withVac, x.approved, x.active, x.vacancy, x.approved ? ((100 * x.vacancy) / x.approved).toFixed(1) : '0.0', x.ageN ? Math.round(x.ageSum / x.ageN) : '', ...AGE_BUCKETS.map((k) => x.b[k]), x.notice, x.offered, Math.round(x.sales)];
  downloadCsv(`channel_vacancy_report_${new Date().toISOString().slice(0, 10)}.csv`, [head, ...list.map(row), row({ ...T, channel: 'Total' })]);
};
function downloadCsv(name, rows) {
  const csv = rows.map((r) => r.map((c) => `"${String(c ?? '').replace(/"/g, '""')}"`).join(',')).join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv' }));
  a.download = name;
  a.click();
}

const truncate = (s, n) => (s.length > n ? s.slice(0, n - 1) + '…' : s);

function renderVacTable() {
  const { key, dir } = state.vacSort;
  const tq = normalize($('vac-table-search').value);
  const tokens = tq ? tq.split(' ') : [];
  // Table = approved rows + outlets whose first vacancy record is still awaiting approval (info only)
  const pool = state.vacFiltered.concat(vacFiltered(state.vac.pending_new_rows || []));
  const base = tokens.length
    ? pool.filter((r) => { const t = normalize([r.outlet_code, r.outlet_name, r.city, r.state, r.region, r.outlet_type, r.manned, r.remarks, r.vacancy_since].join(' ')); return tokens.every((w) => t.includes(w)); })
    : pool;
  state.vacTableRows = base;
  const rows = base.slice().sort((a, b) => {
    const x = a[key] ?? (key === 'ageing_days' ? -1 : a[key]), y = b[key] ?? (key === 'ageing_days' ? -1 : b[key]);
    return (typeof x === 'number' ? x - y : String(x || '').localeCompare(String(y || ''))) * dir;
  });
  document.querySelectorAll('#vac-table th[data-sort]').forEach((th) => { th.dataset.dir = th.dataset.sort === key ? (dir > 0 ? 'asc' : 'desc') : ''; });
  const canEdit = state.session?.hr_edit;
  $('vac-table').classList.toggle('no-edit', !canEdit);
  const nPend = Object.keys(state.vac.pending || {}).length;
  $('vac-count').textContent = `${num(rows.length)} outlets (outlets not on the Vacancy sheet count as fully staffed)${tq ? ` matching “${$('vac-table-search').value.trim()}”` : ''} · click a column to sort`;
  $('vac-pending-note').classList.toggle('hidden', !nPend);
  $('vac-pending-note').innerHTML = nPend ? `<b>${nPend} outlet${nPend === 1 ? ' has' : 's have'} changes waiting for admin approval.</b> They're highlighted in amber with the proposed value after the arrow (→). Counts, charts and the map change only after approval. <button class="btn link" type="button" id="show-pending">Show only these</button>` : '';
  if (nPend) $('show-pending').onclick = () => { $('v-status').value = 'pending'; renderVacancy(); };
  $('vac-body').innerHTML = rows.length ? rows.map((r) => {
    const reqs = pendingFor(r.outlet_code);
    const prop = {};
    reqs.forEach((q) => q.changes.forEach((c) => { prop[c.field] = c.new; })); // latest request wins
    const cell = (f, shown = r[f]) => (f in prop && String(prop[f]) !== String(r[f])
      ? `${shown}<span class="pend-val" title="Proposed, awaiting approval">→ ${esc(prop[f] === '' ? '—' : prop[f])}</span>` : `${shown}`);
    const tip = reqs.map((q) => `${q.request_id} by ${q.requested_by} on ${fmtDateTime(q.created_at)}`).join('\n');
    const badge = reqs.length ? ` <span class="pill warn" title="${esc(tip)}">⏳ ${r.pending_only ? 'New record · ' : ''}pending approval${reqs.length > 1 ? ' ×' + reqs.length : ''}</span>` : '';
    return `<tr class="${reqs.length ? 'row-pending' : ''}">
    <td><b>${esc(r.outlet_name)}</b>${r.has_approved_change ? ' <span class="pill info" title="Includes an approved HR update">updated</span>' : ''}${badge}<small>${esc(shortType(r.outlet_type))}${reqs.length ? ` · requested by ${esc(reqs[reqs.length - 1].requested_by)}, ${esc(fmtDateTime(reqs[reqs.length - 1].created_at))}` : ''}</small></td>
    <td>${esc(r.outlet_code)}</td><td>${esc(r.city)}</td><td>${esc(r.state)}</td>
    <td class="num">${cell('approved_ba')}</td><td class="num">${cell('active_ba')}</td><td class="num">${cell('on_notice')}</td><td class="num">${cell('on_leave')}</td>
    <td class="num ${r.vacancy > 0 ? 'vac-hot' : ''}">${cell('vacancy')}</td><td class="num">${cell('offered')}</td>
    <td class="num">${r.vacancy > 0 && r.ageing_days != null ? r.ageing_days : (r.vacancy > 0 ? '<span class="muted" title="No Vacancy Since date in the sheet">no date</span>' : '—')}${r.vacancy_since ? `<small class="${r.since_in_future ? 'warn-text' : ''}" ${r.since_in_future ? 'title="Vacancy Since is a future date — please correct it in the Excel"' : ''}>${r.since_in_future ? '⚠ future: ' : 'since '}${esc(r.vacancy_since)}</small>` : ''}${'vacancy_since' in prop && prop.vacancy_since !== r.vacancy_since ? `<span class="pend-val">→ since ${esc(prop.vacancy_since || '—')}</span>` : ''}</td>
    <td class="num">${r.closed_on ? `${esc(r.closed_on)}${r.days_to_fill != null ? `<small>filled in ${r.days_to_fill} days</small>` : ''}` : '—'}${'closed_on' in prop && prop.closed_on !== r.closed_on ? `<span class="pend-val">→ ${esc(prop.closed_on || '—')}</span>` : ''}</td>
    <td class="num">${moneyShort(r.l3m_avg)}</td><td class="num">${moneyShort(r.last_month_sales)}</td>
    <td class="remarks">${esc(r.remarks)}${'remarks' in prop && prop.remarks !== r.remarks ? `<span class="pend-val block">Proposed: ${esc(prop.remarks)}</span>` : ''}</td>
    <td class="edit-col">${canEdit ? `<button class="btn ghost sm" data-edit="${esc(r.outlet_code)}">Update</button>` : ''}</td></tr>`;
  }).join('')
    : `<tr><td colspan="16" class="empty">No outlets match ${tq ? 'this search' : 'these filters'}.</td></tr>`;
}
document.querySelectorAll('#vac-table th[data-sort]').forEach((th) => th.addEventListener('click', () => {
  const k = th.dataset.sort;
  state.vacSort = { key: k, dir: state.vacSort.key === k ? -state.vacSort.dir : (th.classList.contains('num') ? -1 : 1) };
  renderVacTable();
}));
$('vac-body').addEventListener('click', (e) => { const b = e.target.closest('[data-edit]'); if (b) showView('manage', { code: b.dataset.edit }); });
['v-region', 'v-state', 'v-city', 'v-channel', 'v-manned', 'v-status', 'v-age'].forEach((id) => $(id).addEventListener('change', renderVacancy));
$('v-search').addEventListener('input', debounce(renderVacancy, 150));
$('v-reset').onclick = () => { ['v-region', 'v-state', 'v-city', 'v-channel', 'v-manned', 'v-status', 'v-age', 'v-search', 'vac-table-search'].forEach((id) => ($(id).value = '')); renderVacancy(); };
$('vac-table-search').addEventListener('input', debounce(renderVacTable, 120));
$('vac-table-clear').onclick = () => { $('vac-table-search').value = ''; renderVacTable(); $('vac-table-search').focus(); };
$('vac-export').onclick = () => {
  const cols = ['outlet_code', 'outlet_name', 'channel', 'city', 'state', 'region', 'manned', 'approved_ba', 'active_ba', 'on_notice', 'on_leave', 'vacancy', 'offered', 'vacancy_since', 'ageing_days', 'closed_on', 'days_to_fill', 'l3m_avg', 'last_month_sales', 'remarks'];
  const csv = [cols.join(',')].concat((state.vacTableRows || state.vacFiltered).map((r) => cols.map((c) => `"${String(r[c] ?? '').replace(/"/g, '""')}"`).join(','))).join('\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob(['﻿' + csv], { type: 'text/csv' }));
  a.download = `vacancies_${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
};

// --- India map (Leaflet, boundaries bundled locally — no tiles needed)
const map = { instance: null, geo: null, layer: null, labels: null };
const stateKey = (s) => {
  const k = String(s || '').toLowerCase().replace(/&/g, 'and').replace(/[^a-z]/g, '');
  return { orissa: 'odisha', pondicherry: 'puducherry', uttaranchal: 'uttarakhand', nctofdelhi: 'delhi', newdelhi: 'delhi' }[k] || k;
};
async function initMap() {
  if (!window.L || map.instance) return;
  try {
    map.instance = L.map('india-map', { zoomControl: true, scrollWheelZoom: false, attributionControl: false, zoomSnap: 0.25 }).setView([22.5, 80], 4);
    map.geo = await (await fetch('/mt/static/vendor/india_states.geojson')).json();
    renderMap();
    map.instance.fitBounds(map.layer.getBounds(), { padding: [6, 6] });
  } catch (e) {
    $('india-map').innerHTML = `<div class="empty">Map unavailable (${esc(e.message)}). Charts and filters still work.</div>`;
  }
}
function mapValue(rows, metric) {
  const open = rows.filter((r) => r.vacancy > 0);
  if (metric === 'vacancy') return sum(rows, (r) => r.vacancy);
  if (metric === 'vacancy_pct') { const a = sum(rows, (r) => r.approved_ba); return a ? (100 * sum(rows, (r) => r.vacancy)) / a : 0; }
  if (metric === 'ageing') { const d = open.filter((r) => r.ageing_days != null); return d.length ? sum(d, (r) => r.ageing_days) / d.length : 0; }
  if (metric === 'l3m_avg') return sum(open, (r) => r.l3m_avg);
  return 0;
}
function pointInRing(p, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const a = ring[i], b = ring[j];
    if ((a.lat > p.lat) !== (b.lat > p.lat) && p.lng < ((b.lng - a.lng) * (p.lat - a.lat)) / (b.lat - a.lat) + a.lng) inside = !inside;
  }
  return inside;
}
function centroid(ring) {
  let x = 0, y = 0, a = 0;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const f = ring[j].lng * ring[i].lat - ring[i].lng * ring[j].lat;
    x += (ring[j].lng + ring[i].lng) * f; y += (ring[j].lat + ring[i].lat) * f; a += f * 3;
  }
  return a ? L.latLng(y / a, x / a) : ring[0];
}
const mapFmt = (v, m) => (m === 'vacancy_pct' ? v.toFixed(1) + '%' : m === 'ageing' ? Math.round(v) + ' days' : m === 'l3m_avg' ? moneyShort(v) : num(Math.round(v)));
function renderMap() {
  if (!map.instance || !map.geo) return;
  const metric = $('map-metric').value;
  // Map ignores the state filter (so you can still click other states) but respects all others.
  const sel = $('v-state').value;
  $('v-state').value = '';
  const rows = vacFiltered();
  $('v-state').value = sel;
  const by = {};
  rows.forEach((r) => (by[stateKey(r.state)] ||= []).push(r));
  const values = map.geo.features.map((f) => mapValue(by[stateKey(f.properties.name)] || [], metric));
  const max = Math.max(...values, 0);
  const color = (v) => (v <= 0 || !max ? SEQ[0] : SEQ[Math.min(6, 1 + Math.floor((v / max) * 5.999))]);
  if (map.layer) map.instance.removeLayer(map.layer);
  map.layer = L.geoJSON(map.geo, {
    style: (f) => {
      const v = mapValue(by[stateKey(f.properties.name)] || [], metric);
      const isSel = sel && stateKey(sel) === stateKey(f.properties.name);
      return { fillColor: color(v), fillOpacity: 1, color: isSel ? '#0b0b0b' : '#ffffff', weight: isSel ? 2 : 1 };
    },
    onEachFeature: (f, layer) => {
      const name = f.properties.name, rs = by[stateKey(name)] || [];
      layer.bindTooltip(`<b>${esc(name)}</b><br>${esc($('map-metric').selectedOptions[0].text)}: ${esc(mapFmt(mapValue(rs, metric), metric))}<br>${rs.filter((r) => r.vacancy > 0).length} outlets with vacancy`, { sticky: true });
      layer.on('click', () => {
        const opt = [...$('v-state').options].find((o) => o.value && stateKey(o.value) === stateKey(name));
        $('v-state').value = opt && $('v-state').value !== opt.value ? opt.value : '';
        renderVacancy();
      });
    },
  }).addTo(map.instance);
  // Data labels: value printed on each state that has one
  if (map.labels) map.instance.removeLayer(map.labels);
  map.labels = L.layerGroup();
  map.layer.eachLayer((layer) => {
    const v = mapValue(by[stateKey(layer.feature.properties.name)] || [], metric);
    if (v <= 0) return;
    let center;
    try {
      // use the largest ring so island groups don't pull the label into the sea
      const polys = layer.getLatLngs().flat(1).filter((r) => Array.isArray(r) && r.length && r[0].lat !== undefined);
      const big = polys.sort((a, b) => b.length - a.length)[0];
      center = big ? L.polygon(big).getBounds().getCenter() : layer.getBounds().getCenter();
      if (big && !pointInRing(center, big)) center = L.polygon(big).getCenter ? centroid(big) : center;
    } catch (e) { center = layer.getBounds().getCenter(); }
    const dark = SEQ.indexOf(color(v)) >= 4;
    L.tooltip({ permanent: true, direction: 'center', className: 'map-label' + (dark ? ' on-dark' : ''), interactive: false }).setLatLng(center).setContent(mapFmt(v, metric)).addTo(map.labels);
  });
  map.labels.addTo(map.instance);
  $('map-scale').innerHTML = `<span>${mapFmt(0, metric)}</span>${SEQ.slice(1).map((c) => `<i style="background:${c}"></i>`).join('')}<span>${mapFmt(max, metric)}</span>`;
}
$('map-metric').addEventListener('change', renderMap);

// ================================================================== VACANCY MANAGEMENT
const M_FIELDS = ['approved_ba', 'active_ba', 'vacancy', 'on_notice', 'on_leave', 'offered', 'vacancy_since', 'closed_on', 'remarks'];
const M_DATES = ['vacancy_since', 'closed_on'];
const M_LABELS = { approved_ba: 'Approved BA', active_ba: 'Active BA', vacancy: 'Vacancy', on_notice: 'On notice', on_leave: 'On leave', offered: 'Offered', vacancy_since: 'Vacancy since', closed_on: 'Vacancy closed on', remarks: 'Remarks' };

async function loadManage(code) {
  if (!state.loaded.hrOutlets) {
    const d = await api('/mt/api/hr-outlet-list');
    state.hrOutlets = d.outlets;
    $('m-outlet-list').innerHTML = d.outlets.map((o) => `<option value="${esc(o.outlet_code)} — ${esc(o.outlet_name)}, ${esc(o.city)}">${o.has_vacancy_record ? 'Has vacancy record' : (o.status || '')}</option>`).join('');
    state.loaded.hrOutlets = true;
  }
  if (code) { $('m-outlet').value = code; await fetchOutlet(); }
}
function codeFromInput() {
  const v = $('m-outlet').value.trim();
  const m = v.match(/^([A-Za-z]*\d+)\b/);
  if (m) return m[1].toUpperCase();
  const hit = state.hrOutlets.find((o) => normalize(o.outlet_name) === normalize(v));
  return hit ? hit.outlet_code : v.toUpperCase();
}
async function fetchOutlet() {
  const code = codeFromInput();
  if (!code) return;
  if (state.lookup && state.lookup.outlet.outlet_code === code && !$('m-form').classList.contains('hidden')) return; // already loaded — don't wipe edits
  setMsg('m-message', '');
  try {
    const d = await api('/mt/api/outlet-lookup?code=' + encodeURIComponent(code));
    state.lookup = d;
    const o = d.outlet;
    $('m-outlet').value = `${o.outlet_code} — ${o.outlet_name}, ${o.city}`;
    $('m-outlet-card').classList.remove('hidden');
    $('m-outlet-card').innerHTML = `<div class="os-title"><b>${esc(o.outlet_name)}</b><span class="pill ${(o.status || '').toLowerCase() === 'active' ? 'good' : 'muted'}">${esc(o.status)}</span></div>
      <div class="details-grid compact">${[['OL code', o.outlet_code], ['City', o.city], ['State', o.state], ['Region', o.region], ['Chain / type', shortType(o.outlet_type)], ['Manned', o.manned],
        ['Approved BA (master)', o.ba_count], ['Supervisor', o.supervisor], ['L3M sales avg', moneyShort(o.l3m_avg)], [`Sales ${monthLabel(o.latest_month)}`, moneyShort(o.last_month_sales)]]
        .map(([k, v]) => `<div><label>${esc(k)}</label><b>${esc(v || '—')}</b></div>`).join('')}</div>
      ${d.vacancy.remarks ? `<div class="muted small">Current remarks: ${esc(d.vacancy.remarks)}</div>` : ''}`;
    $('m-type-pill').textContent = d.has_vacancy_record ? 'Updating existing vacancy record' : 'New vacancy record for this outlet';
    $('m-type-pill').className = 'pill ' + (d.has_vacancy_record ? 'info' : 'warn');
    M_FIELDS.forEach((f) => {
      let v = d.vacancy[f];
      if (M_DATES.includes(f)) v = toIsoDate(v);
      if (f === 'remarks') v = '';
      $('m-' + f).value = v ?? '';
    });
    $('m-vacancy_since').max = $('m-closed_on').max = todayIso();
    state.closedAutoFilled = false;
    $('m-pending').classList.toggle('hidden', !d.pending_requests.length);
    $('m-pending').textContent = d.pending_requests.length
      ? `Heads up: ${d.pending_requests.length} request(s) for this outlet are already waiting for approval (${d.pending_requests.map((p) => p.request_id).join(', ')}). Submitting another will queue after it.` : '';
    $('m-form').classList.remove('hidden');
    updateDiff();
  } catch (e) {
    state.lookup = null;
    $('m-form').classList.add('hidden');
    $('m-outlet-card').classList.add('hidden');
    toast(e.message, 'error');
  }
}
function todayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function toIsoDate(s) {
  if (!s) return '';
  const d = new Date(s.replace(/-/g, ' '));
  if (isNaN(d)) return '';
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function formValues() {
  const v = {};
  M_FIELDS.forEach((f) => { v[f] = $('m-' + f).value.trim(); });
  ['approved_ba', 'active_ba', 'vacancy', 'on_notice', 'on_leave', 'offered'].forEach((f) => { v[f] = v[f] === '' ? 0 : Number(v[f]); });
  return v;
}
const blank = (x) => (x === '' || x === null || x === undefined ? '—' : x);
function updateDiff() {
  if (!state.lookup) return;
  const cur = state.lookup.vacancy, v = formValues();
  const hintGap = v.approved_ba - v.active_ba;
  $('m-vac-hint').textContent = hintGap >= 0 ? `Approved − Active = ${hintGap}` : 'Active is more than approved';
  $('m-vac-hint').classList.toggle('bad', hintGap >= 0 && v.vacancy !== hintGap);
  // Vacancy reduced -> suggest today as the close date (HR can change it)
  if (v.vacancy < Number(cur.vacancy || 0) && !v.closed_on) { $('m-closed_on').value = todayIso(); v.closed_on = todayIso(); state.closedAutoFilled = true; }
  else if (state.closedAutoFilled && v.vacancy >= Number(cur.vacancy || 0) && v.closed_on === todayIso()) { $('m-closed_on').value = toIsoDate(cur.closed_on); v.closed_on = $('m-closed_on').value; state.closedAutoFilled = false; }
  const changes = M_FIELDS.filter((f) => f !== 'remarks').filter((f) => String(M_DATES.includes(f) ? toIsoDate(cur[f]) : cur[f] ?? '') !== String(v[f]));
  $('m-diff').innerHTML = changes.length
    ? `<b>Changes to submit:</b> ${changes.map((f) => `${M_LABELS[f]} <s>${esc(blank(cur[f]))}</s> → <ins>${esc(blank(v[f]))}</ins>`).join(' · ')}`
    : '<span class="muted">No field changed yet — you can still submit a remarks-only update.</span>';
}
$('m-form').addEventListener('input', updateDiff);
$('m-fetch').onclick = fetchOutlet;
$('m-outlet').addEventListener('change', fetchOutlet);
$('m-outlet').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); fetchOutlet(); } });
$('m-cancel').onclick = () => { state.lookup = null; $('m-form').classList.add('hidden'); $('m-outlet-card').classList.add('hidden'); $('m-outlet').value = ''; $('m-outlet').focus(); };
$('m-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!state.lookup) return;
  const v = formValues();
  if (!v.remarks) { setMsg('m-message', 'Please add remarks explaining the change.', 'error'); $('m-remarks').focus(); return; }
  if (['approved_ba', 'active_ba', 'vacancy', 'on_notice', 'on_leave', 'offered'].some((f) => !Number.isInteger(v[f]) || v[f] < 0)) {
    setMsg('m-message', 'Counts must be whole numbers (0 or more).', 'error'); return;
  }
  $('m-submit').disabled = true;
  setMsg('m-message', 'Submitting…', 'info');
  try {
    const d = await api('/mt/api/vacancy-request', { json: { outlet_code: state.lookup.outlet.outlet_code, ...v } });
    toast(`Request ${d.request_id} submitted for approval.`);
    setMsg('m-message', `Submitted: ${d.request_id}. ${d.excel_message}`, d.excel_synced ? 'ok' : 'warn');
    state.loaded.requests = false;
    state.loaded.vacancy = false;
    $('m-form').classList.add('hidden');
    $('m-outlet-card').classList.add('hidden');
    $('m-outlet').value = '';
    state.lookup = null;
    setTimeout(() => setMsg('m-message', ''), 100);
    toast(d.excel_message, d.excel_synced ? 'ok' : 'warn', 7000);
    if (state.session.admin) refreshPendingBadge();
  } catch (err) {
    setMsg('m-message', err.message, 'error');
  } finally {
    $('m-submit').disabled = false;
  }
});



// ================================================================== PRIMARY & DISPATCH
const D_STATUSES = ['Pending Billing', 'Pending Dispatch', 'Pending Delivery', 'Done'];
state.dMode = 'outlet';
state.dSort = { key: 'invoice', dir: -1 };
const dayLabel = (iso) => (iso ? new Date(iso + 'T00:00:00').toLocaleDateString('en-IN', { day: '2-digit', month: 'short' }) : '—');
const daysBetween = (a, b) => Math.round((new Date(b + 'T00:00:00') - new Date(a + 'T00:00:00')) / 86400000);

async function loadDispatch(force) {
  if (state.loaded.dispatch && !force) return renderDispatch();
  const d = await api('/mt/api/dispatch');
  d.rows.forEach((r) => { r.month = (r.invoice_date || r.order_date || '').slice(0, 7); });
  state.disp = d;
  state.loaded.dispatch = true;
  const months = [...new Set(d.rows.map((r) => r.month).filter(Boolean))].sort();
  const el = $('d-month'), keep = el.value;
  el.innerHTML = '<option value="">All months</option>' + months.slice().reverse().map((m) => `<option value="${m}">${monthLabel(m)}</option>`).join('');
  el.value = months.includes(keep) ? keep : (months[months.length - 1] || '');
  fillSelect('d-zone', uniq(d.rows, 'zone'));
  fillSelect('d-channel', uniq(d.rows, 'channel'));
  renderDispatch();
}

function dispFiltered({ ignoreStatus = false } = {}) {
  const v = (id) => $(id).value;
  const q = normalize(v('d-search'));
  return state.disp.rows.filter((r) => (!v('d-month') || r.month === v('d-month')) && (!v('d-zone') || r.zone === v('d-zone'))
    && (!v('d-channel') || r.channel === v('d-channel')) && (!v('d-cat') || r.category === v('d-cat'))
    && (ignoreStatus || !v('d-status') || r.status === v('d-status'))
    && (!q || normalize([r.customer, r.order_id, r.invoice_no, r.outlet_code, r.db_code, r.awb, state.disp.outlets[r.outlet_code]?.outlet_name].join(' ')).includes(q)));
}

function renderDispatch() {
  const d = state.disp;
  if (!d) return;
  const msgs = [];
  if (!d.configured) msgs.push(d.error || 'No dispatch tracker connected yet.', state.session?.admin ? 'Admin: set DISPATCH_EXCEL_URL in Render, or upload the tracker under Admin Panel → Data source to try it now.' : 'Ask the admin to connect the dispatch tracker.');
  else if (d.error) msgs.push(d.error);
  const unlinked = d.rows.filter((r) => !r.outlet_code);
  if (d.configured && unlinked.length) {
    const multi = unlinked.filter((r) => r.link.startsWith('DB Code matches'));
    msgs.push(`${num(unlinked.length)} of ${num(d.rows.length)} orders (${moneyShort(sum(unlinked, (r) => r.order_value))} ordered) could not be linked to an outlet in the MT Top Sheet: their DB Code isn't in the master's "DB Code/MT Portal Code" column${multi.length ? `, or matches more than one outlet (${[...new Set(multi.map((r) => r.db_code))].join(', ')})` : ''}. They still count in channel and zone totals. Fill the tracker's "OL Code" column to link them.`);
  }
  $('d-msg').classList.toggle('hidden', !msgs.length);
  $('d-msg').innerHTML = msgs.map(esc).join('<br>');
  $('d-body').classList.toggle('hidden', !d.rows.length);
  if (!d.rows.length) return;

  const rows = dispFiltered();
  const inv = rows.filter((r) => r.invoice_value > 0);
  const primary = sum(inv, (r) => r.invoice_value), ordered = sum(rows, (r) => r.order_value);
  const invOrdered = sum(inv, (r) => r.order_value), invQty = sum(inv, (r) => r.invoice_qty), invOrdQty = sum(inv, (r) => r.order_qty);
  const pb = rows.filter((r) => r.status === 'Pending Billing');
  const pipe = rows.filter((r) => r.status === 'Pending Dispatch' || r.status === 'Pending Delivery');
  const oldest = pb.reduce((m, r) => Math.max(m, r.order_date ? daysBetween(r.order_date, d.today) : 0), 0);
  const fg = sum(inv.filter((r) => r.category === 'FG'), (r) => r.invoice_value);
  const kpis = [
    ['Primary (invoice value, incl. GST)', moneyShort(primary), `${num(inv.length)} invoices · FG ${moneyShort(fg)} · Testers ${moneyShort(primary - fg)}`, 'accent'],
    ['Orders received', moneyShort(ordered), `${num(rows.length)} orders`],
    ['Fill rate (value)', pct(invOrdered ? (100 * primary) / invOrdered : null), `Qty fill rate ${pct(invOrdQty ? (100 * invQty) / invOrdQty : null)} · invoiced orders only`],
    ['Short-supplied', moneyShort(invOrdered - primary), 'Ordered − invoiced on billed orders'],
    ['Pending billing', moneyShort(sum(pb, (r) => r.order_value)), `${num(pb.length)} orders${pb.length ? ` · oldest ${oldest} days` : ''}`],
    ['Invoiced, not delivered', moneyShort(sum(pipe, (r) => r.invoice_value)), `${num(pipe.filter((r) => r.status === 'Pending Dispatch').length)} awaiting dispatch · ${num(pipe.filter((r) => r.status === 'Pending Delivery').length)} in transit`],
  ];
  $('d-kpis').innerHTML = kpis.map(([l, v, n, cls]) => `<div class="kpi ${cls || ''}"><span class="kpi-label">${esc(l)}</span><strong>${esc(v)}</strong><span class="kpi-note">${esc(n)}</span></div>`).join('');

  // daily primary
  const byDay = {};
  inv.forEach((r) => { byDay[r.invoice_date] = (byDay[r.invoice_date] || 0) + r.invoice_value; });
  const days = Object.keys(byDay).sort();
  $('d-daily-sub').textContent = days.length ? `${num(days.length)} billing days · ${dayLabel(days[0])} – ${dayLabel(days[days.length - 1])} · average ${moneyShort(primary / days.length)} per billing day` : 'No invoices in this selection';
  drawChart('d-daily', {
    type: 'bar',
    data: { labels: days.map(dayLabel), datasets: [{ label: 'Invoice value', data: days.map((k) => byDay[k]), backgroundColor: COLORS.blue, borderRadius: 4, borderSkipped: 'start', maxBarThickness: 34 }] },
    options: {
      layout: { padding: { top: 20 } },
      scales: { x: { grid: { display: false } }, y: { beginAtZero: true, grid: { color: COLORS.grid }, ticks: { callback: (v) => moneyShort(v) } } },
      plugins: { tooltip: { callbacks: { label: (c) => money(c.parsed.y) } },
        datalabels: { display: 'auto', anchor: 'end', align: 'end', offset: 2, color: '#0f1b2d', font: { size: 10, weight: 600 }, formatter: (v) => moneyShort(v).replace(' ', '') } },
    },
  });

  // ordered vs invoiced by channel
  const G = {};
  rows.forEach((r) => { const g = (G[r.channel || 'Other'] ||= { ord: 0, inv: 0, invOrd: 0 }); g.ord += r.order_value; g.inv += r.invoice_value; if (r.invoice_value > 0) g.invOrd += r.order_value; });
  const ge = Object.entries(G).sort((a, b) => b[1].ord - a[1].ord);
  $('d-ch-box').style.height = Math.max(220, ge.length * 46 + 50) + 'px';
  drawChart('d-channel-chart', {
    type: 'bar',
    data: { labels: ge.map(([k, g]) => [k, g.invOrd ? `fill ${pct((100 * g.inv) / g.invOrd)}` : 'not billed yet']), datasets: [
      { label: 'Ordered', data: ge.map(([, g]) => g.ord), backgroundColor: '#9ec5f4', borderRadius: 4, barPercentage: 0.9, categoryPercentage: 0.75 },
      { label: 'Invoiced', data: ge.map(([, g]) => g.inv), backgroundColor: '#2a78d6', borderRadius: 4, barPercentage: 0.9, categoryPercentage: 0.75 },
    ] },
    options: {
      indexAxis: 'y',
      scales: { x: { beginAtZero: true, grace: '15%', grid: { color: COLORS.grid }, ticks: { callback: (v) => moneyShort(v) } }, y: { grid: { display: false } } },
      plugins: { tooltip: { callbacks: { title: (it) => ge[it[0].dataIndex][0], label: (c) => `${c.dataset.label}: ${money(c.parsed.x)}` } },
        datalabels: { display: true, anchor: 'end', align: 'end', offset: 3, color: '#0f1b2d', font: { size: 10.5, weight: 600 }, formatter: (v) => moneyShort(v).replace(' ', '') } },
      onClick: (e, items) => { if (items.length) { $('d-channel').value = ge[items[0].index][0]; renderDispatch(); } },
    },
  });

  // zone
  const Z = {};
  inv.forEach((r) => { Z[r.zone || '—'] = (Z[r.zone || '—'] || 0) + r.invoice_value; });
  const ze = Object.entries(Z).sort((a, b) => b[1] - a[1]);
  hBar('d-zone-chart', ze.map((x) => x[0]), ze.map((x) => x[1]), { fmt: moneyShort, onClick: (i) => { $('d-zone').value = ze[i][0]; renderDispatch(); } });

  // pipeline (status filter ignored so all stages stay visible)
  const all = dispFiltered({ ignoreStatus: true });
  const pv = D_STATUSES.map((st) => all.filter((r) => r.status === st));
  hBar('d-pipe-chart', D_STATUSES.map((st, i) => [st, `${pv[i].length} orders`]), pv.map((list) => sum(list, (r) => r.order_value)), {
    fmt: moneyShort, colors: ['#eda100', '#5598e7', '#2a78d6', '#1baf7a'],
    onClick: (i) => { $('d-status').value = $('d-status').value === D_STATUSES[i] ? '' : D_STATUSES[i]; renderDispatch(); } });

  // turnaround
  const avg = (k) => { const v = rows.map((r) => r[k]).filter((x) => x !== null && x !== undefined); return [v.length ? sum(v, (x) => x) / v.length : 0, v.length]; };
  const tat = [['Order → Invoice', 'order_to_invoice'], ['Invoice → Dispatch', 'invoice_to_dispatch'], ['Dispatch → Delivery', 'dispatch_to_delivery']].map(([l, k]) => [l, ...avg(k)]);
  hBar('d-tat-chart', tat.map(([l, , n]) => [l, `${n} orders`]), tat.map(([, v]) => Math.round(v * 10) / 10), { fmt: (v) => Number(v).toFixed(1) + ' d' });

  state.dRows = rows;
  renderDispatchTable();
  renderSku();
}

// ---- SKU-wise (lines from the SKU tracker, limited to orders in the current selection)
function skuAgg() {
  const d = state.disp;
  const billed = new Map(state.dRows.map((r) => [r.order_id, r.invoice_value > 0]));
  const S = {};
  (d.sku_lines || []).forEach(([doc, sku, oq, oa, iq, ia]) => {
    if (!billed.has(doc)) return;
    const x = (S[sku] ||= { sku, name: d.sku_names[sku] || '', orders: 0, oq: 0, oa: 0, iq: 0, ia: 0, pq: 0, pa: 0 });
    x.orders++;
    // fill & short-supplied use billed orders only (same rule as the order-level KPIs); unbilled lines = pending billing
    if (billed.get(doc)) { x.oq += oq; x.oa += oa; x.iq += iq; x.ia += ia; } else { x.pq += oq; x.pa += oa; }
  });
  return Object.values(S).map((x) => ({ ...x, fill: x.oq ? (100 * x.iq) / x.oq : null, short: x.oa - x.ia, shortQty: x.oq - x.iq }));
}
state.skuSort = { key: 'ia', dir: -1 };
function renderSku() {
  const d = state.disp;
  const has = (d.sku_lines || []).length > 0;
  $('sku-msg').classList.toggle('hidden', has);
  $('sku-msg').textContent = has ? '' : (d.sku_error || 'No SKU-wise tracker connected. ' + (state.session?.admin ? 'Upload it under Admin Panel → Data source, or set DISPATCH_SKU_EXCEL_URL.' : 'Ask the admin to connect it.'));
  ['sku-box', 'sku-table'].forEach((id) => $(id).classList.toggle('hidden', !has));
  if (!has) { $('sku-sub').textContent = ''; return; }
  let rows = skuAgg();
  const all = rows;
  const T = { oa: sum(all, (x) => x.oa), ia: sum(all, (x) => x.ia), oq: sum(all, (x) => x.oq), iq: sum(all, (x) => x.iq), pa: sum(all, (x) => x.pa) };
  const covered = new Set((d.sku_lines || []).map((l) => l[0]));
  const ordersCovered = state.dRows.filter((r) => covered.has(r.order_id)).length;
  $('sku-sub').textContent = `${num(all.length)} SKUs · ${num(ordersCovered)} of ${num(state.dRows.length)} orders have SKU lines · values ex-GST · billed orders: invoiced ${moneyShort(T.ia)} of ${moneyShort(T.oa)} ordered (qty fill ${pct(T.oq ? (100 * T.iq) / T.oq : null)}) · pending billing ${moneyShort(T.pa)}`;
  const metric = $('sku-chart-metric').value;
  const top = all.slice().sort((a, b) => b[metric] - a[metric]).slice(0, 15).filter((x) => x[metric] > 0);
  $('sku-box').style.height = Math.max(200, top.length * 28 + 50) + 'px';
  hBar('sku-chart', top.map((x) => truncate(x.name || x.sku, 42)), top.map((x) => x[metric]), { fmt: moneyShort, colors: metric === 'short' ? '#eb6834' : COLORS.blue });
  const q = normalize($('sku-search').value);
  if (q) rows = rows.filter((x) => normalize(x.sku + ' ' + x.name).includes(q));
  const { key, dir } = state.skuSort;
  rows = rows.slice().sort((a, b) => { const x = a[key] ?? -1, y = b[key] ?? -1; return (typeof x === 'number' ? x - y : String(x).localeCompare(String(y))) * dir; });
  state.skuTableRows = rows;
  const cols = [['name', 'SKU', (x) => `<b>${esc(x.name || '—')}</b><small>${esc(x.sku)}</small>`], ['orders', 'Orders', (x) => num(x.orders), 'num'],
    ['oq', 'Ordered qty (billed)', (x) => num(x.oq), 'num'], ['iq', 'Invoiced qty', (x) => num(x.iq), 'num'], ['fill', 'Qty fill %', (x) => `<span class="${x.fill !== null && x.fill < 60 ? 'flag-hi' : ''}">${pct(x.fill)}</span>`, 'num'],
    ['ia', 'Invoiced (ex-GST)', (x) => `<b>${moneyShort(x.ia)}</b>`, 'num'], ['short', 'Short-supplied (ex-GST)', (x) => moneyShort(x.short), 'num'],
    ['pa', 'Pending billing (ex-GST)', (x) => (x.pa ? moneyShort(x.pa) : '—'), 'num']];
  $('sku-table').innerHTML = `<thead><tr>${cols.map(([k, l, , c]) => `<th data-sort="${k}" class="${c || ''}" data-dir="${k === key ? (dir > 0 ? 'asc' : 'desc') : ''}">${esc(l)}</th>`).join('')}</tr></thead>
    <tbody>${rows.slice(0, 1000).map((x) => `<tr>${cols.map(([, , f, c]) => `<td class="${c || ''}">${f(x)}</td>`).join('')}</tr>`).join('') || `<tr><td colspan="${cols.length}" class="empty">No SKUs match.</td></tr>`}</tbody>`;
}
$('sku-table').addEventListener('click', (e) => {
  const th = e.target.closest('th[data-sort]');
  if (!th) return;
  const k = th.dataset.sort;
  state.skuSort = { key: k, dir: state.skuSort.key === k ? -state.skuSort.dir : (th.classList.contains('num') ? -1 : 1) };
  renderSku();
});
$('sku-search').addEventListener('input', debounce(renderSku, 150));
$('sku-chart-metric').addEventListener('change', renderSku);
$('sku-export').onclick = () => {
  const keys = ['sku', 'name', 'orders', 'oq', 'iq', 'fill', 'oa', 'ia', 'short', 'pq', 'pa'];
  downloadCsv(`sku_primary_${new Date().toISOString().slice(0, 10)}.csv`, [keys, ...(state.skuTableRows || []).map((x) => keys.map((k) => (typeof x[k] === 'number' ? Math.round(x[k] * 100) / 100 : x[k] ?? '')))]);
};
$('sku-upload').onclick = async () => {
  const f = $('sku-file').files[0];
  if (!f) return setMsg('sku-upload-msg', 'Choose a workbook first.', 'error');
  setMsg('sku-upload-msg', 'Uploading… (large file, may take a few seconds)', 'info');
  try {
    const fd = new FormData();
    fd.append('file', f);
    const d = await api('/mt/api/admin/upload-sku', { method: 'POST', body: fd });
    setMsg('sku-upload-msg', `Loaded ${num(d.lines)} SKU lines (${num(d.skus)} SKUs) · ${num(d.matched_lines)} lines belong to orders in the dispatch tracker`, 'ok');
    state.loaded.dispatch = false;
  } catch (e) { setMsg('sku-upload-msg', e.message, 'error'); }
};

function dispOutletRows(rows) {
  const d = state.disp, G = {};
  rows.forEach((r) => {
    const key = r.outlet_code || 'C:' + r.customer;
    const o = d.outlets[r.outlet_code];
    const g = (G[key] ||= { key, code: r.outlet_code, name: o ? o.outlet_name : r.customer, sub: o ? `${o.city}` : `Not linked · DB ${r.db_code || '—'}`, channel: r.channel, zone: r.zone,
      orders: 0, ordered: 0, invoice: 0, invOrd: 0, pending: 0, lastInv: '', l3m: o ? o.l3m_avg : null });
    g.orders++; g.ordered += r.order_value; g.invoice += r.invoice_value;
    if (r.invoice_value > 0) g.invOrd += r.order_value;
    if (r.status === 'Pending Billing') g.pending += r.order_value;
    if (r.invoice_date > g.lastInv) g.lastInv = r.invoice_date;
  });
  return Object.values(G).map((g) => ({ ...g, fill: g.invOrd ? (100 * g.invoice) / g.invOrd : null, short: g.invOrd - g.invoice, pvs: g.l3m ? (100 * g.invoice) / g.l3m : null }));
}
const D_COLS = {
  outlet: [
    ['name', 'Outlet / customer', (x) => `<b>${esc(x.name)}</b><small>${x.code ? esc(x.code) + ' · ' : ''}${esc(x.sub)}</small>`],
    ['channel', 'Channel', (x) => esc(x.channel)], ['zone', 'Zone', (x) => esc(x.zone)],
    ['orders', 'Orders', (x) => x.orders, 'num'], ['ordered', 'Ordered', (x) => moneyShort(x.ordered), 'num'],
    ['invoice', 'Primary (invoiced)', (x) => `<b>${moneyShort(x.invoice)}</b>`, 'num'], ['fill', 'Fill %', (x) => pct(x.fill), 'num'],
    ['short', 'Short-supplied', (x) => moneyShort(x.short), 'num'], ['pending', 'Pending billing', (x) => (x.pending ? moneyShort(x.pending) : '—'), 'num'],
    ['lastInv', 'Last invoice', (x) => dayLabel(x.lastInv), 'num'],
    ['l3m', 'Secondary L3M / mo', (x) => (x.l3m === null ? '—' : moneyShort(x.l3m)), 'num'],
    ['pvs', 'Primary ÷ secondary', (x) => pct(x.pvs), 'num'],
  ],
  pending: [
    ['order_id', 'Order', (r) => `<b>${esc(r.order_id)}</b><small>${esc(r.category)}</small>`],
    ['customer', 'Customer', (r) => `${esc(state.disp.outlets[r.outlet_code]?.outlet_name || r.customer)}<small>${esc(r.outlet_code || 'DB ' + r.db_code)} · ${esc(r.channel)} · ${esc(r.zone)}</small>`],
    ['status', 'Status', (r) => `<span class="pill ${r.status === 'Pending Billing' ? 'warn' : 'info'}">${esc(r.status)}</span>`],
    ['order_date', 'Ordered', (r) => dayLabel(r.order_date), 'num'],
    ['age', 'Age (days)', (r) => `<span class="${r.age > 7 ? 'flag-hi' : ''}">${r.age ?? '—'}</span>`, 'num'],
    ['order_value', 'Order value', (r) => moneyShort(r.order_value), 'num'], ['invoice_value', 'Invoiced', (r) => (r.invoice_value ? moneyShort(r.invoice_value) : '—'), 'num'],
    ['invoice_no', 'Invoice', (r) => `${esc(r.invoice_no || '—')}${r.invoice_date ? `<small>${dayLabel(r.invoice_date)}</small>` : ''}`],
    ['awb', 'AWB / mode', (r) => `${esc(r.awb || '—')}<small>${esc(r.mode || '')}</small>`],
  ],
};
D_COLS.orders = D_COLS.pending.map((c) => (c[0] === 'age' ? ['delivery_date', 'Delivered', (r) => dayLabel(r.delivery_date), 'num'] : c));

function renderDispatchTable() {
  const mode = state.dMode, today = state.disp.today;
  let rows;
  if (mode === 'outlet') rows = dispOutletRows(state.dRows);
  else {
    rows = state.dRows.filter((r) => mode === 'orders' || r.status !== 'Done').map((r) => ({ ...r, age: r.order_date ? daysBetween(r.order_date, today) : null }));
  }
  const { key, dir } = state.dSort;
  const val = (x) => x[key] ?? -1;
  rows.sort((a, b) => { const x = val(a), y = val(b); return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * dir; });
  state.dTableRows = rows;
  const cols = D_COLS[mode];
  $('d-table-title').textContent = { outlet: 'Outlet / customer-wise primary', pending: 'Pending orders (not yet delivered)', orders: 'All orders' }[mode];
  $('d-table-sub').textContent = mode === 'outlet'
    ? `${num(rows.length)} outlets / customers · secondary = L3M monthly sales from the MT Top Sheet (${monthRange(state.disp.l3m_period)}) · primary ÷ secondary compares this selection's invoices with one month of sell-out`
    : `${num(rows.length)} orders · age = days since the order was received`;
  $('d-table').innerHTML = `<thead><tr>${cols.map(([k, l, , c]) => `<th data-sort="${k}" class="${c || ''}" data-dir="${k === key ? (dir > 0 ? 'asc' : 'desc') : ''}">${esc(l)}</th>`).join('')}</tr></thead>
    <tbody>${rows.slice(0, 1500).map((x) => `<tr ${mode === 'outlet' ? `class="clickable" data-pick="${esc(x.code || x.name)}" title="Show only this outlet (incl. its SKUs)"` : ''}>${cols.map(([, , f, c]) => `<td class="${c || ''}">${f(x)}</td>`).join('')}</tr>`).join('') || `<tr><td colspan="${cols.length}" class="empty">No rows match.</td></tr>`}</tbody>`;
}
$('d-table').addEventListener('click', (e) => {
  const pick = e.target.closest('tr[data-pick]');
  if (pick) {
    $('d-search').value = $('d-search').value === pick.dataset.pick ? '' : pick.dataset.pick;
    renderDispatch();
    $('sku-card').scrollIntoView({ behavior: 'smooth' });
    toast($('d-search').value ? `Showing ${$('d-search').value} only — clear the search box to see all` : 'Showing all outlets', 'ok', 3500);
    return;
  }
  const th = e.target.closest('th[data-sort]');
  if (!th) return;
  const k = th.dataset.sort;
  state.dSort = { key: k, dir: state.dSort.key === k ? -state.dSort.dir : (th.classList.contains('num') ? -1 : 1) };
  renderDispatchTable();
});
document.querySelectorAll('#d-mode .seg-btn').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('#d-mode .seg-btn').forEach((x) => x.classList.toggle('active', x === b));
  state.dMode = b.dataset.mode;
  state.dSort = b.dataset.mode === 'outlet' ? { key: 'invoice', dir: -1 } : { key: b.dataset.mode === 'pending' ? 'age' : 'order_date', dir: -1 };
  renderDispatchTable();
}));
['d-month', 'd-zone', 'd-channel', 'd-cat', 'd-status'].forEach((id) => $(id).addEventListener('change', renderDispatch));
$('d-search').addEventListener('input', debounce(renderDispatch, 200));
$('d-reset').onclick = () => { ['d-zone', 'd-channel', 'd-cat', 'd-status', 'd-search'].forEach((id) => ($(id).value = '')); renderDispatch(); };
$('d-export').onclick = () => {
  const mode = state.dMode;
  const keys = mode === 'outlet' ? ['code', 'name', 'channel', 'zone', 'orders', 'ordered', 'invoice', 'fill', 'short', 'pending', 'lastInv', 'l3m', 'pvs']
    : ['order_id', 'customer', 'outlet_code', 'db_code', 'channel', 'zone', 'category', 'status', 'order_date', 'age', 'order_value', 'invoice_date', 'invoice_no', 'invoice_value', 'dispatch_date', 'delivery_date', 'awb', 'mode'];
  const fmt = (v) => (typeof v === 'number' ? Math.round(v * 100) / 100 : v ?? '');
  downloadCsv(`dispatch_${mode}_${new Date().toISOString().slice(0, 10)}.csv`, [keys, ...state.dTableRows.map((x) => keys.map((k) => fmt(x[k])))]);
};
$('disp-upload').onclick = async () => {
  const f = $('disp-file').files[0];
  if (!f) return setMsg('disp-upload-msg', 'Choose a workbook first.', 'error');
  setMsg('disp-upload-msg', 'Uploading…', 'info');
  try {
    const fd = new FormData();
    fd.append('file', f);
    const d = await api('/mt/api/admin/upload-dispatch', { method: 'POST', body: fd });
    setMsg('disp-upload-msg', `Loaded ${num(d.rows)} orders · ${num(d.invoiced)} invoiced · primary ${moneyShort(d.invoice_value)}`, 'ok');
    state.loaded.dispatch = false;
    loadDataStatus().catch(() => {});
  } catch (e) { setMsg('disp-upload-msg', e.message, 'error'); }
};

// ================================================================== COST ANALYSIS
// CTC amount for a row, using the basis chosen on the page
const sal = (r) => (state.cost?.columns?.has_calc && $('c-basis').value === 'calc' ? r.salary_calc : r.salary);
const C2S = (cost, sales) => (sales > 0 ? (100 * cost) / sales : null);
const pct = (v) => (v === null || v === undefined || !isFinite(v) ? '—' : v.toFixed(1) + '%');
state.costMode = 'outlet';
state.costSort = { key: 'c2s', dir: -1 };

async function loadCost(force) {
  if (state.loaded.cost && !force) return renderCost();
  const d = await api('/mt/api/cost');
  state.cost = d;
  state.loaded.cost = true;
  const outs = Object.values(d.outlets);
  fillSelect('cf-region', uniq(outs, 'region'));
  fillSelect('cf-state', uniq(outs, 'state'));
  fillSelect('cf-channel', uniq(outs, 'channel'));
  renderCost();
}

function costMonths() {
  const d = state.cost;
  const lastDone = d.completed_months[d.completed_months.length - 1];
  // only months that are complete (so sales are final) and present in the salary file
  const all = [...new Set(d.records.map((r) => r.month))].filter((m) => !lastDone || m <= lastDone).sort();
  const n = Number($('c-period').value);
  return n ? all.slice(-n) : all;
}

function renderCost() {
  const d = state.cost;
  if (!d) return;
  const msgs = [];
  if (!d.configured) msgs.push(d.error || 'No salary / incentive file connected yet.', state.session?.admin
    ? 'Admin: set COST_EXCEL_URL in Render, or upload a file under Admin Panel → Data source to try it now.' : 'Ask the admin to connect the salary file.');
  else if (d.error) msgs.push(d.error);
  (d.warnings || []).forEach((w) => msgs.push(w));
  $('cost-msg').classList.toggle('hidden', !msgs.length);
  $('cost-msg').innerHTML = msgs.map(esc).join('<br>');
  const months = costMonths();
  $('cost-body').classList.toggle('hidden', !d.records.length || !months.length);
  if (!d.records.length || !months.length) return;

  const thr = Number($('c-threshold').value) || 20;
  const f = { region: $('cf-region').value, state: $('cf-state').value, channel: $('cf-channel').value };
  const cols = d.columns || {};
  const hasInc = !!cols.has_incentive && d.records.some((r) => r.incentive);
  $('c-basis').classList.toggle('hidden', !cols.has_calc);
  document.querySelectorAll('#view-cost .inc-only').forEach((el) => el.classList.toggle('hidden', !hasInc));
  $('c-cost-month-sub').textContent = hasInc ? 'CTC + incentive per month' : `CTC per month${cols.has_calc ? ($('c-basis').value === 'calc' ? ' · actual (prorated for days worked)' : ' · full-month rate') : ''} · no incentive column in the file`;
  const baBtn = document.querySelector('#c-mode [data-mode="ba"]');
  baBtn.disabled = !cols.has_emp;
  baBtn.title = cols.has_emp ? '' : 'The CTC file has no Employee Code / BA Name column, so a BA-wise view is not possible';
  if (!cols.has_emp && state.costMode === 'ba') { state.costMode = 'outlet'; document.querySelectorAll('#c-mode .seg-btn').forEach((x) => x.classList.toggle('active', x.dataset.mode === 'outlet')); }
  state.costHasInc = hasInc;
  const okOutlet = (o) => o && (!f.region || o.region === f.region) && (!f.state || o.state === f.state) && (!f.channel || o.channel === f.channel);
  const mset = new Set(months);
  const recs = d.records.filter((r) => mset.has(r.month) && okOutlet(d.outlets[r.outlet_code]));

  // ---- per outlet & per month aggregates
  const byOutlet = {}, byMonth = {};
  months.forEach((m) => (byMonth[m] = { salary: 0, incentive: 0, sales: 0, outlets: new Set() }));
  recs.forEach((r) => {
    const o = d.outlets[r.outlet_code];
    const x = (byOutlet[r.outlet_code] ||= { code: r.outlet_code, ...o, salary: 0, incentive: 0, baMonths: 0, bas: new Set(), months: new Set() });
    const c = sal(r);
    x.salary += c; x.incentive += r.incentive; if (c > 0) x.baMonths++; x.months.add(r.month);
    const mm = byMonth[r.month]; mm.salary += c; mm.incentive += r.incentive; mm.outlets.add(r.outlet_code); if (c > 0) mm.bas = (mm.bas || 0) + 1;
  });
  Object.values(byOutlet).forEach((x) => {
    x.cost = x.salary + x.incentive;
    x.sales = [...x.months].reduce((a, m) => a + Number(d.outlets[x.code].sales[m] || 0), 0);
    x.target = [...x.months].reduce((a, m) => a + Number(d.outlets[x.code].target[m] || 0), 0);
    x.c2s = C2S(x.cost, x.sales); x.c2t = C2S(x.cost, x.target);
    x.ach = x.target ? (100 * x.sales) / x.target : null;
    x.nMonths = x.months.size; x.avgBA = x.baMonths / Math.max(1, x.nMonths);
    x.flag = x.c2s === null ? x.cost > 0 : x.c2s > thr;
  });
  months.forEach((m) => { const mm = byMonth[m]; mm.outlets.forEach((c) => { mm.sales += Number(d.outlets[c].sales[m] || 0); }); });

  // ---- KPIs
  const outs = Object.values(byOutlet);
  const T = { salary: sum(outs, (x) => x.salary), incentive: sum(outs, (x) => x.incentive), sales: sum(outs, (x) => x.sales), target: sum(outs, (x) => x.target), baMonths: sum(outs, (x) => x.baMonths) };
  T.cost = T.salary + T.incentive;
  const flagged = outs.filter((x) => x.flag).length;
  const period = months.length === 1 ? monthLabel(months[0]) : `${monthLabel(months[0])} – ${monthLabel(months[months.length - 1])} (${months.length} mo)`;
  const kpis = [
    ['Total BA CTC', moneyShort(T.cost), period, 'accent'],
    hasInc ? ['Salary / Incentive', `${moneyShort(T.salary)} / ${moneyShort(T.incentive)}`, `Incentive = ${pct(T.cost ? (100 * T.incentive) / T.cost : null)} of cost`]
      : ['BAs paid / month', (T.baMonths / Math.max(1, months.length)).toFixed(0), `${num(outs.length)} outlets with CTC`],
    ['Sales (same outlets)', moneyShort(T.sales), `${pct(T.target ? (100 * T.sales) / T.target : null)} of target`],
    ['Cost-to-sales', pct(C2S(T.cost, T.sales)), `Cost-to-potential (target): ${pct(C2S(T.cost, T.target))}`],
    ['CTC per BA / month', moneyShort(T.baMonths ? T.cost / T.baMonths : 0), hasInc ? `Incentive per BA / month ${moneyShort(T.baMonths ? T.incentive / T.baMonths : 0)}` : 'Average across BAs paid'],
    ['Outlets flagged', `${num(flagged)} of ${num(outs.length)}`, `Cost-to-sales above ${thr}%`],
  ];
  $('cost-kpis').innerHTML = kpis.map(([l, v, n, cls]) => `<div class="kpi ${cls || ''}"><span class="kpi-label">${esc(l)}</span><strong>${esc(v)}</strong><span class="kpi-note">${esc(n)}</span></div>`).join('');

  // ---- monthly charts
  drawChart('c-cost-month', {
    type: 'bar',
    data: { labels: months.map(monthLabel), datasets: [
      { label: 'CTC', data: months.map((m) => byMonth[m].salary), backgroundColor: '#2a78d6', stack: 'c', borderRadius: hasInc ? 0 : 4, borderSkipped: hasInc ? false : 'start', borderColor: '#fff', borderWidth: hasInc ? { top: 2 } : 0 },
      ...(hasInc ? [{ label: 'Incentive', data: months.map((m) => byMonth[m].incentive), backgroundColor: '#1baf7a', stack: 'c', borderRadius: { topLeft: 4, topRight: 4 }, borderSkipped: false }] : []),
    ] },
    options: {
      layout: { padding: { top: 20 } },
      scales: { x: { stacked: true, grid: { display: false } }, y: { stacked: true, beginAtZero: true, grid: { color: COLORS.grid }, ticks: { callback: (v) => moneyShort(v) } } },
      plugins: {
        tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${money(c.parsed.y)}`, footer: (it) => `Total: ${money(byMonth[months[it[0].dataIndex]].salary + byMonth[months[it[0].dataIndex]].incentive)}` } },
        datalabels: { display: true, font: { size: 10, weight: 600 },
          color: (c) => (c.datasetIndex === 1 || !hasInc ? '#0f1b2d' : '#fff'),
          anchor: (c) => (c.datasetIndex === 1 || !hasInc ? 'end' : 'center'), align: (c) => (c.datasetIndex === 1 || !hasInc ? 'end' : 'center'),
          formatter: (v, c) => (c.datasetIndex === 1 ? 'Σ ' + moneyShort(byMonth[months[c.dataIndex]].salary + v).replace(' ', '') : moneyShort(v).replace(' ', '')) },
      },
    },
  });
  const c2sM = months.map((m) => C2S(byMonth[m].salary + byMonth[m].incentive, byMonth[m].sales));
  drawChart('c-c2s-month', {
    type: 'line',
    data: { labels: months.map(monthLabel), datasets: [
      { label: 'Cost-to-sales %', data: c2sM, borderColor: COLORS.blue, backgroundColor: COLORS.blueSoft, fill: true, borderWidth: 2, pointRadius: 3, cubicInterpolationMode: 'monotone' },
      { label: 'Flag level', data: months.map(() => thr), borderColor: '#e34948', borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0, fill: false },
    ] },
    options: {
      layout: { padding: { top: 20, right: 20 } },
      scales: { x: { grid: { display: false } }, y: { beginAtZero: true, grid: { color: COLORS.grid }, ticks: { callback: (v) => v + '%' } } },
      plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${pct(c.parsed.y)}` } },
        datalabels: { display: (c) => c.datasetIndex === 0, align: 'top', color: '#1c5cab', font: { size: 10, weight: 700 }, formatter: (v) => pct(v) } },
    },
  });

  // ---- by group
  const gk = $('c-group').value, G = {};
  outs.forEach((x) => { const k = x[gk] || 'Unassigned'; const g = (G[k] ||= { cost: 0, sales: 0, target: 0 }); g.cost += x.cost; g.sales += x.sales; g.target += x.target; });
  const ge = Object.entries(G).map(([k, g]) => [k, C2S(g.cost, g.sales), g]).filter((e) => e[1] !== null).sort((a, b) => b[1] - a[1]).slice(0, 15);
  $('c-group-box').style.height = Math.max(200, ge.length * 30 + 50) + 'px';
  $('c-group-sub').textContent = `Higher = more BA cost per ₹ of sales · red bars are above ${thr}%`;
  hBar('c-c2s-group', ge.map((e) => e[0]), ge.map((e) => e[1]), { fmt: (v) => pct(Number(v)), colors: ge.map((e) => (e[1] > thr ? '#e34948' : '#2a78d6')),
    onClick: (i) => { const sel = { channel: 'cf-channel', region: 'cf-region', state: 'cf-state' }[gk]; $(sel).value = ge[i][0]; renderCost(); } });

  state.costOutlets = outs;
  state.costRecs = recs;
  state.costMonthsSel = months;
  state.costThr = thr;
  renderCostTable();
}

function costBaRows() {
  const d = state.cost, thr = state.costThr;
  // BAs per outlet per month, to attribute each outlet's sales across its BAs
  const perOM = {};
  state.costRecs.forEach((r) => { perOM[r.outlet_code + '|' + r.month] = (perOM[r.outlet_code + '|' + r.month] || 0) + 1; });
  const B = {};
  state.costRecs.forEach((r) => {
    const key = (r.emp_code || r.ba_name || '?') + '|' + r.outlet_code;
    const o = d.outlets[r.outlet_code];
    const x = (B[key] ||= { emp: r.emp_code, name: r.ba_name, code: r.outlet_code, outlet_name: o.outlet_name, channel: o.channel, city: o.city, state: o.state, salary: 0, incentive: 0, months: 0, salesShare: 0 });
    x.salary += sal(r); x.incentive += r.incentive; x.months++;
    x.salesShare += Number(o.sales[r.month] || 0) / perOM[r.outlet_code + '|' + r.month];
  });
  return Object.values(B).map((x) => { x.cost = x.salary + x.incentive; x.c2s = C2S(x.cost, x.salesShare); x.incPct = x.cost ? (100 * x.incentive) / x.cost : 0; x.flag = x.c2s === null ? x.cost > 0 : x.c2s > thr; return x; });
}

const COST_COLS = {
  outlet: [
    ['outlet_name', 'Outlet', (x) => `<b>${x.flag ? '<span class="flag-dot" title="Above flag level"></span>' : ''}${esc(x.outlet_name)}</b><small>${esc(x.code)} · ${esc(x.channel)} · ${esc(x.city)}</small>`],
    ['category', 'Category', (x) => esc(x.category || '—')],
    ['avgBA', 'BAs (avg)', (x) => x.avgBA.toFixed(1), 'num'],
    ['salary', 'CTC', (x) => moneyShort(x.salary), 'num'],
    ['incentive', 'Incentive', (x) => moneyShort(x.incentive), 'num', 'inc'],
    ['cost', 'Total cost', (x) => `<b>${moneyShort(x.cost)}</b>`, 'num'],
    ['target', 'Potential (target)', (x) => moneyShort(x.target), 'num'],
    ['sales', 'Sales', (x) => moneyShort(x.sales), 'num'],
    ['ach', 'Ach. %', (x) => pct(x.ach), 'num'],
    ['c2s', 'Cost-to-sales', (x) => `<span class="${x.flag ? 'flag-hi' : ''}">${pct(x.c2s)}</span>`, 'num'],
    ['c2t', 'Cost-to-potential', (x) => pct(x.c2t), 'num'],
  ],
  ba: [
    ['name', 'BA', (x) => `<b>${x.flag ? '<span class="flag-dot"></span>' : ''}${esc(x.name || '—')}</b><small>${esc(x.emp || '')}</small>`],
    ['outlet_name', 'Outlet', (x) => `${esc(x.outlet_name)}<small>${esc(x.code)} · ${esc(x.channel)}</small>`],
    ['months', 'Months', (x) => x.months, 'num'],
    ['salary', 'Salary', (x) => moneyShort(x.salary), 'num'],
    ['incentive', 'Incentive', (x) => moneyShort(x.incentive), 'num'],
    ['incPct', 'Incentive % of pay', (x) => pct(x.incPct), 'num'],
    ['cost', 'Total cost', (x) => `<b>${moneyShort(x.cost)}</b>`, 'num'],
    ['salesShare', 'Sales per BA', (x) => moneyShort(x.salesShare), 'num'],
    ['c2s', 'Cost-to-sales', (x) => `<span class="${x.flag ? 'flag-hi' : ''}">${pct(x.c2s)}</span>`, 'num'],
  ],
};
function renderCostTable() {
  if (!state.costOutlets) return;
  const mode = state.costMode;
  let rows = mode === 'outlet' ? state.costOutlets : costBaRows();
  const q = normalize($('c-search').value);
  if (q) rows = rows.filter((x) => { const t = normalize([x.code, x.outlet_name, x.name, x.emp, x.city, x.state, x.channel].join(' ')); return q.split(' ').every((w) => t.includes(w)); });
  if ($('c-only-flag').checked) rows = rows.filter((x) => x.flag);
  const cols = COST_COLS[mode].filter((c) => c[4] !== 'inc' || state.costHasInc);
  const { key, dir } = state.costSort;
  const val = (x) => (x[key] ?? (typeof x[key] === 'number' ? 0 : -1));
  rows = rows.slice().sort((a, b) => { const x = val(a), y = val(b); return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))) * dir; });
  state.costTableRows = rows;
  $('c-table-title').textContent = mode === 'outlet' ? 'Outlet-wise cost vs sales & potential' : 'BA-wise cost vs sales';
  $('c-table-sub').textContent = `${num(rows.length)} ${mode === 'outlet' ? 'outlets' : 'BAs'} · ${monthRange(state.costMonthsSel)} · potential = monthly target in the MT Top Sheet${mode === 'ba' ? ' · sales per BA = outlet sales split equally among its BAs each month' : ''}`;
  $('c-table').innerHTML = `<thead><tr>${cols.map(([k, l, , c]) => `<th data-sort="${k}" class="${c || ''}" data-dir="${k === key ? (dir > 0 ? 'asc' : 'desc') : ''}">${esc(l)}</th>`).join('')}</tr></thead>
    <tbody>${rows.slice(0, 1000).map((x) => `<tr>${cols.map(([, , f, c]) => `<td class="${c || ''}">${f(x)}</td>`).join('')}</tr>`).join('') || `<tr><td colspan="${cols.length}" class="empty">No rows match.</td></tr>`}</tbody>`;
}
$('c-table').addEventListener('click', (e) => {
  const th = e.target.closest('th[data-sort]');
  if (!th) return;
  const k = th.dataset.sort;
  state.costSort = { key: k, dir: state.costSort.key === k ? -state.costSort.dir : (th.classList.contains('num') ? -1 : 1) };
  renderCostTable();
});
document.querySelectorAll('#c-mode .seg-btn').forEach((b) => b.addEventListener('click', () => {
  document.querySelectorAll('#c-mode .seg-btn').forEach((x) => x.classList.toggle('active', x === b));
  state.costMode = b.dataset.mode;
  state.costSort = { key: 'c2s', dir: -1 };
  renderCostTable();
}));
['c-period', 'c-basis', 'cf-region', 'cf-state', 'cf-channel', 'c-group'].forEach((id) => $(id).addEventListener('change', renderCost));
$('c-threshold').addEventListener('input', debounce(renderCost, 250));
$('c-search').addEventListener('input', debounce(renderCostTable, 150));
$('c-only-flag').addEventListener('change', renderCostTable);
$('c-reset').onclick = () => { ['cf-region', 'cf-state', 'cf-channel', 'c-search'].forEach((id) => ($(id).value = '')); $('c-period').value = '3'; $('c-threshold').value = '20'; $('c-only-flag').checked = false; renderCost(); };
$('c-export').onclick = () => {
  const cols = COST_COLS[state.costMode];
  const raw = { outlet: ['code', 'outlet_name', 'channel', 'city', 'state', 'region', 'category', 'avgBA', 'salary', 'incentive', 'cost', 'target', 'sales', 'ach', 'c2s', 'c2t', 'flag'],
    ba: ['emp', 'name', 'code', 'outlet_name', 'channel', 'months', 'salary', 'incentive', 'incPct', 'cost', 'salesShare', 'c2s', 'flag'] }[state.costMode];
  const fmt = (v) => (typeof v === 'number' ? Math.round(v * 10) / 10 : v);
  downloadCsv(`cost_${state.costMode}_${new Date().toISOString().slice(0, 10)}.csv`, [raw, ...state.costTableRows.map((x) => raw.map((k) => fmt(x[k])))]);
  void cols;
};

// ================================================================== REQUESTS
const statusPill = (s) => `<span class="pill ${s === 'Approved' ? 'good' : s === 'Rejected' ? 'bad' : 'warn'}">${esc(s)}</span>`;
const changesTable = (changes) => `<table class="diff-table"><tbody>${changes.map((c) => `<tr><th>${esc(c.label)}</th><td><s>${esc(c.old === '' ? '—' : c.old)}</s></td><td>→</td><td><ins>${esc(c.new === '' ? '—' : c.new)}</ins></td></tr>`).join('')}</tbody></table>`;

async function loadMyRequests() {
  const d = await api('/mt/api/my-vacancy-requests');
  $('my-requests').innerHTML = d.requests.length ? d.requests.map((r) => `<div class="req-card">
      <div class="req-head"><div><b>${esc(r.outlet_name)}</b> <span class="muted">${esc(r.outlet_code)}</span></div>${statusPill(r.status)}</div>
      <div class="muted small">${esc(r.request_id)} · ${r.request_type === 'new' ? 'New vacancy record' : 'Update'} · submitted ${esc(fmtDateTime(r.created_at))}</div>
      ${changesTable(r.changes)}
      ${r.status !== 'Pending' ? `<div class="review-note">${esc(r.status)} by ${esc(r.reviewed_by)} on ${esc(fmtDateTime(r.reviewed_at))}${r.review_remarks ? ` — “${esc(r.review_remarks)}”` : ''}</div>` : ''}
    </div>`).join('') : '<div class="empty">You haven’t submitted any requests yet.</div>';
}
$('req-refresh').onclick = () => loadMyRequests().catch((e) => toast(e.message, 'error'));

// ================================================================== ADMIN
async function refreshPendingBadge() {
  try {
    const d = await api('/mt/api/admin-vacancy-requests');
    state.admin.requests = d.requests;
    state.admin.syncConfigured = d.excel_sync_configured;
    const n = d.requests.filter((r) => r.status === 'Pending').length;
    $('pending-badge').textContent = n;
    $('pending-badge').classList.toggle('hidden', !n);
    $('tab-pending-count').textContent = n;
  } catch (e) { /* non-fatal */ }
}
async function loadAdmin() {
  await refreshPendingBadge();
  $('admin-sync-note').classList.toggle('hidden', !!state.admin.syncConfigured);
  $('admin-sync-note').textContent = 'SharePoint Changes Excel sync is not configured, so requests and approvals are saved in the app only (and are lost if Render redeploys without a persistent disk). Use “Export requests & audit to Excel” to keep a copy, or finish the Graph setup in CHANGE_REQUEST_SETUP.txt.';
  renderAdminPending();
  renderAdminHistory();
  const active = document.querySelector('#admin-tabs .tab.active').dataset.tab;
  if (active === 'audit') loadAudit();
  if (active === 'data') loadDataStatus();
}
function renderAdminPending() {
  const pending = state.admin.requests.filter((r) => r.status === 'Pending');
  $('tab-pending').innerHTML = pending.length ? pending.map((r) => `<div class="req-card" data-id="${esc(r.request_id)}">
      <div class="req-head"><div><b>${esc(r.outlet_name)}</b> <span class="muted">${esc(r.outlet_code)} · ${esc([r.city, r.state].filter(Boolean).join(', '))}</span></div>${statusPill(r.status)}</div>
      <div class="muted small">${esc(r.request_id)} · ${r.request_type === 'new' ? 'New vacancy record' : 'Update'} · by ${esc(r.requested_by)} · ${esc(fmtDateTime(r.created_at))}${r.excel_synced ? '' : ' · <span class="warn-text">not yet in Excel</span>'}</div>
      ${changesTable(r.changes)}
      <div class="review-row"><input class="review-remarks" placeholder="Review remarks (required to reject)"><button class="btn primary sm" data-action="Approved">Approve</button><button class="btn danger sm" data-action="Rejected">Reject</button></div>
    </div>`).join('') : '<div class="card empty">Nothing waiting for approval. 🎉</div>';
}
$('tab-pending').addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-action]');
  if (!btn) return;
  const card = btn.closest('.req-card');
  const remarks = card.querySelector('.review-remarks').value.trim();
  const action = btn.dataset.action;
  if (action === 'Rejected' && !remarks) { toast('Add a remark so HR knows why it was rejected.', 'error'); card.querySelector('.review-remarks').focus(); return; }
  card.querySelectorAll('button').forEach((b) => (b.disabled = true));
  try {
    const d = await api(`/mt/api/vacancy-request/${encodeURIComponent(card.dataset.id)}/review`, { json: { action, remarks } });
    toast(`${card.dataset.id} ${action.toLowerCase()}. ${d.excel_message}`, d.excel_synced ? 'ok' : 'warn', 6000);
    state.loaded.vacancy = false;
    state.loaded.hrOutlets = false;
    await loadAdmin();
  } catch (err) {
    toast(err.message, 'error', 9000);
    card.querySelectorAll('button').forEach((b) => (b.disabled = false));
  }
});
function renderAdminHistory() {
  const rows = state.admin.requests;
  $('tab-history').innerHTML = `<div class="card"><div class="table-wrap"><table class="data-table"><thead><tr><th>Request</th><th>Outlet</th><th>Changes</th><th>By</th><th>Submitted</th><th>Status</th><th>Reviewed</th></tr></thead><tbody>
    ${rows.length ? rows.map((r) => `<tr><td>${esc(r.request_id)}</td><td><b>${esc(r.outlet_name)}</b><small>${esc(r.outlet_code)}</small></td>
      <td class="small">${r.changes.map((c) => `${esc(c.label)}: ${esc(c.old === '' ? '—' : c.old)} → ${esc(c.new === '' ? '—' : c.new)}`).join('<br>')}</td>
      <td>${esc(r.requested_by)}</td><td>${esc(fmtDateTime(r.created_at))}</td><td>${statusPill(r.status)}</td>
      <td class="small">${r.reviewed_by ? `${esc(r.reviewed_by)}<br>${esc(fmtDateTime(r.reviewed_at))}${r.review_remarks ? '<br>“' + esc(r.review_remarks) + '”' : ''}` : '—'}</td></tr>`).join('')
      : '<tr><td colspan="7" class="empty">No requests yet.</td></tr>'}</tbody></table></div></div>`;
}
async function loadAudit() {
  const d = await api('/mt/api/admin-audit-log');
  $('tab-audit').innerHTML = `<div class="card"><div class="table-wrap"><table class="data-table"><thead><tr><th>When</th><th>Request</th><th>Action</th><th>By</th><th>Role</th><th>Remarks</th></tr></thead><tbody>
    ${d.logs.length ? d.logs.map((l) => `<tr><td>${esc(fmtDateTime(l.timestamp))}</td><td>${esc(l.request_id)}</td><td>${esc(l.action)}</td><td>${esc(l.performed_by)}</td><td>${esc(l.user_role)}</td><td>${esc(l.remarks)}</td></tr>`).join('')
      : '<tr><td colspan="6" class="empty">No audit entries yet.</td></tr>'}</tbody></table></div></div>`;
}
async function loadDataStatus() {
  const s = await api('/mt/api/admin/status');
  const items = [['Source', s.source], ['Loaded', fmtDateTime(s.updated)], ['Outlets', num(s.outlets)], ['Vacancy rows', num(s.vacancies)],
    ['Auto-refresh', `every ${s.refresh_minutes} min`], ['Users in Access Master', num(s.access_users)],
    ['SharePoint link set', s.sharepoint_url_set ? 'Yes' : 'No'], ['Changes Excel sync', s.excel_sync_configured ? 'Configured' : 'Not configured']];
  $('data-status').innerHTML = items.map(([k, v]) => `<div><label>${esc(k)}</label><b>${esc(v)}</b></div>`).join('')
    + (s.error ? `<div class="message warn wide">Last SharePoint error: ${esc(s.error)}</div>` : '');
  $('disp-status').innerHTML = [['Dispatch tracker', s.dispatch_source || 'Not connected'], ['Orders loaded', num(s.dispatch_rows)], ['SKU-wise file', s.sku_source || 'Not connected'], ['SKU lines', num(s.sku_lines)]].map(([k, v]) => `<div><label>${esc(k)}</label><b>${esc(v)}</b></div>`).join('')
    + (s.dispatch_error && !s.dispatch_rows ? `<div class="message warn wide">${esc(s.dispatch_error)}</div>` : '');
  $('tester-status').innerHTML = (s.tester_files || []).map((f) => `<div><label>${esc(f.label)}</label><b>${f.loaded ? esc(num(f.count) + ' ' + f.unit) : 'Not connected'}</b></div>`).join('')
    + (s.tester_files || []).filter((f) => f.error).map((f) => `<div class="message warn wide">${esc(f.error)}</div>`).join('');
  $('cost-status').innerHTML = [['Salary file', s.cost_source || 'Not connected'], ['Rows loaded', num(s.cost_rows)]].map(([k, v]) => `<div><label>${esc(k)}</label><b>${esc(v)}</b></div>`).join('')
    + (s.cost_error && !s.cost_rows ? `<div class="message warn wide">${esc(s.cost_error)}</div>` : '');
}
document.querySelectorAll('#admin-tabs .tab').forEach((t) => t.addEventListener('click', () => {
  document.querySelectorAll('#admin-tabs .tab').forEach((x) => x.classList.toggle('active', x === t));
  ['pending', 'history', 'audit', 'data'].forEach((k) => $('tab-' + k).classList.toggle('hidden', k !== t.dataset.tab));
  if (t.dataset.tab === 'audit') loadAudit().catch((e) => toast(e.message, 'error'));
  if (t.dataset.tab === 'data') loadDataStatus().catch((e) => toast(e.message, 'error'));
}));
function afterDataChange() {
  state.loaded = {};
  map.instance && map.layer && map.instance.removeLayer(map.layer);
  map.instance && map.labels && map.instance.removeLayer(map.labels);
  loadDataStatus().catch(() => {});
}
$('refresh-data').onclick = async () => {
  setMsg('refresh-message', 'Downloading from SharePoint…', 'info');
  $('refresh-data').disabled = true;
  try {
    const d = await api('/mt/api/admin/refresh-data', { method: 'POST' });
    setMsg('refresh-message', `Refreshed · ${num(d.outlets)} outlets loaded.`, 'ok');
    afterDataChange();
  } catch (e) { setMsg('refresh-message', e.message, 'error'); } finally { $('refresh-data').disabled = false; }
};
$('cost-upload').onclick = async () => {
  const f = $('cost-file').files[0];
  if (!f) return setMsg('cost-upload-msg', 'Choose a workbook first.', 'error');
  setMsg('cost-upload-msg', 'Uploading…', 'info');
  try {
    const fd = new FormData();
    fd.append('file', f);
    const d = await api('/mt/api/admin/upload-cost', { method: 'POST', body: fd });
    setMsg('cost-upload-msg', `Loaded ${num(d.rows)} rows · months ${d.months.length ? monthRange(d.months) : '—'}${d.warnings.length ? ' · ' + d.warnings.join(' ') : ''}`, d.warnings.length ? 'warn' : 'ok');
    state.loaded.cost = false;
    loadDataStatus().catch(() => {});
  } catch (e) { setMsg('cost-upload-msg', e.message, 'error'); }
};
$('tester-upload').onclick = async () => {
  const f = $('tester-file').files[0];
  if (!f) return setMsg('tester-upload-msg', 'Choose a workbook first.', 'error');
  setMsg('tester-upload-msg', 'Uploading and reading…', 'info');
  try {
    const fd = new FormData();
    fd.append('file', f);
    fd.append('kind', $('tester-kind').value);
    const d = await api('/mt/api/admin/upload-tester', { method: 'POST', body: fd });
    const st = d.files.find((x) => x.kind === $('tester-kind').value);
    setMsg('tester-upload-msg', `Loaded ${st.label}: ${num(st.count)} ${st.unit}.`, 'ok');
    state.loaded.tester = false;
    loadDataStatus().catch(() => {});
  } catch (e) { setMsg('tester-upload-msg', e.message, 'error'); }
};
$('override-link').onclick = async () => {
  setMsg('override-message', 'Loading…', 'info');
  try {
    const d = await api('/mt/api/load-link', { json: { url: $('override-url').value } });
    setMsg('override-message', `Loaded ${num(d.outlets)} outlets, ${num(d.vacancies)} vacancy rows.`, 'ok');
    afterDataChange();
  } catch (e) { setMsg('override-message', e.message, 'error'); }
};
$('override-upload').onclick = async () => {
  const f = $('override-file').files[0];
  if (!f) return setMsg('override-message', 'Choose a workbook first.', 'error');
  setMsg('override-message', 'Uploading…', 'info');
  try {
    const fd = new FormData();
    fd.append('file', f);
    const d = await api('/mt/api/upload', { method: 'POST', body: fd });
    setMsg('override-message', `Loaded ${num(d.outlets)} outlets, ${num(d.vacancies)} vacancy rows.`, 'ok');
    afterDataChange();
  } catch (e) { setMsg('override-message', e.message, 'error'); }
};


// ================================================================== TESTER REQUEST
const T = { meta: null, chain: '', picked: new Map(), up: { po: null, tester: null }, result: null, activeIdx: -1 };

function resetTester() {
  T.chain = '';
  T.picked.clear();
  T.up = { po: null, tester: null };
  T.result = null;
  if (!$('view-tester')) return;
  document.querySelectorAll('.t-upload').forEach((el) => renderUploader(el.dataset.kind));
  $('t-result').classList.add('hidden');
  setMsg('t-gen-msg', '');
  renderChips();
  syncStoreInputs();
  updateGenerate();
}

async function loadTester(force) {
  if (state.loaded.tester && !force) return;
  const d = await api('/mt/api/tester/meta');
  T.meta = d;
  state.loaded.tester = true;
  const sel = $('t-chain');
  const keep = T.chain;
  sel.innerHTML = '<option value="">Choose a chain…</option>' + d.chains.map((c) => `<option value="${esc(c.name)}">${esc(c.name)} (${num(c.stores)} stores)</option>`).join('');
  sel.value = d.chains.some((c) => c.name === keep) ? keep : '';
  if (sel.value !== keep) { T.chain = ''; T.picked.clear(); }
  const miss = d.missing || [];
  const box = $('t-files-msg');
  box.classList.toggle('hidden', !miss.length);
  box.innerHTML = miss.length ? '<b>Some tester master files are not available, so requests cannot be generated yet.</b><br>' + miss.map(esc).join('<br>') : '';
  $('t-gen-sub').textContent = `Today ${fmtD(d.today)} · Demand in L3M counts orders received from ${fmtD(d.l3m_from)} to today.`;
  document.querySelectorAll('.t-upload').forEach((el) => { if (!T.up[el.dataset.kind]) renderUploader(el.dataset.kind); });
  renderChips();
  syncStoreInputs();
  updateGenerate();
}

function fmtD(iso) {
  if (!iso) return '';
  const [y, m, d] = iso.split('-');
  return `${d}-${m}-${y.slice(2)}`;
}

// ---- chain & store picker
function chainStores() {
  return (T.meta?.stores || []).filter((s) => s.chain === T.chain);
}
function storeLabel(s) {
  return `${s.code || '—'} – ${s.name}`;
}
function storeMatches(q) {
  const list = chainStores();
  const query = q.trim().toLowerCase();
  if (!query) return list;
  const tokens = query.split(/\s+/);
  const scored = [];
  for (const s of list) {
    const codes = s.codes.map((c) => c.toLowerCase());
    let score = 0;
    if (codes.includes(query)) score = 100;
    else if (codes.some((c) => c.startsWith(query))) score = 80;
    else if (codes.some((c) => c.includes(query))) score = 60;
    const hay = `${s.name} ${s.location} ${s.codes.join(' ')}`.toLowerCase();
    if (!score && tokens.every((t) => hay.includes(t))) score = 40;
    if (score) scored.push([score, s]);
  }
  scored.sort((a, b) => b[0] - a[0] || a[1].name.localeCompare(b[1].name));
  return scored.map((x) => x[1]);
}
function syncStoreInputs() {
  const on = !!T.chain;
  $('t-store-q').disabled = !on;
  $('t-store-q').placeholder = on ? 'Search by store code (DB / Site code) or part of the store name…' : 'Choose a chain first';
  $('t-store-all').disabled = !on;
  $('t-store-clear').disabled = !on || !T.picked.size;
  const q = $('t-store-q').value.trim();
  const n = on ? (q ? storeMatches(q).length : chainStores().length) : 0;
  $('t-store-all').textContent = q ? `Select all matches (${num(n)})` : `Select all (${num(n)})`;
}
function renderStoreResults() {
  const box = $('t-store-results');
  const q = $('t-store-q').value;
  if (!T.chain || document.activeElement !== $('t-store-q') && !q) { box.classList.add('hidden'); return; }
  const list = storeMatches(q);
  T.activeIdx = Math.min(T.activeIdx, list.length - 1);
  box.classList.remove('hidden');
  box.innerHTML = list.length
    ? list.slice(0, 60).map((s, i) => `<button type="button" data-id="${esc(s.id)}" class="${T.picked.has(s.id) ? 'picked' : ''} ${i === T.activeIdx ? 'active' : ''}"><span class="t-code">${esc(s.code || '—')}</span><span>${esc(s.name)}</span><span class="t-loc">${T.picked.has(s.id) ? '✓ selected' : esc(s.location || '')}</span></button>`).join('')
      + (list.length > 60 ? `<div class="t-empty">${num(list.length - 60)} more: type more of the code or name, or use “Select all matches”.</div>` : '')
    : '<div class="t-empty">No store of this chain matches.</div>';
}
function togglePick(id) {
  const s = chainStores().find((x) => x.id === id);
  if (!s) return;
  if (T.picked.has(id)) T.picked.delete(id); else T.picked.set(id, s);
  renderChips();
  renderStoreResults();
  syncStoreInputs();
  updateGenerate();
}
function renderChips() {
  const box = $('t-chips');
  if (!T.picked.size) { box.innerHTML = '<span class="muted">No stores selected: the store column of the tester sheet will be used.</span>'; return; }
  const all = [...T.picked.values()];
  const shown = all.slice(0, 80);
  box.innerHTML = `<span class="t-chip-count">${num(all.length)} store${all.length === 1 ? '' : 's'}:</span>`
    + shown.map((s) => `<span class="t-chip" title="${esc(s.location || '')} · codes ${esc(s.codes.join(', '))}">${esc(storeLabel(s))}<button type="button" data-id="${esc(s.id)}" aria-label="Remove">×</button></span>`).join('')
    + (all.length > shown.length ? `<span class="t-chip-count">+${num(all.length - shown.length)} more</span>` : '');
}
$('t-chain').addEventListener('change', () => {
  T.chain = $('t-chain').value;
  T.picked.clear();
  $('t-store-q').value = '';
  T.activeIdx = -1;
  renderChips();
  syncStoreInputs();
  renderStoreResults();
  updateGenerate();
  if (T.chain) $('t-store-q').focus();
});
$('t-store-q').addEventListener('input', () => { T.activeIdx = 0; renderStoreResults(); syncStoreInputs(); });
$('t-store-q').addEventListener('focus', renderStoreResults);
$('t-store-q').addEventListener('blur', () => setTimeout(() => { if (document.activeElement?.closest?.('#t-store-results')) return; $('t-store-results').classList.add('hidden'); }, 180));
$('t-store-q').addEventListener('keydown', (e) => {
  const list = storeMatches($('t-store-q').value).slice(0, 60);
  if (e.key === 'ArrowDown') { T.activeIdx = Math.min(list.length - 1, T.activeIdx + 1); renderStoreResults(); e.preventDefault(); }
  if (e.key === 'ArrowUp') { T.activeIdx = Math.max(0, T.activeIdx - 1); renderStoreResults(); e.preventDefault(); }
  if (e.key === 'Enter') { const s = list[Math.max(0, T.activeIdx)]; if (s) togglePick(s.id); e.preventDefault(); }
  if (e.key === 'Escape') { $('t-store-q').value = ''; $('t-store-results').classList.add('hidden'); syncStoreInputs(); }
});
$('t-store-results').addEventListener('mousedown', (e) => { const b = e.target.closest('button[data-id]'); if (b) { e.preventDefault(); togglePick(b.dataset.id); } });
$('t-chips').addEventListener('click', (e) => { const b = e.target.closest('button[data-id]'); if (b) togglePick(b.dataset.id); });
$('t-store-all').addEventListener('click', () => {
  const q = $('t-store-q').value;
  (q.trim() ? storeMatches(q) : chainStores()).forEach((s) => T.picked.set(s.id, s));
  renderChips(); renderStoreResults(); syncStoreInputs(); updateGenerate();
});
$('t-store-clear').addEventListener('click', () => { T.picked.clear(); renderChips(); renderStoreResults(); syncStoreInputs(); updateGenerate(); });

// ---- uploads (PO and tester sheet): header-row picker + column mapping
function uploaderEl(kind) { return document.querySelector(`.t-upload[data-kind="${kind}"]`); }
function renderUploader(kind) {
  const el = uploaderEl(kind);
  const u = T.up[kind];
  const label = kind === 'po' ? 'PO file' : 'tester requirement file';
  if (!u) {
    el.innerHTML = `<label class="block-label">Upload the ${label} (.xlsx, .xls or .csv)<input type="file" accept=".xlsx,.xlsm,.xls,.csv" data-role="file"></label><div class="message" data-role="msg"></div>`;
    return;
  }
  const fields = (T.meta?.fields || {})[kind] || u.fields || [];
  const opts = (sel) => '<option value="">— not mapped —</option>' + u.headers.map((h) => `<option value="${esc(h)}" ${h === sel ? 'selected' : ''}>${esc(h)}</option>`).join('');
  const maxRow = Math.max(u.rows.length, 1);
  el.innerHTML = `
    <div class="t-upload-top">
      <span class="pill info">${esc(u.filename)}</span>
      ${u.sheets.length > 1 ? `<label class="t-map-head"><span class="muted">Sheet</span><select data-role="sheet">${u.sheets.map((s) => `<option ${s === u.sheet ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select></label>` : ''}
      <label class="t-map-head"><span class="muted">Header row</span><select data-role="hdr">${Array.from({ length: Math.max(maxRow, 15) }, (_, i) => `<option value="${i + 1}" ${i + 1 === u.header_row ? 'selected' : ''}>Row ${i + 1}</option>`).join('')}</select></label>
      <span class="muted">Data starts on row ${u.header_row + 1}. Click a row in the preview to make it the header.</span>
      <label class="btn ghost sm" style="margin-left:auto">Replace file<input type="file" accept=".xlsx,.xlsm,.xls,.csv" data-role="file" hidden></label>
      ${kind === 'po' ? '<button class="btn link" type="button" data-role="remove">Remove</button>' : ''}
    </div>
    <div class="t-upload-grid">
      <div class="t-preview"><table>${u.rows.map((r, i) => `<tr data-row="${i + 1}" class="${i + 1 === u.header_row ? 't-hdr' : i + 1 < u.header_row ? 't-above' : ''}"><td class="t-rn">${i + 1}</td>${r.map((c) => `<td title="${esc(c)}">${esc(c)}</td>`).join('')}</tr>`).join('')}</table></div>
      <div class="t-map">
        <div class="muted">Match the columns (suggested automatically, change any of them):</div>
        ${fields.map((f) => `<label class="${kind === 'tester' && f.key === 'store' && T.picked.size ? 't-ignored' : ''}" ${kind === 'tester' && f.key === 'store' ? 'data-store-field' : ''}><span>${esc(f.label)}${f.required ? ' <span class="req">*</span>' : ''}</span><select data-field="${f.key}">${opts(u.mapping[f.key])}</select></label>`).join('')}
        <div class="message" data-role="msg"></div>
      </div>
    </div>`;
  checkMapping(kind);
}
function checkMapping(kind) {
  const u = T.up[kind];
  const el = uploaderEl(kind);
  if (!u || !el) return;
  const msg = el.querySelector('[data-role="msg"]');
  const used = Object.entries(u.mapping).filter(([, v]) => v).map(([, v]) => v);
  const dup = used.filter((v, i) => used.indexOf(v) !== i);
  if (!u.mapping.ean) { msg.className = 'message error'; msg.textContent = 'Map the EAN column: it is required.'; }
  else if (dup.length) { msg.className = 'message warn'; msg.textContent = `"${dup[0]}" is mapped to two fields.`; }
  else if (kind === 'po' && !u.mapping.store) { msg.className = 'message warn'; msg.textContent = 'No store column mapped: PO lines will be matched on EAN only, for every picked store.'; }
  else { msg.className = 'message'; msg.textContent = ''; }
  updateGenerate();
}
async function uploadFile(kind, file) {
  const el = uploaderEl(kind);
  const msg = el.querySelector('[data-role="msg"]');
  if (msg) { msg.className = 'message info'; msg.textContent = 'Reading file…'; }
  try {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('kind', kind);
    const d = await api('/mt/api/tester/upload', { method: 'POST', body: fd });
    T.up[kind] = d;
    T.result = null;
    $('t-result').classList.add('hidden');
    renderUploader(kind);
  } catch (e) {
    if (msg) { msg.className = 'message error'; msg.textContent = e.message; } else toast(e.message, 'error');
  }
}
async function repreview(kind, patch) {
  const u = T.up[kind];
  try {
    const d = await api('/mt/api/tester/preview', { json: { token: u.token, kind, sheet: patch.sheet ?? u.sheet, header_row: patch.header_row ?? u.header_row } });
    Object.assign(u, d);
    renderUploader(kind);
  } catch (e) { toast(e.message, 'error'); }
}
document.querySelectorAll('.t-upload').forEach((el) => {
  const kind = el.dataset.kind;
  el.addEventListener('change', (e) => {
    const t = e.target;
    if (t.dataset.role === 'file' && t.files[0]) uploadFile(kind, t.files[0]);
    else if (t.dataset.role === 'sheet') repreview(kind, { sheet: t.value, header_row: 0 });
    else if (t.dataset.role === 'hdr') repreview(kind, { header_row: Number(t.value) });
    else if (t.dataset.field) { T.up[kind].mapping[t.dataset.field] = t.value; checkMapping(kind); }
  });
  el.addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-row]');
    if (tr && T.up[kind] && Number(tr.dataset.row) !== T.up[kind].header_row) repreview(kind, { header_row: Number(tr.dataset.row) });
    if (e.target.dataset.role === 'remove') { T.up[kind] = null; renderUploader(kind); updateGenerate(); }
  });
});

// ---- generate
function updateGenerate() {
  const n = T.picked.size;
  const fileStores = !!(T.up.tester && T.up.tester.mapping.store);
  const ready = !!(T.chain && T.up.tester && T.up.tester.mapping.ean && (n || fileStores) && !(T.meta?.missing || []).length);
  $('t-generate').disabled = !ready;
  const storeField = document.querySelector('[data-store-field]');
  if (storeField) storeField.classList.toggle('t-ignored', !!n);
  const stores = n ? `${num(n)} picked store${n === 1 ? '' : 's'}` : 'stores from the tester sheet';
  $('t-gen-hint').textContent = !T.chain ? 'Step 1: choose a chain.'
    : !T.up.tester ? 'Step 3: upload the tester requirement sheet.'
      : !T.up.tester.mapping.ean ? 'Step 3: map the EAN column.'
        : !n && !fileStores ? 'Pick stores in step 1, or map the Store column of the tester sheet.'
          : `Ready: ${T.chain} · ${stores}${T.up.po ? ' · with PO' : ' · no PO file'}.`;
}
$('t-generate').addEventListener('click', async () => {
  const btn = $('t-generate');
  btn.disabled = true;
  setMsg('t-gen-msg', 'Building the request…', 'info');
  const spec = (u) => u && { token: u.token, sheet: u.sheet, header_row: u.header_row, mapping: u.mapping };
  try {
    const d = await api('/mt/api/tester/generate', { json: { chain: T.chain, stores: [...T.picked.keys()], tester: spec(T.up.tester), po: spec(T.up.po) || {} } });
    T.result = d;
    setMsg('t-gen-msg', '');
    renderTesterResult();
  } catch (e) {
    setMsg('t-gen-msg', e.message, 'error');
  } finally { updateGenerate(); }
});
function renderTesterResult() {
  const d = T.result;
  const s = d.summary;
  $('t-result').classList.remove('hidden');
  $('t-result-sub').textContent = `${T.chain} · ${num(s.stores)} store${s.stores === 1 ? '' : 's'}${s.store_source === 'file' ? ' (from the tester sheet)' : ''} · sorted by store, then EAN · L3M = ${fmtD(s.l3m_from)} to ${fmtD(s.today)}`;
  $('t-dl-xlsx').href = `/mt/api/tester/download/${d.token}?fmt=xlsx`;
  $('t-dl-csv').href = `/mt/api/tester/download/${d.token}?fmt=csv`;
  const mini = (label, val, cls = '') => `<div class="mini ${cls}"><label>${esc(label)}</label><b>${val}</b></div>`;
  $('t-summary').innerHTML = (s.store_source === 'file'
    ? mini('Tester rows → stores (from the sheet)', `${num(s.candidates)} rows · ${num(s.stores)} stores`)
      + (s.store_not_found ? mini('Rows skipped: store not in this chain', num(s.store_not_found), 'minus') : '')
    : mini('Tester EANs × picked stores', `${num(s.tester_eans)} × ${num(s.stores)} = ${num(s.candidates)}`))
    + mini('Removed: EAN not in SKU master', '−' + num(s.removed_no_sku), s.removed_no_sku ? 'minus' : '')
    + mini('Removed: grade D or “-”', '−' + num(s.removed_grade), s.removed_grade ? 'minus' : '')
    + mini('Removed: given within Days', '−' + num(s.removed_days), s.removed_days ? 'minus' : '')
    + mini('Rows in the request', num(s.output_rows), 'final')
    + mini('Rows with a PO match', `${num(s.po_matched)}${s.po_lines ? '' : ' (no PO file)'}`)
    + (s.duplicate_eans ? mini('Repeated EAN + store rows (first kept)', num(s.duplicate_eans)) : '')
    + (s.po_unmatched_store ? mini('PO lines for stores not picked / not found', num(s.po_unmatched_store)) : '');
  const blue = new Set(d.blue);
  $('t-table').innerHTML = `<thead><tr>${d.columns.map((c) => `<th class="${blue.has(c) ? 't-blue' : ''}">${esc(c)}</th>`).join('')}</tr></thead><tbody>`
    + d.rows.map((r) => `<tr>${d.columns.map((c) => `<td class="${r[c] === 'Not Provided in L3M' ? 't-np' : ''}">${esc(r[c])}</td>`).join('')}</tr>`).join('') + '</tbody>';
  if (s.store_not_found_values?.length) toast('Store values in the tester sheet not found in ' + T.chain + ': ' + s.store_not_found_values.join(', '), 'warn', 9000);
  $('t-table-note').textContent = d.total > d.rows.length ? `Showing the first ${num(d.rows.length)} of ${num(d.total)} rows. The download has all of them.` : `${num(d.total)} rows.`;
  $('t-result').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

document.querySelectorAll('.t-upload').forEach((el) => renderUploader(el.dataset.kind));

// ================================================================== boot
(async function boot() {
  try {
    const s = await api('/mt/api/session');
    if (s.user) await enterApp(s);
    else showLogin();
  } catch (e) {
    showLogin('Could not reach the server. Refresh the page to try again.');
  }
})();
