/* ============================================================
   慧瞳净界 · Web 管理端 — Vue 3 应用
   复用：00-core（工具/图标/API 客户端）、10-demo（演示接口）、20-charts（SVG 图表）
   新增：深色主题 / 卫星瓦片地图 / 命令面板 / 骨架屏 / 数字滚动
   ============================================================ */
'use strict';

const { createApp, reactive, ref, computed, watch, onMounted, onBeforeUnmount, nextTick } = Vue;

const clampN = (v, a, b) => Math.min(b, Math.max(a, v));
const DEMO_ACCTS = [
  ['admin@demo.local', 'Admin@12345', '管理员'],
  ['property@demo.local', 'Property@123', '物业'],
  ['cleaner@demo.local', 'Cleaner@123', '保洁员'],
  ['grid@demo.local', 'Grid@123', '网格员']
];
function can(permKey) {
  if (!permKey) return true;
  const allow = PERM[permKey];
  if (!allow) return true;
  const role = S.me && S.me.role;
  return allow.includes(role);
}
const ICON_SUN = SVG_OPEN + '<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M18.4 5.6 17 7M7 17l-1.4 1.4"/></svg>';
const ICON_MOON = SVG_OPEN + '<path d="M20 13.5A8 8 0 1 1 10.5 4 6.5 6.5 0 0 0 20 13.5Z"/></svg>';
const ICON_FIT = SVG_OPEN + '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/></svg>';

function tweenNum(vm, key, from, to, dur, done) {
  const t0 = performance.now();
  const step = t => {
    const p = Math.min(1, (t - t0) / dur);
    const e = 1 - Math.pow(1 - p, 3);
    vm[key] = from + (to - from) * e;
    if (p < 1) requestAnimationFrame(step); else if (done) done();
  };
  requestAnimationFrame(step);
}

/* ---------------- 全局响应式状态 ---------------- */
const S = reactive({
  me: null,
  mode: (store.get('ht.mode') === 'live') ? 'live' : 'demo',
  base: store.get('ht.base') || '',
  view: 'overview',
  caseId: null,
  reportTab: 'summary',
  theme: store.get('ht.theme') || 'light',
  conn: (store.get('ht.mode') === 'live') ? 'warn' : 'demo',
  clock: tsFull(new Date()),
  railOpen: false,
  drawer: { on: false, kind: '', id: '', loading: false, data: null, edge: null, err: '' },
  modal: { on: false, kind: '', id: '', data: null },
  toasts: [],
  palette: { on: false, q: '', act: 0 },
  pendingStation: ''
});

/* ---------------- 领域数据 ---------------- */
const STATIONS = reactive({ list: [], q: '', online: '', load: '' });
const CASES = reactive({
  all: [], loaded: false, tab: 'open',
  filters: { station: '', event: '', role: '' }, q: '',
  selected: null, detail: null, loadingDetail: false
});
const FRAMES = reactive({ stations: [], file: null, fileName: '', recent: [], recentLoaded: false });
const DP = reactive({ plan: null, predictions: null, plans: [], series: [] });
const RP = reactive({ data: {} });
const APPMETA = reactive({ detector: null, reviewer: null, streams: [], edge: null, backlog: 0 });

const OPEN_STATES = ['new', 'reviewed', 'pushed', 'acked', 'rejected', 'escalated'];
const CASE_TABS = [
  ['open', '未闭环'], ['all', '全部'], ['new', '待研判'], ['pushed', '已推送'],
  ['acked', '已接单'], ['verified', '已核销'], ['rejected', '回退整改'],
  ['suppressed', '误报抑制'], ['escalated', '已升级']
];

