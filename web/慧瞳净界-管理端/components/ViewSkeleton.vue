<template>
<div>
    <div style="display:flex;justify-content:space-between;align-items:flex-end;margin-bottom:26px">
      <div style="flex:1;max-width:420px"><div class="skl line" style="width:90px"></div><div class="skl line" style="width:220px;height:26px"></div></div>
      <div class="skl line" style="width:180px;height:30px"></div>
    </div>
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:0;border:1px solid var(--line);border-radius:3px;margin-bottom:24px">
      <div v-for="i in 4" :key="i" class="skl kpi" style="border-right:1px solid var(--line)"></div>
    </div>
    <div style="display:grid;grid-template-columns:1.6fr 1fr;gap:24px">
      <div class="skl card"></div><div class="skl card"></div>
    </div>
  </div>
</template>

<script>
export default {
  props: { kind: { type: String, default: 'page' } },
  

}
</script>
