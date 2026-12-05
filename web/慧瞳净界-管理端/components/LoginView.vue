<template>
  <div class="login">
    <aside class="login-aside">
      <div class="login-scope" aria-hidden="true"></div>
      <brand-mark lg name="慧瞳净界" sub="HUITONG · CLEAR-VIEW CONSOLE"></brand-mark>
      <div class="login-statement">
        <p class="eyebrow">社区清运 · 视觉监管平台</p>
        <h1>看得见的清运<br>管得住的现场</h1>
        <p class="login-lede">相机识别满溢与违规投放，按角色派单，照片回传自动核销。</p>
      </div>
      <div class="login-meta">
        <div><span>事件类型</span><b>6</b></div>
        <div><span>闭环状态</span><b>9</b></div>
        <div><span>角色</span><b>4</b></div>
        <div><span>推送 SLA</span><b>3–5s</b></div>
      </div>
    </aside>
    <main class="login-main">
      <form class="login-form" @submit.prevent="submit" novalidate>
        <div class="login-form-head"><p class="eyebrow">ADMIN CONSOLE</p><h2>登录管理端</h2></div>
        <div class="seg" role="group" aria-label="数据来源">
          <button type="button" :aria-pressed="mode === 'demo'" @click="setMode('demo')">演示数据</button>
          <button type="button" :aria-pressed="mode === 'live'" @click="setMode('live')">连接接口</button>
        </div>
        <label class="field" v-show="mode === 'live'"><span>接口地址 Base URL</span>
          <input v-model="base" type="url" autocomplete="off" placeholder="https://<部署域名>/api/v1"></label>
        <label class="field"><span>账号</span><input v-model="user" type="text" autocomplete="username" placeholder="name@demo.local"></label>
        <label class="field"><span>密码</span><input v-model="pass" type="password" autocomplete="current-password" :placeholder="mode === 'demo' ? 'Property@123' : '••••••••'"></label>
        <p class="form-error" v-if="err">{{ err }}</p>
        <button class="btn primary wide" type="submit" :aria-busy="busy">进入管理端</button>
        <div class="demo-accounts" v-show="mode === 'demo'">
          <p class="micro">演示账号</p>
          <div class="acct-list">
            <button v-for="a in accts" :key="a[0]" type="button" class="acct" @click="fill(a[0], a[1])">
              <b>{{ a[2] }}</b><span>{{ a[0] }}</span></button>
          </div>
        </div>
      </form>
    </main>
  </div>
</template>

<script>
import BrandMark from './BrandMark.vue'

export default {
  components: { BrandMark },  data() {
    return {
      mode: S.mode, user: S.mode === 'demo' ? 'property@demo.local' : '', pass: '',
      base: S.base, err: '', busy: false,
      accts: DEMO_ACCTS
    };
  },
  methods: {
    setMode(m) { this.mode = m; S.mode = m; if (m === 'live') { this.user = ''; this.pass = ''; } },
    fill(u, p) { this.user = u; this.pass = p; this.err = ''; },
    async submit() {
      this.err = '';
      if (!this.user || !this.pass) { this.err = '请填写账号与密码'; return; }
      if (this.mode === 'live' && !this.base.trim()) { this.err = '请填写 Base URL'; return; }
      this.busy = true;
      API.mode = this.mode;
      API.base = this.mode === 'live' ? this.base.trim() : '';
      store.set('ht.mode', this.mode);
      if (this.mode === 'live') store.set('ht.base', this.base.trim());
      try {
        const tok = await API.post('/auth/jwt/login', 'username=' + encodeURIComponent(this.user) + '&password=' + encodeURIComponent(this.pass));
        API.token = tok.access_token;
        if (this.mode === 'live') store.set('ht.token', API.token, true);
        const me = await API.get('/auth/me');
        S.me = me; S.mode = this.mode; S.base = this.base.trim();
        store.set('ht.user', this.user, true);
        probe();
        if (!location.hash) location.hash = '#/overview';
        applyHash();
      } catch (e) {
        this.err = apiErrorText(e);
      }
      this.busy = false;
    }
  },
  

}
</script>
