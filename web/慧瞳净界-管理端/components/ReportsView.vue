<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">07 / 监管视图</p><h1>日报、运营总结与审计</h1></div>
      <div class="head-actions"><button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button></div>
    </div>
    <demo-note></demo-note>
    <div class="tabs" role="tablist">
      <button class="tab" role="tab" v-for="t in tabs" :key="t[0]" :aria-selected="tab === t[0]" @click="setTab(t[0])">{{ t[1] }}</button>
    </div>
    <div class="loading" v-if="loading || !body" style="padding:30px 0"><i></i>正在读取</div>
    <div class="notice" v-else-if="body.kind === 'error'" role="alert"><b>接口请求失败</b><span>{{ body.msg }}</span></div>
    <template v-else-if="body.kind === 'summary'">
      <div class="grid two">
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>24 小时事件分布</h2><span class="panel-note">{{ body.s.date || '' }}</span></div>
          <div v-html="body.barSvg"></div>
          <p class="foot-note">总工单 {{ num(body.s.total_cases) }} · 今日 {{ num(body.s.today_cases) }} · 核销 {{ num(body.s.verified) }} · 抑制 {{ num(body.s.suppressed) }}</p></section>
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>类别统计</h2><span class="panel-note">按事件类型</span></div>
          <div class="tw" v-if="body.cls.length">
            <table class="data compact"><thead><tr><th>事件</th><th class="right">单量</th><th class="right">平均置信</th></tr></thead><tbody>
              <tr v-for="c in body.cls" :key="c.event_type || c.event_name"><td>{{ c.event_name || c.event_type }}</td><td class="right mono">{{ num(c.count) }}</td><td class="right mono">{{ dec(c.avg_confidence) }}</td></tr>
            </tbody></table></div>
          <div class="empty" v-else><b>暂无类别数据</b></div></section>
      </div>
      <div class="grid even mt20">
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">C</span>状态计数</h2><span class="panel-note">status_counts</span></div>
          <kv-block :rows="body.stRows" v-if="body.stRows.length"></kv-block><div class="empty" v-else><b>暂无</b></div></section>
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">D</span>推送与等级</h2><span class="panel-note">push / level</span></div>
          <kv-block :rows="[[ '推送总数', num(body.s.push_total), 'mono' ], [ '平均时延', num(body.s.push_avg_ms) + ' ms', 'mono' ], [ 'P0 / P1 / P2', num((body.s.level_counts || {}).P0) + ' / ' + num((body.s.level_counts || {}).P1) + ' / ' + num((body.s.level_counts || {}).P2), 'mono' ], [ '核销 / 抑制', num(body.s.verified) + ' / ' + num(body.s.suppressed), 'mono' ]]"></kv-block></section>
      </div>
    </template>
    <div class="report-grid" v-else-if="body.kind === 'digest'">
      <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>当日运营总结</h2>
        <span class="panel-note">{{ body.d.source === 'vlm' ? 'VLM 生成' : '规则生成' }} · {{ ts(body.d.generated_at) }}</span></div>
        <div class="digest"><p>{{ body.d.summary || '' }}</p>
          <p class="subhead">主要问题</p>
          <ul v-if="(body.d.top_issues || []).length"><li v-for="(t, i) in body.d.top_issues" :key="i">{{ t }}</li></ul><p class="muted" style="font-size:12px" v-else>无</p>
          <p class="subhead">处置建议</p>
          <ul v-if="(body.d.suggestions || []).length"><li v-for="(t, i) in body.d.suggestions" :key="i">{{ t }}</li></ul><p class="muted" style="font-size:12px" v-else>无</p>
          <p class="source">来源：{{ body.d.source || '—' }} · 日期 {{ body.d.date || '—' }} · 生成于 {{ tsFull(body.d.generated_at) }}</p></div></section>
      <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>当日合计</h2><span class="panel-note">totals</span></div>
        <kv-block :rows="digestTotals(body.d)"></kv-block></section>
    </div>
    <template v-else-if="body.kind === 'metrics'">
      <div class="grid three">
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>感知层</h2><span class="panel-note">edge</span></div><kv-block :rows="metricRows(body.m, 'edge')"></kv-block></section>
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>智能层</h2><span class="panel-note">intel</span></div><kv-block :rows="metricRows(body.m, 'intel')"></kv-block></section>
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">C</span>运营层</h2><span class="panel-note">ops / SLA</span></div><kv-block :rows="metricRows(body.m, 'ops')"></kv-block></section>
      </div>
    </template>
    <section class="panel" v-else-if="body.kind === 'audit'">
      <div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>操作审计</h2><span class="panel-note">admin / property</span></div>
      <div class="tw" v-if="body.list.length">
        <table class="data compact"><thead><tr><th>时间</th><th>账号</th><th>角色</th><th>动作</th><th>对象</th><th>说明</th></tr></thead><tbody>
          <tr v-for="(l, i) in body.list" :key="i">
            <td class="mono">{{ ts(l.ts) }}</td><td>{{ og(l, ['user', 'email', 'operator']) }}</td><td>{{ ROLE[l.role] || og(l, ['role']) }}</td>
            <td class="mono">{{ og(l, ['action', 'act']) }}</td><td class="mono">{{ og(l, ['target', 'object', 'object_id']) }}</td>
            <td class="typeset">{{ og(l, ['detail', 'message', 'note']) }}</td>
          </tr>
        </tbody></table></div>
      <div class="empty" v-else><b>暂无审计记录</b></div>
    </section>
    <section class="panel" v-else-if="body.kind === 'users'">
      <div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>本社区账号</h2><span class="panel-note">community 内</span></div>
      <div class="tw" v-if="body.list.length">
        <table class="data"><thead><tr><th>账号</th><th>角色</th><th>绑定站点</th><th>状态</th><th class="right">操作</th></tr></thead><tbody>
          <tr v-for="u in body.list" :key="u.id || u.email">
            <td class="mono">{{ og(u, ['email', 'username', 'id']) }}</td>
            <td>{{ u.role_name || ROLE[u.role] || og(u, ['role']) }}</td>
            <td class="typeset">{{ (u.station_ids || []).join(' / ') || '—' }}</td>
            <td><span class="state" data-tone="muted" v-if="u.disabled"><i></i>已停用</span><span class="state" data-tone="ok" v-else><i></i>正常</span></td>
            <td class="right"><button class="btn small ghost" @click="$root.openUserEdit(u.id || '', u.email || '')">改绑定</button></td>
          </tr>
        </tbody></table></div>
      <div class="empty" v-else><b>暂无账号</b></div>
    </section>
  </div>
