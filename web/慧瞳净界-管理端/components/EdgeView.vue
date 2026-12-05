<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">03 / 边缘与检测</p><h1>边缘节点与检测引擎</h1></div>
      <div class="head-actions">
        <span class="head-meta" v-if="APPMETA.edge">帧率目标 {{ dec(APPMETA.edge.target_fps, 1) }} fps</span>
        <button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button>
      </div>
    </div>
    <view-skeleton v-if="loading"></view-skeleton>
    <div class="notice" v-else-if="err" role="alert"><b>接口请求失败</b><span>{{ err }}</span><button class="btn small" @click="$root.reload()">重试</button></div>
    <template v-else>
      <demo-note></demo-note>
      <div class="notice" v-if="APPMETA.backlog > 0" role="status"><b>缓存积压 {{ num(APPMETA.backlog) }} 帧</b></div>
      <div class="grid even">
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">A</span>检测引擎 /detector</h2><span class="panel-note">自述字段</span></div>
          <kv-block :rows="detRows" v-if="detRows.length"></kv-block><div class="empty" v-else><b>未返回字段</b></div></section>
        <section class="panel"><div class="panel-head"><h2 class="panel-title"><span class="idx">B</span>研判与核销 /reviewer</h2><span class="panel-note">自述字段</span></div>
          <kv-block :rows="revRows" v-if="revRows.length"></kv-block><div class="empty" v-else><b>未返回字段</b></div></section>
      </div>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">C</span>边缘节点</h2><span class="panel-note">目标帧率 {{ dec(APPMETA.edge.target_fps, 1) }} fps</span></div>
        <div class="tw" v-if="stations.length">
          <table class="data compact">
            <thead><tr><th>站点</th><th>在线</th><th class="right">帧数</th><th class="right">帧率</th><th class="right">推理时延</th><th class="right">积压</th><th class="right">最近帧</th><th class="right">操作</th></tr></thead>
            <tbody>
              <tr v-for="s in stations" :key="s.station_id">
                <td><span class="cell-station"><b>{{ s.station_name || s.station_id }}</b><span>{{ s.station_id }}</span></span></td>
                <td><span class="state" data-tone="ok" v-if="s.online"><i></i>在线</span><span class="state" data-tone="danger" v-else><i></i>离线</span></td>
                <td class="right mono">{{ num(s.frames) }}</td>
                <td class="right mono">{{ dec(s.fps, 1) }}</td>
                <td class="right mono">{{ num(s.infer_ms_avg) }} ms</td>
                <td class="right mono">{{ num(s.backlog) }}</td>
                <td class="right mono">{{ ts(s.last_frame_at) }}</td>
                <td><div class="actions">
                  <button class="btn small ghost" v-if="s.online" @click="$root.edgeAction(s.station_id, 'offline')">置为离线</button>
                  <template v-else>
                    <button class="btn small" @click="$root.edgeAction(s.station_id, 'online')">恢复</button>
                    <button class="btn small ghost" @click="$root.edgeAction(s.station_id, 'flush')">补传</button>
                  </template>
                </div></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="empty" v-else><b>当前账号可见范围内没有站点</b></div>
      </section>
      <section class="panel mt20">
        <div class="panel-head"><h2 class="panel-title"><span class="idx">D</span>实时拉流</h2><span class="panel-note">OpenCV + FFmpeg</span></div>
        <div class="tw" v-if="APPMETA.streams.length">
          <table class="data compact">
            <thead><tr><th>站点</th><th>状态</th><th class="right">帧数</th><th class="right">读帧 fps</th><th class="right">重连</th><th>最近错误</th><th class="right">操作</th></tr></thead>
            <tbody>
              <tr v-for="s in APPMETA.streams" :key="s.station_id">
                <td class="mono">{{ s.station_id }}</td>
                <td><span class="state" :data-tone="tone(s.state)"><i></i>{{ s.state || '—' }}</span></td>
                <td class="right mono">{{ num(s.frames) }}</td>
                <td class="right mono">{{ dec(s.reader_fps, 1) }}</td>
                <td class="right mono">{{ num(s.reconnects) }}</td>
                <td class="typeset">{{ s.last_error ? s.last_error : '—' }}</td>
                <td><div class="actions">
                  <button class="btn small ghost" @click="$root.streamAction(s.station_id, 1)">启动</button>
                  <button class="btn small ghost" @click="$root.streamAction(s.station_id, 0)">停止</button>
                </div></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="empty" v-else><b>暂无拉流状态</b></div>
      </section>
    </template>
  </div>
</template>

<script>
import DemoNote from './DemoNote.vue'
import ViewSkeleton from './ViewSkeleton.vue'
import KvBlock from './KvBlock.vue'

export default {
  components: { DemoNote, ViewSkeleton, KvBlock },  data() { return { loading: true, err: '' }; },
  async mounted() {
    try {
      const r = await Promise.all([API.get('/edge/status'), API.get('/streams'), API.get('/detector'), API.get('/reviewer')]);
      APPMETA.edge = r[0]; APPMETA.streams = Array.isArray(r[1]) ? r[1] : [];
      APPMETA.detector = r[2]; APPMETA.reviewer = r[3];
      APPMETA.backlog = typeof r[0].backlog_total === 'number' ? r[0].backlog_total : (r[0].stations || []).reduce((a, s) => a + (s.backlog || 0), 0);
    } catch (e) { this.err = apiErrorText(e); }
    this.loading = false;
  },
  computed: {
    stations() { return (APPMETA.edge && APPMETA.edge.stations) || []; },
    detRows() { return this.kvRows(APPMETA.detector); },
    revRows() { return this.kvRows(APPMETA.reviewer); }
  },
  methods: {
    kvRows(obj) {
      const skip = new Set(['labels']);
      return Object.keys(obj || {}).filter(k => !skip.has(k)).map(k => {
        const v = obj[k];
        let html;
        if (v && typeof v === 'object' && !Array.isArray(v)) {
          html = '<span class="mono" style="font-size:10.5px">' +
            Object.keys(v).map(kk => esc(kk) + '=' + esc(typeof v[kk] === 'object' ? JSON.stringify(v[kk]) : v[kk])).join(' · ') + '</span>';
        } else if (Array.isArray(v)) html = esc(v.join(' / '));
        else if (typeof v === 'boolean') html = v ? '是' : '否';
        else html = esc(v);
        return [k, html, typeof v === 'object' ? '' : 'mono'];
      });
    },
    tone(s) { return s.state === 'running' ? 'ok' : s.state === 'error' ? 'danger' : 'warn'; }
  },


}
</script>
