<template>
  <div class="pal-wrap" v-if="S.palette.on" @mousedown.self="close">
    <div class="pal">
      <div class="pal-input">
        <span v-html="ICON.search"></span>
        <input ref="inp" v-model="S.palette.q" placeholder="搜索视图、站点、工单或操作…" @keydown="onKey">
        <kbd>Esc</kbd>
      </div>
      <div class="pal-list" ref="palItems">
        <template v-for="g in groups" :key="g.name">
          <p class="pal-sec">{{ g.name }}</p>
          <button v-for="(it, i) in g.items" :key="g.name + i" class="pal-item" :class="{ act: flat.indexOf(it) === act }" @click="run(it)" @mousemove="act = flat.indexOf(it)">
            <span class="ic" v-html="it.ic"></span>
            <span class="fill"><b>{{ it.t }}</b> <span v-if="it.s">{{ it.s }}</span></span>
          </button>
        </template>
        <div class="pal-empty" v-if="!flat.length">没有匹配项</div>
      </div>
    </div>
  </div>
</template>

<script>
export default {
  data() { return { S, act: 0 }; },
  computed: {
    q() { return S.palette.q.trim(); },
    groups() {
      const q = this.q;
      const views = NAV.filter(n => !q || n.label.includes(q)).map(n => ({
        ic: ICON[n.key], t: n.label, s: '视图', run: () => go(n.key)
      }));
      const acts = [
        { ic: ICON.refresh, t: '刷新数据', s: '操作', run: () => reloadAll() },
        { ic: S.theme === 'dark' ? ICON_SUN : ICON_MOON, t: S.theme === 'dark' ? '切换浅色' : '切换深色', s: '操作', run: () => this.$root.toggleTheme() },
        { ic: ICON.download, t: '导出台账', s: '操作', run: () => this.$root.exportCases() },
        { ic: ICON.terminal, t: '诊断与数据源', s: '操作', run: () => this.$root.openPanel() }
      ].filter(a => !q || a.t.includes(q));
      const sts = STATIONS.list.filter(s => !q || ((s.name || '') + (s.code || '') + s.id).toLowerCase().includes(q.toLowerCase())).slice(0, 5)
        .map(s => ({ ic: ICON.stations, t: s.name, s: s.code || s.id, run: () => openStation(s.id) }));
      const cs = CASES.all.filter(c => !q || ((c.id || '') + (c.station_name || '') + (c.event_name || '')).toLowerCase().includes(q.toLowerCase())).slice(0, 5)
        .map(c => ({ ic: ICON.cases, t: c.id + ' · ' + c.station_name, s: c.event_name, run: () => { go('cases', c.id); if (S.view === 'cases') { CASES.selected = c.id; CASES.detail = null; } } }));
      const out = [];
      if (views.length) out.push({ name: '视图', items: views });
      if (sts.length) out.push({ name: '站点', items: sts });
      if (cs.length) out.push({ name: '工单', items: cs });
      if (acts.length) out.push({ name: '操作', items: acts });
      return out;
    },
    flat() { const f = []; this.groups.forEach(g => g.items.forEach(it => f.push(it))); return f; }
  },
  methods: {
    close() { S.palette.on = false; S.palette.q = ''; },
    run(it) { this.close(); it.run(); },
    onKey(e) {
      const f = this.flat;
      if (e.key === 'ArrowDown') { e.preventDefault(); this.act = Math.min(this.act + 1, f.length - 1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); this.act = Math.max(this.act - 1, 0); }
      else if (e.key === 'Enter') { e.preventDefault(); if (f[this.act]) this.run(f[this.act]); }
      else if (e.key === 'Escape') { this.close(); }
    },
    onAfter() { this.$nextTick(() => { const el = this.$refs.palItems && this.$refs.palItems.querySelector('.pal-item.act'); if (el) el.scrollIntoView({ block: 'nearest' }); }); }
  },
  watch: { 'S.palette.q'() { this.act = 0; this.onAfter(); } },
  updated() { this.onAfter(); },
  watch: { 'S.palette.on': { handler(v) { if (v) this.$nextTick(() => { this.$refs.inp && this.$refs.inp.focus(); }); } } },
  

}
</script>
<style scoped>
.pal-item.act { background: var(--forest-wash); }
.pal-item.act .ic { color: var(--forest); }
</style>