</template>

<script>
import DemoNote from './DemoNote.vue'
import KvBlock from './KvBlock.vue'
import ViewSkeleton from './ViewSkeleton.vue'

export default {
  components: { DemoNote, KvBlock, ViewSkeleton },  data() { return { tab: S.reportTab, loading: false }; },
  computed: {
    tabs() {
      return [['summary', '日报'], ['digest', '运营总结'], ['metrics', '运行指标'], ['audit', '审计日志'], ['users', '账号']]
        .filter(t => t[0] === 'users' ? can('users') : t[0] === 'audit' ? can('audit') : true);
    },
    body() { return RP.data[this.tab] || null; }
  },
  methods: {
    setTab(t) { this.tab = t; go('reports', null, t); this.ensure(); },
    async ensure() {
      const t = this.tab;
      if (RP.data[t]) return;
      this.loading = true;
      try {
        let v = null;
        if (t === 'summary') {
          const s = await API.get('/reports/summary');
          const cls = s.class_stats || [];
          const stRows = Object.keys(s.status_counts || {}).map(k => [STATUS[k] || k, num(s.status_counts[k]), 'mono']);
          v = { kind: 'summary', s, cls, stRows, barSvg: barChart(s.hourly_cases) };
        } else if (t === 'digest') v = { kind: 'digest', d: await API.get('/reports/digest') };
        else if (t === 'metrics') v = { kind: 'metrics', m: await API.get('/metrics') };
        else if (t === 'audit') {
          const logs = await API.get('/audit/logs?limit=50');
          v = { kind: 'audit', list: Array.isArray(logs) ? logs : (logs.items || []) };
        } else if (t === 'users') {
          const users = await API.get('/users');
          v = { kind: 'users', list: Array.isArray(users) ? users : (users.items || []) };
        }
        RP.data[t] = v;
      } catch (e) { RP.data[t] = { kind: 'error', msg: apiErrorText(e) }; }
      this.loading = false;
    },
    metricRows(m, which) {
      const edge = m.edge || {}, intel = m.intel || {}, ops = m.ops || {};
      const mk = a => a.map(r => [r[0], esc(r[1]), 'mono']);
      if (which === 'edge') return mk([
        ['站点 / 在线', num(edge.stations) + ' / ' + num(edge.online)],
        ['平均帧率', dec(edge.avg_fps, 1) + ' fps'],
        ['平均推理', num(edge.avg_infer_ms) + ' ms'],
        ['累计帧', num(edge.frames_total)],
        ['今日帧', num(edge.frames_today)],
        ['缓存积压', num(edge.backlog) + ' 帧'],
        ['引擎', edge.detector || '—']
      ]);
      if (which === 'intel') return mk([
        ['研判引擎', intel.reviewer || '—'],
        ['已研判', num(intel.reviewed)],
        ['抑制 / 抑制率', num(intel.suppressed) + ' / ' + pct(intel.suppression_rate)],
        ['等级分布', Object.keys(intel.cases_by_level || {}).map(k => k + ' ' + intel.cases_by_level[k]).join(' · ') || '—']
      ]);
      return mk([
        ['推送总数', num(ops.push_total)],
        ['平均 / P95', num(ops.push_avg_ms) + ' / ' + num(ops.push_p95_ms) + ' ms'],
        ['核销通过 / 回退', num(ops.verify_pass) + ' / ' + num(ops.verify_fail)],
        ['核销通过率', pct(ops.verify_rate)],
        ['SLA 目标', 'P0 ' + num((m.sla_targets || {}).P0) + 's · P1/P2 ' + num((m.sla_targets || {}).P1) + 's']
      ]);
    },
    digestTotals(d) { const t = d.totals || {}; return Object.keys(t).map(k => [k, esc(String(t[k])), 'mono']); }
  },
  watch: { 'S.reportTab': { handler(t) { if (t) { this.tab = t; this.ensure(); } } }, immediate: true },
  mounted() { this.ensure(); },
  

}
</script>
