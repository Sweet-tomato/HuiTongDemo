<template>
<span class="lvl" :data-l="l || 'P2'">{{ l || '—' }}</span>
</template>

<script>
export default {
 props: ['l'],  
}
</script>
