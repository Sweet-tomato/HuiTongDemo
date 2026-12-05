<template>
<div class="notice" role="status" v-if="demo"><b>演示数据</b><button class="btn small" @click="$root.openPanel()">连接接口</button></div>
</template>

<script>
export default {
  computed: { demo() { return S.mode === 'demo'; } }

}
</script>
