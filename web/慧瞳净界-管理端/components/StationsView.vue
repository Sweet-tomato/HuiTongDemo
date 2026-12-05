<template>
  <div>
    <div class="page-head">
      <div><p class="eyebrow">02 / 站点管理</p><h1>站点与点位</h1></div>
      <div class="head-actions">
        <button class="btn" v-if="canWrite" @click="$root.newStationModal()"><span v-html="ICON.plus"></span>新建站点</button>
        <button class="btn" @click="$root.reload()"><span v-html="ICON.refresh"></span>刷新</button>
      </div>
    </div>
    <view-skeleton v-if="loading"></view-skeleton>
    <div class="notice" v-else-if="err" role="alert"><b>接口请求失败</b><span>{{ err }}</span><button class="btn small" @click="$root.reload()">重试</button></div>
    <template v-else>
      <demo-note></demo-note>
      <div class="filters">
        <input class="input" id="stQ" type="search" placeholder="搜索站点名称 / 编号 / 地址" aria-label="搜索站点" style="min-width:220px" v-model="STATIONS.q">
        <select class="select" id="stOnline" aria-label="在线状态" v-model="STATIONS.online">
          <option value="">全部状态</option><option value="1">在线</option><option value="0">离线</option></select>
        <select class="select" id="stLoad" aria-label="负荷区间" v-model="STATIONS.load">
          <option value="">全部负荷</option><option value="hot">≥ 85%</option><option value="mid">50%–85%</option><option value="low">&lt; 50%</option></select>
        <span class="grow"></span><span class="head-meta">共 {{ rows.length }} / {{ STATIONS.list.length }} 个站点</span>
      </div>
      <div class="tw" style="background:var(--paper-2);border:1px solid var(--line);border-radius:3px;padding:4px 18px 8px">
        <table class="data">
          <thead><tr><th>站点</th><th>地址</th><th>状态</th><th>满溢度</th><th class="right">未闭环</th><th>责任人</th><th class="right">预计满溢</th><th class="right">操作</th></tr></thead>
          <tbody>
            <tr v-for="s in rows" :key="s.id" class="clickable" @click="$root.openStation(s.id)">
              <td><span class="cell-station"><b>{{ s.name }}</b><span>{{ s.code || s.id }} · {{ s.camera || '—' }}</span></span></td>
              <td>{{ s.address || '—' }}</td>
              <td><span class="state" data-tone="ok" v-if="s.online"><i></i>在线</span><span class="state" data-tone="danger" v-else><i></i>离线</span></td>
              <td><span v-html="fillBar(s.fill_ratio)"></span></td>
              <td class="right mono">{{ num(s.open_cases) }}</td>
              <td class="typeset">{{ s.cleaner || '—' }} / {{ s.grid_member || '—' }} / {{ s.property_owner || '—' }}</td>
              <td class="right mono">{{ s.eta_minutes != null ? num(s.eta_minutes) + ' 分' : '—' }}</td>
              <td><div class="actions">
                <button class="btn small" @click.stop="$root.openFill(s.id)">校准</button>
                <button class="btn small ghost" @click.stop="$root.openStation(s.id)">详情</button>
              </div></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="empty" v-if="!rows.length" style="padding-top:60px"><b>没有匹配的站点</b></div>
    </template>
  </div>
</template>

<script>
import DemoNote from './DemoNote.vue'
import ViewSkeleton from './ViewSkeleton.vue'

export default {
  components: { DemoNote, ViewSkeleton },  data() { return { loading: true, err: '' }; },
  async mounted() {
    try {
      const list = await API.get('/stations');
      STATIONS.list = Array.isArray(list) ? list : (list.items || []);
      STATIONS.q = ''; STATIONS.online = ''; STATIONS.load = '';
    } catch (e) { this.err = apiErrorText(e); }
    this.loading = false;
  },
  computed: {
    rows() { return stationRows(); },
    canWrite() { return can('stationsWrite'); }
  },


}
</script>
