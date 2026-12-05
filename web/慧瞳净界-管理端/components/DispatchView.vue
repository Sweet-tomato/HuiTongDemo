<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">06 / 调度中心</p><h1>满溢预测与清运编排</h1></div>
      <div class="head-actions">
        <button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button>
        <button class="btn primary" @click="genPlan" :aria-busy="planning"><span v-html="ICON.dispatch"></span>生成清运路线</button>
      </div>
    </div>
    <view-skeleton v-if="loading"></view-skeleton>
    <div class="notice" v-else-if="err" role="alert"><b>接口请求失败</b><span>{{ err }}</span><button class="btn small" @click="$root.reload()">重试</button></div>
    <template v-else>
      <demo-note></demo-note>
      <div class="plan-summary">
        <div><span>总里程</span><b>{{ base && base.total_distance_km != null ? dec(base.total_distance_km, 1) : '—' }}<em>km</em></b></div>
        <div><span>预计耗时</span><b>{{ base && base.estimated_minutes != null ? num(base.estimated_minutes) : '—' }}<em>min</em></b></div>
        <div><span>较基线节省</span><b>{{ base && base.saved_minutes != null ? num(base.saved_minutes) : '—' }}<em>min</em></b></div>
      </div>
      <p class="foot-note" style="margin-top:0">{{ DP.plan ? (DP.plan.note || '已生成路线。') : (DP.plans.length ? '以上为最近一次计划（' + ts(DP.plans[0].created_at) + '）。' : '尚未生成路线计划。') }}</p>
      <div class="grid two">
        <section class="panel">
          <div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>路线停靠</h2><span class="panel-note">{{ DP.plan ? (DP.plan.solver || '') : '待求解' }}</span></div>
          <ol class="plan-stops" v-if="stops.length">
            <li v-for="s in stops" :key="s.order">
              <span class="n">{{ s.order }}</span>
              <div><b>{{ s.station_name || s.station_id }}</b><span>预测满溢 {{ ts(s.predicted_full_at) }} · {{ dec(s.distance_km, 1) }} km · 紧迫度 {{ s.urgency || '—' }}</span></div>
              <span class="eta">{{ num(s.eta_minutes) }} 分</span>
            </li>
          </ol>
          <div class="empty" v-else><b>点击“生成清运路线”</b></div>
        </section>
        <section class="panel">
          <div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>满溢预测</h2><span class="panel-note">按 ETA 升序</span></div>
          <div class="tw" v-if="pred.length">
            <table class="data compact">
              <thead><tr><th>站点</th><th>当前负荷</th><th class="right">ETA</th><th class="right">预测满溢</th></tr></thead>
              <tbody>
                <tr v-for="p in pred" :key="p.station_id">
                  <td><span class="cell-station"><b>{{ p.station_name || p.station_id }}</b><span>{{ p.station_id }} · {{ dec(p.slope_per_hour, 4) }}/h · 置信 {{ dec(p.confidence) }}</span></span></td>
                  <td><span v-html="fillBar(p.current_fill)"></span></td>
                  <td class="right mono nowrap">{{ num(p.eta_minutes) }} 分</td>
                  <td class="right mono">{{ ts(p.predicted_full_at) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="empty" v-else><b>暂无预测</b></div>
        </section>
      </div>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">C</span>站点负荷时序</h2><span class="panel-note">过去 24 小时 · 每 2 小时采样</span></div>
        <template v-if="DP.series.length">
          <div v-html="lineSvg"></div><div v-html="legend"></div>
        </template>
        <div class="empty" v-else><b>暂无时序数据</b></div>
      </section>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">D</span>历史计划</h2><span class="panel-note">GET /dispatch/plans</span></div>
        <div class="tw" v-if="planRows.length">
          <table class="data compact">
            <thead><tr><th>生成时间</th><th class="right">总里程</th><th class="right">预计耗时</th><th class="right">基线耗时</th><th class="right">节省</th><th class="right">站点数</th></tr></thead>
            <tbody>
              <tr v-for="p in planRows" :key="p.id || p.created_at">
                <td class="mono">{{ tsFull(p.created_at) }}</td>
                <td class="right mono">{{ dec(p.total_distance_km, 1) }} km</td>
                <td class="right mono">{{ num(p.estimated_minutes) }} 分</td>
                <td class="right mono">{{ num(p.baseline_minutes) }} 分</td>
                <td class="right mono">{{ num(p.saved_minutes) }} 分</td>
                <td class="right mono">{{ num(p.stops) }} 站</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="empty" v-else><b>暂无历史计划</b></div>
      </section>
    </template>
  </div>
</template>

<script>
import DemoNote from './DemoNote.vue'
import ViewSkeleton from './ViewSkeleton.vue'

export default {
  components: { DemoNote, ViewSkeleton },  data() { return { loading: true, err: '', planning: false }; },
  async mounted() {
    try {
      const r = await Promise.all([API.get('/dispatch/predictions'), API.get('/dispatch/plans?limit=8'), API.get('/dispatch/series?limit=8')]);
      DP.predictions = r[0];
      DP.plans = Array.isArray(r[1]) ? r[1] : (r[1].items || []);
      DP.series = (r[2] && r[2].series) || [];
    } catch (e) { this.err = apiErrorText(e); }
    this.loading = false;
  },
  computed: {
    base() { return DP.plan || DP.plans[0] || null; },
    stops() { return (DP.plan && DP.plan.stops) || []; },
    pred() { return (DP.predictions && DP.predictions.predictions) || []; },
    threshold() { return (DP.predictions && DP.predictions.threshold) || 0.9; },
    lineSvg() { return DP.series.length ? lineChart(DP.series, { threshold: this.threshold }).replace(/<polyline /g, '<polyline pathLength="1" ') : ''; },
    legend() { return chartLegend(DP.series); },
    planRows() { return DP.plans || []; }
  },
  methods: {
    async genPlan() {
      this.planning = true;
      try {
        DP.plan = await API.post('/dispatch/plan', {});
        toast('已生成路线：' + (DP.plan.stops || []).length + ' 站 · 节省 ' + num(DP.plan.saved_minutes) + ' 分钟');
        const r = await API.get('/dispatch/plans?limit=8');
        DP.plans = Array.isArray(r) ? r : (r.items || []);
      } catch (e) { toast(apiErrorText(e), true); }
      this.planning = false;
    }
  },
  

}
</script>
