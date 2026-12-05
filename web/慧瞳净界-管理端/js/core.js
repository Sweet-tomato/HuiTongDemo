/* ---- 00-core.js ---- */
'use strict';

/* ============================================================
   领域常量（与《接口说明-正式版》§1.1 对齐）
   ============================================================ */

const EVENT = {
  fire:        { name: '火情',       level: 'P0', roles: ['property', 'grid'], sla: 5 },
  smoke:       { name: '烟雾',       level: 'P0', roles: ['property', 'grid'], sla: 5 },
  overflow:    { name: '垃圾桶满溢', level: 'P1', roles: ['cleaner'],         sla: 3 },
  litter:      { name: '落地垃圾',   level: 'P2', roles: ['cleaner'],         sla: 3 },
  mixed_waste: { name: '混投错投',   level: 'P2', roles: ['grid'],            sla: 3 },
  dumping:     { name: '人员违规投放', level: 'P2', roles: ['grid'],          sla: 3 }
};

const STATUS = {
  new: '待研判', reviewed: '已研判', pushed: '已推送', acked: '已接单',
  verified: '已核销', rejected: '回退整改', suppressed: '误报抑制',
  escalated: '已升级', closed: '已关闭'
};

const ROLE = { cleaner: '保洁员', property: '物业', grid: '社区网格员', admin: '管理员' };

const TONE = {
  new: 'pending', reviewed: 'pending', pushed: 'active', acked: 'active',
  verified: 'ok', rejected: 'danger', suppressed: 'muted', escalated: 'warn', closed: 'muted'
};

/* 权限矩阵（§3.0）：仅用于界面呈现，不替代服务端鉴权 */
const PERM = {
  dash: ['admin', 'property'],
  dispatch: ['admin', 'property'],
  reports: ['admin', 'property'],
  audit: ['admin', 'property'],
  users: ['admin'],
  stationsWrite: ['admin', 'property']
};

