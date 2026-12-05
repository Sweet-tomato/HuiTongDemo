<template>
  <login-view v-if="!S.me"></login-view>
  <div class="shell" v-else>
    <transition name="tst"><div class="scrim on" v-if="S.railOpen" @click="S.railOpen = false"></div></transition>
    <aside class="rail" :class="{ open: S.railOpen }">
      <brand-mark :name="'慧瞳净界'" sub="CLEAR-VIEW CONSOLE"></brand-mark>
      <nav class="nav" aria-label="主导航">
        <a v-for="n in navs" :key="n.key" class="nav-item" :href="'#/' + n.key" :aria-current="S.view === n.key ? 'page' : 'false'" @click="S.railOpen = false">
          <span class="ic" v-html="ICON[n.key]"></span><span>{{ n.label }}</span><span class="no">{{ n.no }}</span>
        </a>
      </nav>
      <div class="rail-foot">
        <div class="rail-meta"><span>数据源</span><b>{{ S.mode === 'demo' ? 'DEMO' : 'LIVE' }}</b></div>
        <div class="userbox">
          <span class="avatar">{{ ((S.me && S.me.role_name) || '用')[0] }}</span>
          <div><b>{{ (S.me && S.me.email) || '未登录' }}</b><em>{{ (S.me && S.me.role_name) || '' }}{{ S.me && S.me.community ? ' · ' + S.me.community : '' }}</em></div>
          <button class="icon-btn" aria-label="退出登录" title="退出登录" @click="doLogout().then(() => { S.me = null; })"><span v-html="ICON.logout"></span></button>
        </div>
      </div>
    </aside>
    <div class="work">
      <header class="topbar">
        <button class="icon-btn menu-btn" aria-label="打开导航" @click="S.railOpen = true"><span v-html="ICON.menu"></span></button>
        <div class="crumbs"><span>慧瞳净界</span><i>/</i><b>{{ crumb }}</b></div>
        <div class="top-actions">
          <span class="sync">{{ S.clock }}</span>
          <span class="conn" :data-state="S.conn"><i></i><span>{{ connText }}</span></span>
          <button class="icon-btn" aria-label="切换深浅色" title="切换深浅色" @click="toggleTheme"><span class="theme-dot" v-html="S.theme === 'dark' ? ICON_SUN : ICON_MOON"></span></button>
          <button class="icon-btn" aria-label="命令面板（⌘K）" title="命令面板 ⌘K" @click="S.palette.on = true"><span v-html="ICON.terminal"></span></button>
        </div>
        <div class="loadbar" v-if="false" hidden></div>
      </header>
      <main class="view">
        <div class="view-wrap" :key="S.view + '|' + (S.caseId || '')">
          <component :is="viewComp"></component>
        </div>
      </main>
    </div>
    <drawer-view></drawer-view>
    <modal-view></modal-view>
    <palette-view></palette-view>
    <div class="toast-stack">
      <transition-group name="tst">
        <div class="toast on" v-for="t in S.toasts" :key="t.id" :class="{ bad: t.bad }">{{ t.msg }}</div>
      </transition-group>
    </div>
  </div>
</template>

<script>
import LoginView from './LoginView.vue'
import BrandMark from './BrandMark.vue'
import OverviewView from './OverviewView.vue'
import StationsView from './StationsView.vue'
import EdgeView from './EdgeView.vue'
import FramesView from './FramesView.vue'
import CasesView from './CasesView.vue'
import DispatchView from './DispatchView.vue'
import ReportsView from './ReportsView.vue'
import DrawerView from './DrawerView.vue'
import ModalView from './ModalView.vue'
import PaletteView from './PaletteView.vue'

export default {
  components: { LoginView, BrandMark, OverviewView, StationsView, EdgeView, FramesView, CasesView, DispatchView, ReportsView, DrawerView, ModalView, PaletteView },  data() { return { S }; },
  computed: {
    navs() { return NAV.filter(n => can(n.perm)); },
    crumb() { const n = NAV.find(x => x.key === S.view); return n ? n.label : S.view; },
    connText() { return { demo: '演示数据', ok: '已连通', bad: '未连通', warn: '探测中' }[S.conn] || '—'; },
    viewComp() {
      return { overview: 'overview-view', stations: 'stations-view', edge: 'edge-view', frames: 'frames-view', cases: 'cases-view', dispatch: 'dispatch-view', reports: 'reports-view' }[S.view];
    }
  },
  methods: {
    openStation, openFill, openEscalate, openHandle, openUserEdit, openPanel,
    newStationModal() {
      S.drawer = { on: true, kind: 'new', id: '', loading: false, data: null, edge: null, err: '' };
    },
    toggleTheme() {
      S.theme = S.theme === 'dark' ? 'light' : 'dark';
      store.set('ht.theme', S.theme);
      document.documentElement.dataset.theme = S.theme;
    },
    async exportCases() {
      try {
        const q = CASES.filters.station ? '?station_id=' + encodeURIComponent(CASES.filters.station) : '';
        const r = await API.get('/cases/export' + q, { raw: true });
        download(r.filename || '慧瞳净界-案件台账.csv', r.text);
        toast('台账已导出');
      } catch (e) { toast(apiErrorText(e), true); }
    },
    async edgeAction(id, mode) {
      try {
        const r = await API.post('/stations/' + encodeURIComponent(id) + '/edge/' + mode);
        toast(id + ' ' + ({ offline: '已置为离线', online: '已恢复在线', flush: '已补传 ' + (r.replayed_frames != null ? r.replayed_frames : '') + ' 帧' }[mode]));
        reloadAll();
      } catch (e) { toast(apiErrorText(e), true); }
    },
    async streamAction(id, on) {
      try {
        await API.post('/stations/' + encodeURIComponent(id) + '/stream/' + (on ? 'start' : 'stop'));
        toast((on ? '已启动拉流：' : '已停止拉流：') + id);
        closeDrawer(); reloadAll();
      } catch (e) { toast(apiErrorText(e), true); }
    },
    reload() { reloadAll(); },
    toast
  },
  mounted() {
    document.documentElement.dataset.theme = S.theme;
    setInterval(() => { S.clock = tsFull(new Date()); }, 1000);
    document.addEventListener('keydown', e => {
      if ((e.metaKey || e.ctrlKey) && String(e.key).toLowerCase() === 'k') {
        e.preventDefault();
        if (S.me) { S.palette.on = true; S.palette.q = ''; S.palette.act = 0; }
        return;
      }
      if (e.key === 'Escape') {
        if (S.modal.on) { closeModal(); return; }
        if (S.palette.on) { S.palette.on = false; return; }
        if (S.drawer.on) { closeDrawer(); return; }
        S.railOpen = false;
      }
    });
    window.addEventListener('cases-refresh', ev => {
      const id = ev.detail;
      API.get('/cases?status=all&limit=200').then(r => {
        CASES.all = (r && (r.cases || r.items)) || [];
        if (CASES.selected === id) { CASES.detail = null; CASES.loadingDetail = true; }
      });
    });
    this.$nextTick(() => { if (S.me) probe(); });
  },


}
</script>
