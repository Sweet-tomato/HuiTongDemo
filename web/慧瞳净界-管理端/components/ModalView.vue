<template>
  <div class="modal-wrap" v-if="m.on" @mousedown.self="close">
    <div class="modal" role="dialog" aria-modal="true">
      <div class="modal-head"><h2>{{ m.kind === 'fill' ? '人工满溢校准' : m.kind === 'escalate' ? '人工升级' : m.kind === 'handle' ? '处置回传' : m.kind === 'panel' ? '诊断与数据源' : '改绑定站点' }}</h2>
        <button class="icon-btn" @click="close" aria-label="关闭"><span v-html="ICON.close"></span></button></div>
      <div class="modal-body">
        <template v-if="m.kind === 'fill'">
          <label class="field"><span>满溢度（0–100%）</span>
            <input type="range" min="0" max="100" step="1" v-model="d.v">
            <em>当前读数 <b>{{ d.v }}%</b></em></label>
          <label class="field"><span>备注（可选）</span><input type="text" maxlength="80" placeholder="如：现场人工复核，桶内已近桶口" v-model="d.note"></label>
        </template>
        <template v-else-if="m.kind === 'escalate'">
          <label class="field"><span>升级原因（可选）</span><textarea class="textarea" maxlength="200" placeholder="如：同一人员反复违规投放，需要网格员到场" v-model="d.reason"></textarea></label>
        </template>
        <template v-else-if="m.kind === 'handle'">
          <label class="drop" for="hdFile" style="padding:18px 14px">
            <input type="file" id="hdFile" accept="image/*" class="sr-only" @change="onFile">
            <span v-if="d.photo"><img class="thumb" alt="处置照片预览" :src="d.photo"></span>
            <b>选择现场照片</b>
          </label>
          <p class="foot-note" id="hdNote" v-if="d.name">{{ d.name }}</p>
          <label class="field"><span>处置说明（可选，≤200 字）</span><textarea class="textarea" maxlength="200" placeholder="如：已清运 2 号桶并冲洗地面" v-model="d.note"></textarea></label>
        </template>
        <template v-else-if="m.kind === 'panel'">
          <div class="seg" role="group" aria-label="数据源">
            <button type="button" :aria-pressed="d.mode === 'demo'" @click="setMode('demo')">演示数据</button>
            <button type="button" :aria-pressed="d.mode === 'live'" @click="setMode('live')">连接接口</button>
          </div>
          <label class="field" v-show="d.mode === 'live'"><span>Base URL</span><input type="url" v-model="d.base" placeholder="https://<部署域名>/api/v1"></label>
          <p class="subhead">当前身份</p>
          <kv-block :rows="meRows()"></kv-block>
          <hr class="hr"><p class="subhead">连通性</p>
          <div class="flex gap8 align-c">
            <button class="btn small" @click="testHealth" :aria-busy="testBusy">测试 /health</button>
            <span class="head-meta">{{ d.test || '未测试' }}</span>
          </div>
          <hr class="hr"><p class="subhead">快捷键</p>
          <p class="foot-note"><kbd>⌘K</kbd> / <kbd>Ctrl K</kbd> 打开命令面板 · <kbd>Esc</kbd> 关闭抽屉与弹窗</p>
        </template>
        <template v-else-if="m.kind === 'user-edit'">
          <p class="micro" style="margin-bottom:8px">{{ d.email }}</p>
          <div class="acct-list" style="grid-template-columns:1fr 1fr">
            <label class="acct" v-for="sid in DEMO.stations.map(s => s.id)" :key="sid" style="display:flex;align-items:center;gap:7px">
              <input type="checkbox" :value="sid" :checked="d.checked.includes(sid)" @change="toggleStation(sid)"><b>{{ sid }}</b></label>
          </div>
        </template>
      </div>
      <div class="modal-foot">
        <template v-if="m.kind === 'fill'">
          <button class="btn" @click="close">取消</button>
          <button class="btn primary" @click="fillSubmit">提交校准</button>
        </template>
        <template v-else-if="m.kind === 'escalate'">
          <button class="btn" @click="close">取消</button>
          <button class="btn primary" @click="escalateSubmit">确认升级</button>
        </template>
        <template v-else-if="m.kind === 'handle'">
          <button class="btn" @click="close">取消</button>
          <button class="btn primary" @click="handleSubmit">提交核销</button>
        </template>
        <template v-else-if="m.kind === 'panel'">
          <button class="btn ghost" @click="resetDemo">恢复演示</button>
          <button class="btn" @click="close">取消</button>
          <button class="btn primary" @click="savePanel">应用并重新载入</button>
        </template>
        <template v-else>
          <button class="btn" @click="close">取消</button>
          <button class="btn primary" @click="userSave">提交</button>
        </template>
      </div>
    </div>
  </div>