/* ============================================================
   基础工具
   ============================================================ */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = v => String(v == null ? '' : v).replace(/[&<>"']/g, c => ESC_MAP[c]);
const dash = v => (v === 0 || v) ? esc(v) : '—';
const num = v => (typeof v === 'number' && isFinite(v)) ? v.toLocaleString('zh-CN') : dash(v);
const pct = v => (typeof v === 'number' && isFinite(v)) ? Math.round(v * 100) + '%' : '—';
const dec = (v, d = 2) => (typeof v === 'number' && isFinite(v)) ? v.toFixed(d) : '—';
const delay = ms => new Promise(r => setTimeout(r, ms));
const pad2 = n => String(n).padStart(2, '0');

function toDate(v) {
  if (!v) return null;
  if (v instanceof Date) return isNaN(v) ? null : v;
  const d = new Date(v);
  return isNaN(d) ? null : d;
}
function ts(v) {
  const d = toDate(v);
  if (!d) return dash(v);
  return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}
function tsFull(v) {
  const d = toDate(v);
  if (!d) return dash(v);
  return ts(d) + ':' + pad2(d.getSeconds());
}
function hm(v) {
  const d = toDate(v);
  return d ? pad2(d.getHours()) + ':' + pad2(d.getMinutes()) : '—';
}
function ago(v) {
  const d = toDate(v);
  if (!d) return '—';
  const s = Math.max(0, (Date.now() - d.getTime()) / 1000);
  if (s < 60) return '刚刚';
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
  if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
  return Math.floor(s / 86400) + ' 天前';
}
function iso(d) { return d instanceof Date ? d.toISOString() : d; }

function og(obj, keys, dflt = '—') {
  if (!obj || typeof obj !== 'object') return esc(dflt);
  for (const k of keys) if (obj[k] !== undefined && obj[k] !== null && obj[k] !== '') return obj[k];
  return dflt;
}

function download(name, text, type = 'text/csv;charset=utf-8') {
  const blob = new Blob(['\ufeff' + text], { type });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 200);
}

/* 存储访问：www / webview / 隐私模式下可能抛 SecurityError，统一兜底 */
const store = {
  scope(sess) { try { return sess ? sessionStorage : localStorage; } catch (e) { return null; } },
  get(key, sess) { const s = this.scope(sess); try { return s ? s.getItem(key) : null; } catch (e) { return null; } },
  set(key, val, sess) { const s = this.scope(sess); try { if (s) s.setItem(key, String(val)); } catch (e) { } },
  del(key, sess) { const s = this.scope(sess); try { if (s) s.removeItem(key); } catch (e) { } }
};

/* ============================================================
   图标
   ============================================================ */

const SVG_OPEN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';
const ICON = {
  overview: SVG_OPEN + '<rect x="3.5" y="3.5" width="7" height="7"/><rect x="13.5" y="3.5" width="7" height="7"/><rect x="3.5" y="13.5" width="7" height="7"/><rect x="13.5" y="13.5" width="7" height="7"/></svg>',
  stations: SVG_OPEN + '<path d="M12 21s6.6-6.1 6.6-11a6.6 6.6 0 1 0-13.2 0C5.4 14.9 12 21 12 21Z"/><circle cx="12" cy="10" r="2.4"/></svg>',
  edge: SVG_OPEN + '<rect x="7" y="7" width="10" height="10"/><path d="M10 3.5v3M14 3.5v3M10 17.5v3M14 17.5v3M3.5 10h3M3.5 14h3M17.5 10h3M17.5 14h3"/></svg>',
  frames: SVG_OPEN + '<rect x="3.5" y="4.5" width="17" height="15"/><circle cx="9" cy="10" r="1.6"/><path d="M3.5 16.5l4.6-4.3 4 3.6 3.2-3 5.2 4.7"/></svg>',
  cases: SVG_OPEN + '<path d="M12 3.5 21 8l-9 4.5L3 8l9-4.5Z"/><path d="M3 12.5 12 17l9-4.5"/><path d="M3 16.8 12 21.3l9-4.5"/></svg>',
  dispatch: SVG_OPEN + '<circle cx="5.5" cy="6" r="2.2"/><circle cx="18.5" cy="18" r="2.2"/><path d="M7.7 6h5.3a3.5 3.5 0 0 1 3.5 3.5v0a3.5 3.5 0 0 1-3.5 3.5H8a3.5 3.5 0 0 0-3.5 3.5v0"/></svg>',
  reports: SVG_OPEN + '<path d="M3.5 20.5h17"/><rect x="5" y="12" width="3.4" height="6"/><rect x="10.4" y="7" width="3.4" height="11"/><rect x="15.8" y="3.5" width="3.4" height="14.5"/></svg>',
  refresh: SVG_OPEN + '<path d="M20 11a8 8 0 1 0-2.6 6.2"/><path d="M20 4.5V11h-6"/></svg>',
  download: SVG_OPEN + '<path d="M12 3.5v11"/><path d="m7.5 10.5 4.5 4.5 4.5-4.5"/><path d="M4 20.5h16"/></svg>',
  close: SVG_OPEN + '<path d="M6 6l12 12M18 6 6 18"/></svg>',
  menu: SVG_OPEN + '<path d="M4 7h16M4 12h16M4 17h16"/></svg>',
  logout: SVG_OPEN + '<path d="M9.5 4.5H5.5v15h4"/><path d="M15 8.5l3.5 3.5L15 15.5"/><path d="M8 12h10"/></svg>',
  plus: SVG_OPEN + '<path d="M12 5v14M5 12h14"/></svg>',
  search: SVG_OPEN + '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/></svg>',
  chevron: SVG_OPEN + '<path d="m9 6 6 6-6 6"/></svg>',
  terminal: SVG_OPEN + '<rect x="3" y="4.5" width="18" height="15"/><path d="m7 10 2.5 2.5L7 15"/><path d="M12.5 15H17"/></svg>'
};

/* ============================================================
   接口客户端
   ============================================================ */

class ApiError extends Error {
  constructor(message, status, payload) {
    super(message);
    this.name = 'ApiError';
    this.status = status || 0;
    this.payload = payload;
  }
}

const API = {
  mode: 'demo',
  base: '',
  token: null,

  async req(method, path, body, opts = {}) {
    if (this.mode === 'demo') {
      await delay(90);
      const res = DEMO.handle(method, path, body, opts);
      if (opts.raw && typeof res === 'string') {
        return { text: res, filename: '慧瞳净界-案件台账.csv' };
      }
      return res;
    }
    if (!this.base) throw new ApiError('未配置接口地址。请在诊断面板（⌘K）填入部署域名。', 0);
    const headers = { Accept: opts.raw ? 'text/csv, text/plain, */*' : 'application/json' };
    if (this.token) headers.Authorization = 'Bearer ' + this.token;
    let payload;
    if (body instanceof FormData) payload = body;
    else if (body && (method === 'POST' || method === 'PATCH' || method === 'PUT')) {
      headers['Content-Type'] = 'application/json';
      payload = JSON.stringify(body);
    } else if (typeof body === 'string') {
      headers['Content-Type'] = 'application/x-www-form-urlencoded';
      payload = body;
    }

    let res;
    try {
      res = await fetch(this.base.replace(/\/$/, '') + path, {
        method, headers, body: payload, credentials: 'omit', mode: 'cors'
      });
    } catch (e) {
      throw new ApiError('无法连接 ' + this.base + '：' + (e && e.message ? e.message : '网络错误') +
        '（服务未启动、跨域被拒或证书不受信任）', 0);
    }

    if (opts.raw) {
      if (!res.ok) throw new ApiError('HTTP ' + res.status, res.status);
      return { text: await res.text(), filename: filenameOf(res) };
    }

    let data = null;
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('json')) {
      try { data = await res.json(); } catch (e) { data = null; }
    } else {
      const text = await res.text();
      data = text || null;
    }

    if (!res.ok) {
      const detail = data && typeof data === 'object' && data.detail
        ? (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail))
        : (typeof data === 'string' && data ? data : 'HTTP ' + res.status);
      throw new ApiError(detail, res.status, data);
    }
    return data;
  },

  get(path, opts) { return this.req('GET', path, null, opts); },
  post(path, body) { return this.req('POST', path, body); },
  patch(path, body) { return this.req('PATCH', path, body); },
  del(path) { return this.req('DELETE', path); }
};

function filenameOf(res) {
  const cd = res.headers.get('content-disposition') || '';
  const m = /filename\*?=(?:UTF-8'')?["']?([^"';]+)/i.exec(cd);
  return m ? decodeURIComponent(m[1]) : 'cases-export.csv';
}

function apiErrorText(e) {
  if (!(e instanceof ApiError)) return String(e && e.message ? e.message : e);
  const hints = {
    401: '未登录或登录已过期，请重新登录。',
    403: '当前角色无权访问该资源（权限矩阵见接口文档 §3.0）。',
    404: '对象不存在，或超出当前账号的站点/社区范围。',
    409: '状态冲突：工单可能已闭环（ack/handle 对已闭环返回 409）。',
    413: '图片过大：photo_base64 超过 8,000,000 字符。',
    422: '请求参数校验失败。',
    0: ''
  };
  const hint = hints[e.status];
  return (hint ? hint + ' ' : '') + '（' + (e.status || 'ERR') + '）' + e.message;
}