/* ---------------- 路由 ---------------- */
const NAV = [
  { key: 'overview', no: '01', label: '总览', perm: 'dash' },
  { key: 'stations', no: '02', label: '站点管理' },
  { key: 'edge', no: '03', label: '边缘与检测' },
  { key: 'frames', no: '04', label: '送帧验证' },
  { key: 'cases', no: '05', label: '事件中心' },
  { key: 'dispatch', no: '06', label: '调度中心', perm: 'dispatch' },
  { key: 'reports', no: '07', label: '监管视图', perm: 'reports' }
];
const VIEWS = { overview: 1, stations: 1, edge: 1, frames: 1, cases: 1, dispatch: 1, reports: 1 };

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const qm = raw.indexOf('?');
  const path = qm >= 0 ? raw.slice(0, qm) : raw;
  const q = new URLSearchParams(qm >= 0 ? raw.slice(qm + 1) : '');
  const seg = path.split('/').filter(Boolean);
  return { view: seg[0] || 'overview', id: seg[1] || null, tab: q.get('tab') };
}
function applyHash() {
  const r = parseHash();
  S.view = VIEWS[r.view] ? r.view : 'overview';
  S.caseId = r.id;
  S.reportTab = r.tab || 'summary';
  S.railOpen = false;
}
window.addEventListener('hashchange', applyHash);
function go(view, id, tab) {
  let h = '#/' + view;
  if (id) h += '/' + id;
  if (tab) h += '?tab=' + tab;
  if (location.hash === h) applyHash(); else location.hash = h;
}

/* ---------------- 字符串标签（供 v-html） ---------------- */
function stateTagHtml(status) {
  return '<span class="state" data-tone="' + (TONE[status] || 'muted') + '"><i></i>' + esc(STATUS[status] || status || '—') + '</span>';
}
function levelTagHtml(level) {
  return '<span class="lvl" data-l="' + esc(level || 'P2') + '">' + esc(level || '—') + '</span>';
}

/* ---------------- 提示 / 抽屉 / 弹窗 / 面板 ---------------- */
let toastSeq = 0;
function toast(msg, bad) {
  const id = ++toastSeq;
  S.toasts.push({ id, msg, bad: !!bad });
  setTimeout(() => { const i = S.toasts.findIndex(t => t.id === id); if (i >= 0) S.toasts.splice(i, 1); }, 4200);
}
function closeDrawer() { S.drawer.on = false; }
function closeModal() { S.modal.on = false; }
function reloadAll() {
  CASES.loaded = false;
  Object.keys(RP.data).forEach(k => delete RP.data[k]);
  DP.plan = null; DP.predictions = null; DP.plans = []; DP.series = [];
  APPMETA.detector = null; APPMETA.reviewer = null; APPMETA.streams = []; APPMETA.edge = null; APPMETA.backlog = 0;
  applyHash();
}
function probe() {
  if (S.mode === 'demo') { S.conn = 'demo'; return; }
  S.conn = 'warn';
  API.get('/health').then(() => { S.conn = 'ok'; }).catch(() => { S.conn = 'bad'; });
}
async function doLogout() {
  try { if (S.mode === 'live' && API.token) await API.post('/auth/jwt/logout'); } catch (e) { }
  S.me = null; API.token = null;
  store.del('ht.token', true); store.del('ht.user', true);
}

/* 抽屉：站点详情 */
async function openStation(id) {
  closeModal();
  S.drawer = { on: true, kind: 'station', id, loading: true, data: null, edge: null, err: '' };
  try {
    const s = await API.get('/stations/' + encodeURIComponent(id));
    S.drawer.data = s;
    try {
      const e = await API.get('/edge/status');
      S.drawer.edge = (e.stations || []).find(x => x.station_id === id) || null;
    } catch (err) { S.drawer.edge = null; }
    S.drawer.loading = false;
  } catch (e) {
    S.drawer.loading = false;
    S.drawer.err = apiErrorText(e);
  }
}

/* 弹窗：校准 / 升级 / 处置回传 / 诊断 / 改绑定 */
function openFill(id) {
  const s = STATIONS.list.find(x => x.id === id) || {};
  S.modal = { on: true, kind: 'fill', id, data: { v: Math.round((s.fill_ratio || 0) * 100), note: '' } };
}
function openEscalate(id) { S.modal = { on: true, kind: 'escalate', id, data: { reason: '' } }; }
function openHandle(id) { S.modal = { on: true, kind: 'handle', id, data: { photo: null, name: '', note: '' } }; }
function openPanel() { S.modal = { on: true, kind: 'panel', id: '', data: { mode: S.mode, base: S.base, test: '' } }; }
function openUserEdit(id, email) {
  const u = (DEMO.users || []).find(x => x.id === id);
  S.modal = { on: true, kind: 'user-edit', id, data: { email, checked: u ? (u.station_ids || []).slice() : [] } };
}
function gotoStationCases(id) { closeDrawer(); CASES.filters.station = id; go('cases'); }

