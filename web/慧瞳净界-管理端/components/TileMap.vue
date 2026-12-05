<template>
  <div class="tile-map" ref="box" @wheel="onWheel" @pointerdown="onDown" @pointermove="onMove" @pointerup="onUp" @pointercancel="onUp" v-if="!offline">
    <div class="tm-tiles">
      <template v-for="t in view" :key="t.key">
        <img v-if="tiles[t.key] && tiles[t.key].src" :src="tiles[t.key].src" :style="{ left: t.px + 'px', top: t.py + 'px' }" @error="tileErr($event)" alt="">
      </template>
    </div>
    <template v-for="m in markers" :key="m.s.id">
      <span class="tm-marker" :class="{ hot: Number(m.s.fill_ratio) >= .85, off: m.s.online === false, sel: sel === m.s.id }"
        :style="{ left: m.x + 'px', top: m.y + 'px' }" @click.stop="clickMarker(m.s.id)"
        role="button" :aria-label="m.s.name"></span>
      <span class="tm-tag" :class="{ flip: m.flip }" :style="{ left: m.x + 'px', top: m.y + 'px' }">
        <b>{{ m.s.name }}</b><span>{{ m.s.code || m.s.id }} · {{ pct(Number(m.s.fill_ratio)) }}{{ m.s.online === false ? ' · 离线' : '' }}</span>
      </span>
    </template>
    <div v-if="selS && selPos" class="tm-pop" :style="{ left: selPos.x + 'px', top: selPos.y + 'px' }">
      <h4>{{ selS.name }}</h4>
      <p class="code">{{ selS.code || selS.id }} · {{ selS.camera || '—' }}</p>
      <div class="row">
        <span class="state" data-tone="ok" v-if="selS.online"><i></i>在线</span>
        <span class="state" data-tone="danger" v-else><i></i>离线</span>
        <div class="fill" :class="{ hot: Number(selS.fill_ratio) >= .85 }" style="min-width:80px"><div class="track"><i :style="{ width: Math.round((selS.fill_ratio||0)*100) + '%' }"></i></div><span class="v">{{ pct(selS.fill_ratio) }}</span></div>
      </div>
      <div class="btns">
        <button class="btn small" @click.stop="$emit('open', selS.id)">详情</button>
        <button class="btn small ghost" @click.stop="sel = null">关闭</button>
      </div>
    </div>
    <div class="tm-switch">
      <button :class="{ on: base === 'sat' }" @click="setBase('sat')">卫星</button>
      <button :class="{ on: base === 'street' }" @click="setBase('street')">标准</button>
    </div>
    <div class="tm-ctrl">
      <button class="tm-btn" @click="zoomBy(1)" aria-label="放大">+</button>
      <button class="tm-btn" @click="zoomBy(-1)" aria-label="缩小">−</button>
      <button class="tm-btn" @click="fit()" aria-label="复位" v-html="ICON_FIT"></button>
    </div>
    <span class="tm-attrib">{{ base === 'sat' ? '© Esri World Imagery' : '© OpenStreetMap' }}</span>
  </div>
  <div v-else style="position:relative">
    <div class="map" v-html="siteMapSvg"></div>
    <span class="tm-fallback-note">离线 · 示意底图</span>
  </div>
</template>

