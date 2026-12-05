<template>
<dl class="kv"><template v-for="(r, i) in rows" :key="i">
    <dt>{{ r[0] }}</dt><dd :class="{ mono: r[2] === 'mono' }" v-html="r[1]"></dd></template></dl>
</template>

<script>
export default {
  props: { rows: { type: Array, default: () => [] } },
  

}
</script>
