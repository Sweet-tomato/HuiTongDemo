/* ============================================================
   main.js — 应用入口
   createApp + 全局属性 + 视图注册 + 启动引导
   ============================================================ */
SFC.collect();
SFC.compileAll();

const app = createApp(SFC.resolve('App.vue'));

Object.assign(app.config.globalProperties, {
  num, pct, dec, ts, tsFull, hm, ago, dash, esc, og,
  ICON, ICON_SUN, ICON_MOON, ICON_FIT, ROLE, EVENT, STATUS, TONE, PERM, NAV,
  barChart, lineChart, chartLegend, fillBar, rankRows, siteMap,
  stateTagHtml, levelTagHtml, can, clampN, doLogout,
  STATIONS, CASES, FRAMES, DP, RP, APPMETA, openStation, go, toast
});

/* 路由视图：字符串 :is 需要 app 级注册 */
[['overview-view', 'OverviewView.vue'], ['stations-view', 'StationsView.vue'],
 ['edge-view', 'EdgeView.vue'], ['frames-view', 'FramesView.vue'],
 ['cases-view', 'CasesView.vue'], ['dispatch-view', 'DispatchView.vue'],
 ['reports-view', 'ReportsView.vue']].forEach(([n, f]) => app.component(n, SFC.resolve(f)));

app.mount('#app');
console.info('%c慧瞳净界 · Web 管理端%c Vue ' + Vue.version + ' · SFC 单文件组件 · ⌘K 命令面板', 'background:#1E4C37;color:#F0EFE3;padding:2px 8px;border-radius:3px', 'color:#8a8a7a');
window.APP = { S, CASES, STATIONS, DP, RP, go, toast, reloadAll };

/* ---------------- 启动：会话恢复 → 探测 → 路由 ---------------- */
(function boot() {
  API.mode = S.mode;
  API.base = S.mode === 'live' ? S.base : '';
  API.token = store.get('ht.token', true) || null;
  const savedUser = store.get('ht.user', true);
  if (!API.token && S.mode === 'demo' && savedUser) {
    API.user = savedUser;
    API.get('/auth/me')
      .then(me => { S.me = me; probe(); applyHash(); })
      .catch(() => { S.me = null; });
    return;
  }
  if (API.token) {
    API.get('/auth/me')
      .then(me => { S.me = me; probe(); applyHash(); })
      .catch(() => { API.token = null; store.del('ht.token', true); S.me = null; });
    return;
  }
  S.me = null;
})();
