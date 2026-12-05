<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">01 / 总览</p><h1>社区清运态势</h1></div>
      <div class="head-actions">
        <span class="head-meta" v-if="ov">{{ tsFull(ov.server_time) }} 更新</span>
        <button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button>
        <button class="btn" @click="$root.openPanel()"><span v-html="ICON.terminal"></span>诊断</button>
      </div>
    </div>
    <view-skeleton v-if="loading"></view-skeleton>
    <div class="notice" v-else-if="err" role="alert"><b>接口请求失败</b><span>{{ err }}</span><button class="btn small" @click="$root.reload()">重试</button></div>
    <template v-else>
      <demo-note></demo-note>
      <div class="kpis">
        <div class="kpi" v-for="k in kpis" :key="k.label">
          <span class="label">{{ k.label }}</span>
          <b><count-up :value="k.v || 0" :fmt="k.fmt"></count-up><em v-if="k.u">{{ k.u }}</em></b>
        </div>
      </div>
      <div class="grid two">
        <div class="stack">
          <section class="panel">
            <div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>站点分布与负荷</h2>
              <span class="panel-note">在线 {{ onlineCount }}/{{ stations.length }}</span></div>
            <div class="map-box"><site-map :stations="stations" @open="openStation"></site-map>
              <div class="map-legend"><span><i></i>正常</span><span><i class="hot"></i>负荷 ≥ 85%</span><span><i class="off"></i>离线</span><span>角标数字＝未闭环工单数</span></div>
            </div>
          </section>
          <section class="panel">
            <div class="panel-head"><h2 class="panel-title"><span class="idx">C</span>推送通道</h2><span class="panel-note">最近 {{ pushes.length }} 条</span></div>
            <div class="feed" v-if="pushes.length">
              <div class="feed-item" v-for="p in pushes" :class="{ fail: p.status === 'failed' }" :key="p.sent_at + p.channel">
                <span class="dot"></span>
                <div><b>{{ p.channel }} → {{ p.recipient || p.role_name }} · {{ p.title || p.case_id }}</b>
                  <span>{{ p.status || '' }}{{ p.latency_ms ? ' · ' + num(p.latency_ms) + 'ms' : '' }}{{ p.detail ? ' · ' + p.detail : '' }}</span></div>
                <time>{{ ts(p.sent_at) }}</time>
              </div>
            </div>
            <div class="empty" v-else><b>暂无推送记录</b></div>
          </section>
        </div>
        <div class="stack">
          <section class="panel">
            <div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>当前激活事件</h2><span class="panel-note">按站点 + 类型聚合</span></div>
            <div class="ev-list" v-if="activeList.length">
              <div class="ev" v-for="a in activeList" :key="a.station_id + a.event_type">
                <div class="ev-main"><b>{{ a.station_name }} · {{ a.event_name }}</b>
                  <span>{{ a.station_id }} · 命中 {{ num(a.hits) }} 帧 · 平均置信 {{ dec(a.avg_confidence) }}</span></div>
                <div class="ev-meta"><span v-html="levelTagHtml(a.level)"></span><em>{{ ago(a.since) }}</em></div>
              </div>
            </div>
            <div class="empty" v-else><b>当前无激活事件</b></div>
          </section>
          <section class="panel">
            <div class="panel-head"><h2 class="panel-title"><span class="idx">E</span>站点负荷排行</h2><span class="panel-note">满溢度</span></div>
            <div v-html="rankHtml"></div>
          </section>
        </div>
      </div>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">D</span>24 小时事件分布</h2>
          <span class="panel-note">{{ sm.date || '' }} · 单位：单</span></div>
        <div v-html="barSvg"></div>
      </section>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">F</span>待处理工单</h2>
          <a class="btn small" :href="'#/cases'">全部工单<span v-html="ICON.chevron"></span></a></div>
        <div class="tw" v-if="caseRows.length">
          <table class="data compact">
            <thead><tr><th>工单</th><th>站点</th><th>事件</th><th>等级</th><th>状态</th><th>处置角色</th><th>上报</th><th class="right">升级时限</th></tr></thead>
            <tbody>
              <tr v-for="c in caseRows" :key="c.id" class="clickable" @click="go('cases', c.id)">
                <td class="mono">{{ c.id }}</td>
                <td><span class="cell-station"><b>{{ c.station_name }}</b><span>{{ c.station_id }}</span></span></td>
                <td>{{ c.event_name }}</td>
                <td><level-tag :l="c.level"></level-tag></td>
                <td><state-tag :status="c.status"></state-tag></td>
                <td>{{ c.role_name || ROLE[c.role] }}</td>
                <td class="mono">{{ ts(c.created_at) }}</td>
                <td class="right mono">{{ c.escalation_due_at ? ts(c.escalation_due_at) : '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="empty" v-else><b>当前没有待处理工单</b></div>
      </section>
    </template>
  </div>
</template>

<script>
import CountUp from './CountUp.vue'
import DemoNote from './DemoNote.vue'
import SiteMap from './TileMap.vue'
import ViewSkeleton from './ViewSkeleton.vue'

export default {
  components: { CountUp, DemoNote, SiteMap, ViewSkeleton },  data() { return { loading: true, err: '', ov: null, mt: null, sm: null }; },
  async mounted() {
    try {
      const r = await Promise.all([API.get('/overview'), API.get('/metrics'), API.get('/reports/summary')]);
      this.ov = r[0]; this.mt = r[1]; this.sm = r[2];
    } catch (e) { this.err = apiErrorText(e); }
    this.loading = false;
  },
  computed: {
    stations() { return (this.ov && this.ov.stations) || []; },
    openCases() {
      const s = (this.ov && this.ov.stats) || {};
      return typeof s.open_cases === 'number' ? s.open_cases : (this.ov && this.ov.cases || []).length;
    },
    kpis() {
      const sm = this.sm || {}, ops = (this.mt && this.mt.ops) || {};
      return [
        { label: '未闭环工单', v: this.openCases, u: '单' },
        { label: '今日新增', v: sm.today_cases || 0, u: '单' },
        { label: '推送平均时延', v: ops.push_avg_ms || 0, u: 'ms' },
        { label: '核销通过率', v: (ops.verify_rate || 0) * 100, fmt: n => Math.round(n) + '%' }
      ];
    },
    activeList() { return ((this.ov && this.ov.active_events) || {}).active || []; },
    pushes() { return (this.ov && this.ov.pushes) || []; },
    rankRows() {
      return this.stations.slice().sort((a, b) => (b.fill_ratio || 0) - (a.fill_ratio || 0))
        .map(s => ({ name: s.name, value: Math.round((s.fill_ratio || 0) * 100), label: pct(s.fill_ratio) }));
    },
    rankHtml() { return this.rankRows.length ? rankRows(this.rankRows) : ''; },
    onlineCount() { const s = this.stations; return typeof ((this.mt && this.mt.edge) || {}).online === 'number' ? this.mt.edge.online : s.filter(x => x.online).length; },
    barSvg() { return this.sm ? barChart(this.sm.hourly_cases, { width: 1180, height: 236 }) : ''; },
    caseRows() { return (this.ov && this.ov.cases || []).slice(0, 8); }
  },


}
</script>