/* ---------------- 站点过滤 ---------------- */
function stationRows() {
  const q = STATIONS.q.trim().toLowerCase();
  return STATIONS.list.filter(s => {
    if (q && !((s.name || '') + ' ' + (s.code || '') + ' ' + (s.address || '') + ' ' + s.id).toLowerCase().includes(q)) return false;
    if (STATIONS.online === '1' && !s.online) return false;
    if (STATIONS.online === '0' && s.online) return false;
    const f = s.fill_ratio || 0;
    if (STATIONS.load === 'hot' && f < 0.85) return false;
    if (STATIONS.load === 'mid' && (f < 0.5 || f >= 0.85)) return false;
    if (STATIONS.load === 'low' && f >= 0.5) return false;
    return true;
  });
}
function caseFiltered() {
  const q = CASES.q.trim().toLowerCase();
  return CASES.all.filter(c => {
    if (CASES.tab !== 'all') {
      if (CASES.tab === 'open') { if (!OPEN_STATES.includes(c.status)) return false; }
      else if (c.status !== CASES.tab) return false;
    }
    if (CASES.filters.station && c.station_id !== CASES.filters.station) return false;
    if (CASES.filters.event && c.event_type !== CASES.filters.event) return false;
    if (CASES.filters.role && c.role !== CASES.filters.role) return false;
    if (q && !((c.id || '') + ' ' + (c.station_name || '') + ' ' + (c.event_name || '') + ' ' + (c.assignee || '')).toLowerCase().includes(q)) return false;
    return true;
  });
}
function uniqPairs(pairs) {
  const m = new Map();
  pairs.forEach(p => { if (p[0] && !m.has(p[0])) m.set(p[0], p[1] || p[0]); });
  return Array.from(m.entries());
}

/* ---------------- 卫星瓦片地图 ---------------- */
const mercY = lat => {
  const s = Math.sin(clampN(lat, -85.05, 85.05) * Math.PI / 180);
  return 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI);
};
/* TileMap → components/TileMap.vue */;

/* ---------------- 小组件 ---------------- */
/* BrandMark → components/BrandMark.vue */;
/* StateTag → components/StateTag.vue */;
/* LevelTag → components/LevelTag.vue */;
/* KvBlock → components/KvBlock.vue */;
/* DemoNote → components/DemoNote.vue */;
/* CountUp → components/CountUp.vue */;
/* ViewSkeleton → components/ViewSkeleton.vue */;

/* ---------------- 登录 ---------------- */
/* LoginView → components/LoginView.vue */;

/* ---------------- 总览 ---------------- */
/* OverviewView → components/OverviewView.vue */;

/* ---------------- 站点管理 ---------------- */
/* StationsView → components/StationsView.vue */;

/* ---------------- 边缘与检测 ---------------- */
/* EdgeView → components/EdgeView.vue */;

/* ---------------- 送帧验证 ---------------- */
/* FramesView → components/FramesView.vue */;

/* ---------------- 事件中心 ---------------- */
/* CasesView → components/CasesView.vue */;

/* ---------------- 调度中心 ---------------- */
/* DispatchView → components/DispatchView.vue */;

/* ---------------- 监管视图 ---------------- */
/* ReportsView → components/ReportsView.vue */;

/* ---------------- 抽屉 ---------------- */
/* DrawerView → components/DrawerView.vue */;

/* ---------------- 弹窗 ---------------- */
/* ModalView → components/ModalView.vue */;

/* ---------------- 命令面板 ---------------- */
/* PaletteView → components/PaletteView.vue */;

/* ---------------- 根组件 ---------------- */
/* Root → components/Root.vue */;
