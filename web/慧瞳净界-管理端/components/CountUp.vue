<template>
<span class="cu">{{ out }}</span>
</template>

<script>
export default {
  props: { value: { type: Number, default: 0 }, fmt: { type: Function, default: null } },
  data() { return { disp: 0, inited: false }; },
  watch: {
    value: { handler(nv) { if (!this.inited) { this.inited = true; this.disp = nv; return; } tweenNum(this, 'disp', this.disp, nv, 650); }, immediate: true }
  },
  computed: { out() { return this.fmt ? this.fmt(this.disp) : num(Math.round(this.disp)); } },
  

}
</script>
