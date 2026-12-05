<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">04 / 送帧验证</p><h1>送帧验证与逐帧回放</h1></div>
      <div class="head-actions"><button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button></div>
    </div>
    <view-skeleton v-if="loading"></view-skeleton>
    <div class="notice" v-else-if="err" role="alert"><b>接口请求失败</b><span>{{ err }}</span><button class="btn small" @click="$root.reload()">重试</button></div>
    <template v-else>
      <demo-note></demo-note>
      <div class="lab">
        <div class="lab-side">
          <label class="field"><span>站点</span>
            <select class="select" id="labStation" style="width:100%" v-model="stationId">
              <option v-for="s in FRAMES.stations" :key="s.id" :value="s.id">{{ s.name }} · {{ s.id }}</option>
            </select></label>
          <div class="grid even" style="gap:12px">
            <label class="field"><span>满溢覆盖（可选）</span><input id="labFill" type="number" min="0" max="100" step="1" placeholder="0–100" v-model="fill"></label>
            <label class="field"><span>时段</span><select class="select" id="labPhase" style="width:100%" v-model="phase">
              <option value="">自动</option><option value="day">白天</option><option value="night">夜间</option><option value="rain">雨天</option></select></label>
          </div>
          <label class="drop" id="labDrop" for="labFile">
            <input type="file" id="labFile" accept="image/*" class="sr-only" @change="onFile">
            <span id="labThumbWrap" v-html="FRAMES.file ? '<img class=&quot;thumb&quot; alt=&quot;待送帧预览&quot; src=&quot;' + FRAMES.file + '&quot;>' : ''"></span>
            <b>选择一张现场画面</b>
          </label>
          <button class="btn primary wide mt14" id="labSubmit" @click="submit" :aria-busy="resLoading"><span v-html="ICON.frames"></span>送帧并检测</button>
        </div>
        <div class="lab-result" id="labResult">
          <div class="loading" v-if="resLoading" style="padding:20px 0"><i></i>推理中…</div>
          <template v-else-if="result">
            <div class="flex between align-c" style="margin-bottom:12px">
              <span class="state" data-tone="ok"><i></i>{{ (result.detections || []).length ? '检出目标' : '未检出目标' }}</span>
              <span class="head-meta">{{ result.engine || '' }} · {{ num(result.infer_ms) }} ms</span>
            </div>
            <dl class="kv">
              <dt>满溢估计</dt><dd class="mono">{{ pct((result.fill_estimate || {}).value != null ? result.fill_estimate.value : result.station_fill_ratio) }}（置信 {{ dec((result.fill_estimate || {}).confidence) }}）</dd>
              <dt>站点满溢度</dt><dd class="mono">{{ pct(result.station_fill_ratio) }}</dd>
              <dt>检测框</dt><dd class="mono">{{ (result.detections || []).length ? (result.detections.length + ' 个（bbox 归一化）') : '无' }}</dd>
            </dl>
            <template v-if="(result.detections || []).length">
              <hr class="hr"><p class="subhead">检测结果</p>
              <div class="detect-list">
                <div class="detect" v-for="(d, i) in result.detections" :key="i">
                  <b>{{ detName(d) }}</b><span>{{ dec(d.confidence) }}</span>
                  <span class="bbox">{{ (d.bbox || []).map(v => dec(v, 2)).join(', ') }}</span>
                </div>
              </div>
            </template>
            <template v-if="(result.decisions || []).length">
              <hr class="hr"><p class="subhead">规则决策</p>
              <ul class="decisions">
                <li v-for="(d, i) in result.decisions" :key="i">
                  <span v-html="levelTagHtml(d.level)"></span><span>{{ d.action || '' }}{{ d.reason ? ' · ' + d.reason : '' }}</span>
                </li>
              </ul>
            </template>
            <details class="raw mt14"><summary>原始响应</summary><pre class="json">{{ JSON.stringify(result, null, 2) }}</pre></details>
          </template>
          <div class="empty" v-else><b>等待送帧</b></div>
        </div>
      </div>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>最近逐帧记录</h2><span class="panel-note">GET /frames?limit=12</span></div>
        <div class="tw" v-if="recent.length">
          <table class="data compact">
            <thead><tr><th>帧</th><th>站点</th><th>时间</th><th>引擎</th><th class="right">时延</th><th>命中</th><th class="right">最高置信</th></tr></thead>
            <tbody>
              <tr v-for="f in recent" :key="f.frame_id">
                <td class="mono">{{ f.frame_id || '—' }}</td>
                <td><span class="cell-station"><b>{{ f.station_name || f.station_id }}</b><span>{{ f.station_id }}</span></span></td>
                <td class="mono">{{ ts(f.ts) }}</td>
                <td class="mono">{{ f.engine || '—' }}</td>
                <td class="right mono">{{ num(f.infer_ms) }} ms</td>
                <td class="typeset"><template v-if="(f.event_keys || []).length || (f.detections || []).length"><b v-for="k in (f.event_keys || []).length ? f.event_keys : (f.detections || []).map(d => d.event_type)" :key="k">{{ (EVENT[k] && EVENT[k].name) || k }}</b>　</template><span class="muted" v-else>无命中</span></td>
                <td class="right mono">{{ (f.detections || []).length ? dec(Math.max.apply(null, f.detections.map(d => d.confidence || 0))) : '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="empty" v-else><b>暂无逐帧记录</b></div>
      </section>
    </template>
  </div>
</template>

<script>
import DemoNote from './DemoNote.vue'
import ViewSkeleton from './ViewSkeleton.vue'

export default {
  components: { DemoNote, ViewSkeleton },  data() { return { loading: true, err: '', result: null, resLoading: false, fileName: '', fileUrl: '', fileSize: 0, fill: '', phase: '', stationId: '' }; },
  async mounted() {
    try {
      const r = await Promise.all([API.get('/frames?limit=12'), API.get('/stations')]);
      FRAMES.recent = Array.isArray(r[0]) ? r[0] : [];
      FRAMES.stations = Array.isArray(r[1]) ? r[1] : (r[1].items || []);
      if (FRAMES.stations.length) this.stationId = FRAMES.stations[0].id;
    } catch (e) { this.err = apiErrorText(e); }
    this.loading = false;
  },
  computed: { recent() { return FRAMES.recent; } },
  methods: {
    onFile(e) {
      const f = e.target.files && e.target.files[0];
      if (!f) return;
      const self = this;
      const rd = new FileReader();
      rd.onload = () => { FRAMES.file = String(rd.result); };
      rd.onerror = () => toast('读取图片失败', true);
      rd.readAsDataURL(f);
    },
    async submit() {
      if (!this.stationId) { toast('请选择站点', true); return; }
      const body = { station_id: this.stationId };
      if (this.fill !== '' && this.fill != null) body.fill_ratio = clampN(Number(this.fill) / 100, 0, 1);
      if (this.phase) body.phase = this.phase;
      if (FRAMES.file) body.image_base64 = FRAMES.file;
      this.resLoading = true; this.result = null;
      try {
        this.result = await API.post('/detections', body);
        const r = await API.get('/frames?limit=12');
        FRAMES.recent = Array.isArray(r) ? r : [];
      } catch (e) { toast(apiErrorText(e), true); }
      this.resLoading = false;
    },
    detName(d) { return d.event_name || (EVENT[d.event_type] && EVENT[d.event_type].name) || d.event_type; }
  },

  methods: { levelTagHtml }

}
</script>