<script>
export default {
  props: { stations: { type: Array, default: () => [] } },
  emits: ['open'],
  data() {
    return { z: 13, cpx: { x: 0, y: 0 }, w: 900, h: 430, base: 'sat', tiles: {}, fail: 0, offline: false, sel: null, drag: null };
  },
  computed: {
    scale() { return 256 * Math.pow(2, this.z); },
    view() {
      const z = this.z, s = 256, n = Math.pow(2, z);
      const x0 = Math.floor((this.cpx.x - this.w / 2) / s) - 1, x1 = Math.floor((this.cpx.x + this.w / 2) / s) + 1;
      const y0 = Math.floor((this.cpx.y - this.h / 2) / s) - 1, y1 = Math.floor((this.cpx.y + this.h / 2) / s) + 1;
      const out = [];
      for (let x = x0; x <= x1; x++) for (let y = y0; y <= y1; y++) {
        const ty = ((y % n) + n) % n;
        if (ty < 0 || ty >= n) continue;
        let tx = ((x % n) + n) % n;
        out.push({
          key: z + '/' + tx + '/' + ty,
          px: x * s - this.cpx.x + this.w / 2,
          py: y * s - this.cpx.y + this.h / 2,
          tx, ty, z
        });
      }
      return out;
    },
    markers() {
      return this.stations.map(s => {
        const wx = (Number(s.lng) + 180) / 360 * this.scale;
        const wy = mercY(Number(s.lat)) * this.scale;
        const x = wx - this.cpx.x + this.w / 2, y = wy - this.cpx.y + this.h / 2;
        const flip = x > this.w - 150;
        return { s, x, y, flip, on: x > -60 && x < this.w + 60 && y > -40 && y < this.h + 40 };
      }).filter(m => m.on);
    },
    selS() { return this.stations.find(x => x.id === this.sel) || null; },
    selPos() {
      const m = this.markers.find(m => m.s.id === this.sel);
      return m ? { x: m.x, y: m.y } : null;
    },
    siteMapSvg() { return siteMap(this.stations); }
  },
  methods: {
    unit2px(u, v) { return { x: u * this.scale, y: v * this.scale }; },
    px2unit(x, y) { return { u: x / this.scale, v: y / this.scale }; },
    screenW(x, y) { return { x: this.cpx.x + x - this.w / 2, y: this.cpx.y + y - this.h / 2 }; },
    unit2ll(u, v) {
      const lng = u * 360 - 180;
      const n = Math.PI * (1 - 2 * v);
      const lat = Math.atan(Math.sinh(n)) * 180 / Math.PI;
      return { lat, lng };
    },
    fit() {
      const list = this.stations.filter(s => isFinite(Number(s.lat)) && isFinite(Number(s.lng)));
      if (!list.length) return;
      const us = list.map(s => ({ u: (Number(s.lng) + 180) / 360, v: mercY(Number(s.lat)) }));
      const u0 = Math.min.apply(null, us.map(p => p.u)), u1 = Math.max.apply(null, us.map(p => p.u));
      const v0 = Math.min.apply(null, us.map(p => p.v)), v1 = Math.max.apply(null, us.map(p => p.v));
      const bw = Math.max(u1 - u0, 1e-5), bh = Math.max(v1 - v0, 1e-5);
      const z = clampN(Math.floor(Math.log2(Math.min((this.w * .66) / bw, (this.h * .66) / bh) / 256)), 3, 17);
      this.z = z;
      this.cpx = { x: (u0 + u1) / 2 * 256 * Math.pow(2, z), y: (v0 + v1) / 2 * 256 * Math.pow(2, z) };
      this.sel = null;
    },
    syncTiles() {
      const v = Array.isArray(this.view) ? this.view : [];
      const keep = {};
      v.forEach(t => { keep[t.key] = 1; });
      const cur = this.tiles || {};
      const next = {};
      Object.keys(cur).forEach(k => { if (keep[k]) next[k] = cur[k]; });
      v.forEach(t => { if (!next[t.key]) next[t.key] = { src: this.tileSrc(t) }; });
      this.tiles = next;
    },
    tileSrc(t) {
      return this.base === 'sat'
        ? 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/' + t.z + '/' + t.ty + '/' + t.tx
        : 'https://tile.openstreetmap.org/' + t.z + '/' + t.tx + '/' + t.ty + '.png';
    },
    tileErr(e) {
      const src = (e.target && e.target.getAttribute('src')) || '';
      if (!src) return;
      this.fail++;
      if (this.fail >= 6) this.offline = true;
    },
    setBase(b) { this.base = b; this.fail = 0; this.offline = false; this.syncTiles(); },
    zoomBy(d, ax, ay) {
      if (ax === undefined) { ax = this.w / 2; ay = this.h / 2; }
      const before = this.screenW(ax, ay);
      const z2 = clampN(this.z + d, 3, 17);
      if (z2 === this.z) return;
      const s1 = 256 * Math.pow(2, this.z), s2 = 256 * Math.pow(2, z2);
      const w2 = { x: before.x / s1 * s2, y: before.y / s1 * s2 };
      this.z = z2;
      this.cpx = { x: w2.x - (ax - this.w / 2), y: w2.y - (ay - this.h / 2) };
      this.syncTiles();
    },
    onWheel(e) { e.preventDefault(); this.zoomBy(e.deltaY < 0 ? 1 : -1, e.offsetX, e.offsetY); },
    onDown(e) {
      this.drag = { x: e.clientX, y: e.clientY, c: { ...this.cpx } };
      e.target.setPointerCapture && e.target.setPointerCapture(e.pointerId);
    },
    onMove(e) {
      if (!this.drag) return;
      this.cpx = { x: this.drag.c.x - (e.clientX - this.drag.x), y: this.drag.c.y - (e.clientY - this.drag.y) };
      this.syncTiles();
    },
    onUp() { this.drag = null; },
    clickMarker(id) { this.sel = this.sel === id ? null : id; }
  },
  watch: {
    stations: { handler() { this.fit(); this.syncTiles(); }, immediate: false },
    view() { this.syncTiles(); }
  },
  mounted() {
    console.log('[MAPDBG] vue=', Vue.version, '| ckeys=', JSON.stringify(Object.keys(this.$options.computed || {})), '| view t=', typeof this.view, '| scale t=', typeof this.scale, '| w/h=', this.w, this.h);
    const box = this.$refs.box;
    if (!box) return;
    this.w = box.clientWidth || 900; this.h = box.clientHeight || 430;
    this.fit(); this.syncTiles();
    this.ro = new ResizeObserver(() => {
      if (!this.$refs.box) return;
      this.w = this.$refs.box.clientWidth || 900; this.h = this.$refs.box.clientHeight || 430;
      this.fit(); this.syncTiles();
    });
    this.ro.observe(box);
  },


}
</script>
<style scoped>
/* 卫星瓦片地图：标记 / 标签 / 弹窗 / 控件 / 归属行 */
.tile-map { position: relative; height: 430px; overflow: hidden; background: #101410; touch-action: none; cursor: grab; }
.tile-map:active { cursor: grabbing; }
.tm-marker.sel { box-shadow: 0 0 0 4px rgba(87, 168, 131, .4), 0 1px 5px rgba(0, 0, 0, .55); }
</style>
