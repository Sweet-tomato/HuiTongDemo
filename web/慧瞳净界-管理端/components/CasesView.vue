<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">05 / 事件中心</p><h1>工单台账与闭环</h1></div>
      <div class="head-actions">
        <button class="btn" @click="$root.exportCases()"><span v-html="ICON.download"></span>导出台账</button>
        <button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button>
      </div>
    </div>
    <view-skeleton v-if="loading"></view-skeleton>
    <div class="notice" v-else-if="err" role="alert"><b>接口请求失败</b><span>{{ err }}</span><button class="btn small" @click="$root.reload()">重试</button></div>
    <template v-else>
      <demo-note></demo-note>
      <div class="tabs" role="tablist">
        <button class="tab" role="tab" v-for="t in CASE_TABS" :key="t[0]" :aria-selected="CASES.tab === t[0]" @click="setTab(t[0])">{{ t[1] }}<span class="n">{{ counts[t[0]] }}</span></button>
      </div>
      <div class="filters">
        <input class="input" id="caseQ" type="search" placeholder="搜索工单号 / 站点 / 责任人" aria-label="搜索工单" v-model="CASES.q" style="min-width:200px">
        <select class="select" id="caseStation" aria-label="站点" v-model="CASES.filters.station">
          <option value="">全部站点</option><option v-for="p in stationOpts" :key="p[0]" :value="p[0]">{{ p[1] }}</option></select>
        <select class="select" id="caseEvent" aria-label="事件类型" v-model="CASES.filters.event">
          <option value="">全部类型</option><option v-for="p in eventOpts" :key="p[0]" :value="p[0]">{{ p[1] }}</option></select>
        <select class="select" id="caseRole" aria-label="处置角色" v-model="CASES.filters.role">
          <option value="">全部角色</option><option v-for="p in roleOpts" :key="p[0]" :value="p[0]">{{ p[1] }}</option></select>
        <span class="grow"></span><span class="head-meta">{{ list.length }} / {{ CASES.all.length }} 条</span>
      </div>
      <div class="split">
        <div class="list-pane" id="caseList">
          <button class="list-item" v-for="c in list" :key="c.id" :aria-current="CASES.selected === c.id" @click="select(c.id)">
            <span class="li-top"><span class="mono">{{ c.id }} · {{ c.station_id }}</span><level-tag :l="c.level"></level-tag></span>
            <b>{{ (c.station_name || '') + ' · ' + (c.event_name || '') }}</b>
            <span class="li-sub"><state-tag :status="c.status"></state-tag><span>{{ ago(c.created_at) }}</span></span>
          </button>
          <div class="empty" v-if="!list.length"><b>没有匹配的工单</b></div>
        </div>
        <div class="detail-pane" id="caseDetail">
          <div class="empty" style="padding-top:90px" v-if="!CASES.selected"><b>选择左侧工单</b></div>
          <div class="loading" v-else-if="CASES.loadingDetail || !CASES.detail" style="padding:30px 0"><i></i>正在读取 /cases/{{ CASES.selected }}</div>
          <template v-else>
            <div class="detail-head">
              <div>
                <p class="eyebrow">CASE / {{ CASES.detail.id }}</p>
                <h2 class="detail-title">{{ (CASES.detail.station_name || CASES.detail.station_id) + ' · ' + (CASES.detail.event_name || CASES.detail.event_type) }}</h2>
                <p class="detail-sub"><span v-html="levelTagHtml(CASES.detail.level)"></span> · <span v-html="stateTagHtml(CASES.detail.status)"></span> · 处置角色 {{ CASES.detail.role_name || ROLE[CASES.detail.role] || '—' }} · 上报 {{ ts(CASES.detail.created_at) }}</p>
              </div>
              <div class="detail-actions">
                <button class="btn primary" v-if="canAck(CASES.detail)" @click="ack(CASES.detail.id)">接单</button>
                <button class="btn" :class="{ primary: !canAck(CASES.detail) }" v-if="canHandle(CASES.detail)" @click="$root.openHandle(CASES.detail.id)">处置回传</button>
                <button class="btn" v-if="canEscalate(CASES.detail)" @click="$root.openEscalate(CASES.detail.id)">人工升级</button>
              </div>
            </div>
            <kv-block :rows="detailRows"></kv-block>
            <p class="foot-note" v-if="CASES.detail.closed_reason">闭环说明：{{ CASES.detail.closed_reason }}</p>
            <template v-if="CASES.detail.verify">
              <hr class="hr">
              <div class="verify" :class="CASES.detail.verify.passed ? 'pass' : 'fail'">
                <b>{{ CASES.detail.verify.passed ? '核销通过' : '核销未通过' }}</b>
                <p>复检得分 {{ dec(CASES.detail.verify.score) }} · {{ CASES.detail.verify.reason || '' }}</p>
              </div>
            </template>
            <template v-if="CASES.detail.verdict && (CASES.detail.verdict.summary || CASES.detail.verdict.incident_category)">
              <hr class="hr"><p class="subhead">研判结论</p>
              <div class="verdict">
                <div class="vk"><b>{{ CASES.detail.verdict.incident_category || '研判' }}</b><span class="micro" v-if="CASES.detail.verdict.notifications">VLM</span></div>
                <p>{{ CASES.detail.verdict.summary || '' }}</p>
              </div>
              <dl class="notify mt14">
                <template v-for="k in ['cleaner', 'property', 'grid']" :key="k">
                  <template v-if="CASES.detail.verdict.notifications && CASES.detail.verdict.notifications[k]">
                    <dt>{{ ROLE[k] }}</dt><dd>{{ CASES.detail.verdict.notifications[k] }}</dd>
                  </template>
                </template>
              </dl>
            </template>
            <hr class="hr"><p class="subhead">处置时间线</p>
            <div class="timeline" v-if="timeline.length">
              <div class="tl" v-for="(t, i) in timeline" :key="i" :data-kind="t.kind">
                <time>{{ tsFull(t.ts) }}</time><b>{{ t.message || t.kind }}</b>
              </div>
            </div>
            <p class="muted" style="font-size:12px" v-else>暂无时间线记录。</p>
            <hr class="hr"><p class="subhead">推送台账</p>
            <div class="tw" v-if="pushes.length">
              <table class="data compact">
                <thead><tr><th>通道</th><th>角色</th><th>接收人</th><th>状态</th><th class="right">时延</th><th>发送时间</th><th>说明</th></tr></thead>
                <tbody>
                  <tr v-for="(p, i) in pushes" :key="i">
                    <td class="mono">{{ p.channel }}</td>
                    <td>{{ p.role_name || ROLE[p.role] || p.role }}</td>
                    <td>{{ p.recipient || '—' }}</td>
                    <td><span class="state" data-tone="danger" v-if="p.status === 'failed'"><i></i>失败</span><span class="state" data-tone="ok" v-else-if="p.status === 'acked'"><i></i>已接单</span><span class="state" data-tone="active" v-else><i></i>已送达</span></td>
                    <td class="right mono">{{ p.latency_ms ? num(p.latency_ms) + ' ms' : '—' }}</td>
                    <td class="mono">{{ ts(p.sent_at) }}</td>
                    <td class="typeset">{{ p.detail || '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p class="muted" style="font-size:12px" v-else>该工单尚无推送记录。</p>
            <details class="raw mt14"><summary>原始响应</summary><pre class="json">{{ detailJson }}</pre></details>
          </template>
        </div>
      </div>
    </template>
  </div>
</template>

<script>
import DemoNote from './DemoNote.vue'
import StateTag from './StateTag.vue'
import LevelTag from './LevelTag.vue'
import ViewSkeleton from './ViewSkeleton.vue'

export default {
  components: { DemoNote, StateTag, LevelTag, ViewSkeleton },  data() { return { loading: !CASES.loaded, err: '' }; },
  async mounted() {
    if (S.pendingStation) { CASES.filters.station = S.pendingStation; S.pendingStation = ''; }
    if (S.caseId && CASES.selected !== S.caseId) { CASES.selected = S.caseId; CASES.detail = null; }
    if (!CASES.loaded) {
      try {
        const r = await API.get('/cases?status=all&limit=200');
        CASES.all = (r && (r.cases || r.items)) || [];
        CASES.loaded = true;
      } catch (e) { this.err = apiErrorText(e); }
    }
    this.loading = false;
    if (CASES.selected) this.loadDetail(CASES.selected);
  },
  computed: {
    list() { return caseFiltered(); },
    counts() {
      const c = {};
      CASE_TABS.forEach(t => {
        c[t[0]] = t[0] === 'all' ? CASES.all.length
          : t[0] === 'open' ? CASES.all.filter(x => OPEN_STATES.includes(x.status)).length
            : CASES.all.filter(x => x.status === t[0]).length;
      });
      return c;
    },
    stationOpts() { return uniqPairs(CASES.all.map(c => [c.station_id, c.station_name])); },
    eventOpts() { return uniqPairs(CASES.all.map(c => [c.event_type, c.event_name])); },
    roleOpts() { return Object.keys(ROLE).filter(r => CASES.all.some(c => c.role === r)).map(r => [r, ROLE[r]]); },
    detail() { return CASES.detail; },
    detailRows() {
      const c = CASES.detail;
      if (!c) return [];
      return [
        ['工单编号', esc(c.id), 'mono'],
        ['站点', esc((c.station_name || '—') + '（' + (c.station_id || '') + '）')],
        ['等级', levelTagHtml(c.level) + ' ' + esc(c.level_name || '')],
        ['状态', stateTagHtml(c.status)],
        ['责任人', esc(c.assignee || '—')],
        ['命中 / 置信', esc(num(c.hit_frames) + ' 帧 · ' + dec(c.avg_confidence))],
        ['重复合并', esc(num(c.duplicate_count) + ' 次')],
        ['推送时间', esc(c.pushed_at ? tsFull(c.pushed_at) : '—'), 'mono'],
        ['升级时限', esc(c.escalation_due_at ? tsFull(c.escalation_due_at) : '—'), 'mono']
      ];
    },
    timeline() { return (CASES.detail && CASES.detail.timeline) || []; },
    pushes() { return (CASES.detail && CASES.detail.pushes) || []; },
    detailJson() { return CASES.detail ? JSON.stringify(CASES.detail, null, 2) : ''; }
  },
  methods: {
    canAck(c) { return c && !['acked', 'verified', 'rejected', 'suppressed', 'closed'].includes(c.status); },
    canHandle(c) { return c && !['verified', 'suppressed', 'closed'].includes(c.status); },
    canEscalate(c) { return c && !['verified', 'suppressed', 'closed'].includes(c.status); },
    async loadDetail(id) {
      CASES.loadingDetail = true; CASES.detail = null;
      const c = await API.get('/cases/' + encodeURIComponent(id)).catch(e => { toast(apiErrorText(e), true); return null; });
      if (CASES.selected !== id) return;
      CASES.detail = c; CASES.loadingDetail = false;
    },
    select(id) {
      CASES.selected = id; CASES.detail = null;
      try { history.replaceState(null, '', '#/cases/' + id); } catch (e) { }
      this.loadDetail(id);
    },
    setTab(t) { CASES.tab = t; },
    async ack(id) {
      try {
        await API.post('/cases/' + encodeURIComponent(id) + '/ack', { operator: (S.me && S.me.email) || '' });
        toast('已接单：' + id);
        this.refresh(id);
      } catch (e) { toast(apiErrorText(e), true); }
    },
    async refresh(id) {
      const r = await API.get('/cases?status=all&limit=200').catch(() => null);
      if (!r) return;
      CASES.all = (r && (r.cases || r.items)) || [];
      if (CASES.selected === id) this.loadDetail(id);
    }
  },
  

}
</script>