</template>

<script>
import KvBlock from './KvBlock.vue'

export default {
  components: { KvBlock },  data() { return { S, testBusy: false }; },
  computed: { m() { return S.modal; }, d() { return S.modal.data || {}; } },
  methods: {
    close() { closeModal(); },
    onFile(e) {
      const f = e.target.files && e.target.files[0];
      if (!f) return;
      if (f.size > 6000000) { toast('图片过大', true); return; }
      const rd = new FileReader();
      rd.onload = () => { this.d.photo = String(rd.result); this.d.name = f.name; };
      rd.onerror = () => toast('读取图片失败', true);
      rd.readAsDataURL(f);
    },
    async fillSubmit() {
      const v = Number(this.d.v) / 100;
      try {
        await API.post('/stations/' + encodeURIComponent(this.m.id) + '/fill', { fill_ratio: v, note: this.d.note || undefined });
        closeModal(); toast('已校准 ' + this.m.id + ' 满溢度 ' + pct(v)); reloadAll();
      } catch (e) { toast(apiErrorText(e), true); }
    },
    async escalateSubmit() {
      try {
        await API.post('/cases/' + encodeURIComponent(this.m.id) + '/escalate', this.d.reason ? { reason: this.d.reason } : {});
        closeModal(); toast('已升级：' + this.m.id);
        const i = CASES.all.findIndex(c => c.id === this.m.id);
        if (i >= 0) CASES.all[i].status = 'escalated';
        if (CASES.selected === this.m.id) CASES.detail = null;
      } catch (e) { toast(apiErrorText(e), true); }
    },
    async handleRead() { return this.d.photo; },
    async handleFile(e) { this.onFile(e); },
    async handleCheck() { if (!this.d.photo) { toast('请先选择处置照片', true); return false; } return true; },
    async handleSubmit() {
      if (!this.d.photo) { toast('请先选择处置照片', true); return; }
      try {
        const r = await API.post('/cases/' + encodeURIComponent(this.m.id) + '/handle', {
          photo_base64: this.d.photo, note: this.d.note || undefined, operator: (S.me && S.me.email) || ''
        });
        closeModal();
        toast((r.passed ? '核销通过 ' : '未通过复检 ') + dec(r.score) + ' · 工单转' + (STATUS[(r.case && r.case.status)] || (r.case && r.case.status) || '—'), !r.passed);
        const ev = new CustomEvent('cases-refresh', { detail: this.m.id });
        window.dispatchEvent(ev);
      } catch (e) { toast(apiErrorText(e), true); }
    },
    setMode(m) { this.m.data.mode = m; S.mode = m; },
    async testHealth() {
      const base = this.d.base || '';
      if (!base) { this.d.test = '请先填写 Base URL'; return; }
      this.d.test = '请求中…'; this.testBusy = true;
      const wasM = API.mode, wasB = API.base;
      API.mode = 'live'; API.base = base;
      try {
        const h = await API.get('/health');
        this.d.test = 'OK · ' + (h.status || '');
      } catch (e) { this.d.test = '失败：' + apiErrorText(e); }
      API.mode = wasM; API.base = wasB;
      this.testBusy = false;
    },
    resetDemo() {
      store.del('ht.mode'); store.del('ht.base');
      S.mode = 'demo'; S.base = ''; API.mode = 'demo'; API.base = '';
      closeModal(); reloadAll(); probe(); toast('已恢复演示模式');
    },
    async savePanel() {
      const mode = this.d.mode, base = (this.d.base || '').trim();
      if (mode === 'live' && !base) { toast('live 模式需要填写 Base URL', true); return; }
      S.base = base; store.set('ht.mode', mode);
      if (base) store.set('ht.base', base);
      API.mode = mode; API.base = mode === 'live' ? base : '';
      closeModal();
      if (mode === 'live') { await doLogout(); toast('已切换为连接接口，请使用真实账号登录'); }
      else { reloadAll(); probe(); toast('已切换为演示数据'); }
    },
    toggleStation(sid) {
      const i = this.d.checked.indexOf(sid);
      if (i >= 0) this.d.checked.splice(i, 1); else this.d.checked.push(sid);
    },
    async userSave() {
      const checked = this.d.checked;
      closeModal();
      toast('演示模式不落库');
    },
    meRows() {
      const me = S.me || {};
      return [
        ['账号', esc(me.email || '—'), 'mono'],
        ['角色', esc(me.role_name || ROLE[me.role] || '—'), 'mono'],
        ['社区', esc(me.community || '—'), 'mono'],
        ['可见站点', esc((me.station_ids || []).join(' / ') || '—'), 'mono'],
        ['鉴权', API.token ? 'Bearer 已就绪' : '未持有 token', 'mono']
      ];
    }
  },
  

}
</script>
