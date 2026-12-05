<template>
  <div>
    <transition name="fade"><div class="scrim on" v-if="d.on" @click="close"></div></transition>
    <div class="drawer" :class="{ on: d.on }" role="dialog" aria-modal="true">
      <div class="drawer-head">
        <div>
          <p class="eyebrow" v-if="d.kind === 'station'">STATION / {{ d.id }}</p>
          <p class="eyebrow" v-else>STATION / NEW</p>
          <h2 v-if="d.kind === 'station'">{{ s.name || (d.loading ? '读取站点…' : '') }}</h2>
          <h2 v-else>接入新点位</h2>
          <p class="detail-sub" v-if="d.kind === 'station' && s.address">{{ s.address }}</p>
        </div>
        <button class="icon-btn" @click="close" aria-label="关闭"><span v-html="ICON.close"></span></button>
      </div>
      <div class="drawer-body">
        <div class="loading" v-if="d.loading" style="padding:24px 0"><i></i>正在读取</div>
        <div class="notice" v-else-if="d.err" role="alert"><b>接口请求失败</b><span>{{ d.err }}</span></div>
        <template v-else-if="d.kind === 'station'">
          <div class="flex between align-c gap8" style="margin-bottom:14px">
            <div>
              <span class="state" data-tone="ok" v-if="s.online"><i></i>在线</span>
              <span class="state" data-tone="danger" v-else><i></i>离线</span>
              <span class="head-meta" style="margin-left:10px">{{ s.code || s.id }}</span>
            </div>
            <span v-html="fillBar(s.fill_ratio)"></span>
          </div>
          <kv-block :rows="stationRows"></kv-block>
          <template v-if="d.edge">
            <hr class="hr"><p class="subhead">边缘节点</p>
            <kv-block :rows="edgeRows"></kv-block>
          </template>
        </template>
        <template v-else>
          <label class="field"><span>站点名称</span><input v-model="ns.name" type="text" maxlength="24" placeholder="如：北门垃圾分类房"></label>
          <label class="field"><span>地址</span><input v-model="ns.addr" type="text" maxlength="40" placeholder="如：北门内侧 2 米"></label>
          <div class="grid even" style="gap:12px">
            <label class="field"><span>相机编号</span><input v-model="ns.cam" type="text" placeholder="CAM-07"></label>
            <label class="field"><span>边缘设备</span><input v-model="ns.edge" type="text" placeholder="EDGE-04"></label>
          </div>
          <label class="field"><span>保洁员</span><input v-model="ns.cleaner" type="text" placeholder="责任人姓名"></label>
          <label class="field"><span>社区网格员</span><input v-model="ns.grid" type="text" placeholder="责任人姓名"></label>
          <label class="field"><span>物业负责人</span><input v-model="ns.prop" type="text" placeholder="责任人姓名"></label>
        </template>
      </div>
      <div class="drawer-foot" v-if="d.kind === 'station' && s.id">
        <button class="btn" @click="gotoStationCases(s.id); close()">该站点工单</button>
        <button class="btn" @click="$root.streamAction(s.id, s.online ? 0 : 1)">{{ s.online ? '停止拉流' : '启动拉流' }}</button>
        <button class="btn primary" @click="$root.openFill(s.id)">校准满溢度</button>
      </div>
      <div class="drawer-foot" v-else-if="d.kind === 'new'">
        <button class="btn" @click="close">取消</button>
        <button class="btn primary" @click="createStation">创建站点</button>
      </div>
    </div>
  </div>
</template>

<script>
import KvBlock from './KvBlock.vue'

export default {
  components: { KvBlock },  data() { return { S, ns: { name: '', addr: '', cam: '', edge: '', cleaner: '', grid: '', prop: '' } }; },
  computed: {
    d() { return S.drawer; },
    s() { return this.d.data || {}; },
    fillW() { return Math.round((this.s.fill_ratio || 0) * 100) + '%'; },
    stationRows() {
      const s = this.s;
      if (!s.id) return [];
      return [
        ['站点编号', esc(s.code || s.id), 'mono'],
        ['地址', esc(s.address || '—')],
        ['相机 / 边缘设备', esc((s.camera || '—') + ' · ' + (s.edge_device || '—')), 'mono'],
        ['责任人', esc((s.cleaner || '—') + '（保洁） / ' + (s.grid_member || '—') + '（网格） / ' + (s.property_owner || '—') + '（物业）')],
        ['未闭环工单', esc(num(s.open_cases) + ' 单')],
        ['预计满溢', esc(s.eta_minutes != null ? num(s.eta_minutes) + ' 分钟' : '—')],
        ['拉流地址', esc(s.rtsp_url || '—'), 'mono'],
        ['时段', esc(s.phase || '—'), 'mono']
      ];
    },
    edgeRows() {
      const e = this.d.edge;
      if (!e) return [];
      return [
        ['在线', e.online ? '是' : '否'],
        ['帧 / 帧率', esc(num(e.frames) + ' · ' + dec(e.fps, 1) + ' fps')],
        ['推理时延', esc(num(e.infer_ms_avg) + ' ms')],
        ['缓存积压', esc(num(e.backlog) + ' 帧')],
        ['最近帧', esc(ts(e.last_frame_at))]
      ];
    }
  },
  methods: {
    close() { closeDrawer(); },
    async createStation() {
      if (!this.ns.name.trim()) { toast('请填写站点名称', true); return; }
      try {
        const s = await API.post('/stations', {
          name: this.ns.name.trim(), address: this.ns.addr, camera: this.ns.cam,
          edge_device: this.ns.edge, cleaner: this.ns.cleaner, grid_member: this.ns.grid, property_owner: this.ns.prop
        });
        closeDrawer();
        toast('已创建站点 ' + (s.code || s.id || this.ns.name));
        reloadAll();
      } catch (e) { toast(apiErrorText(e), true); }
    }
  },

  methods: { gotoStationCases }

}
</script>
