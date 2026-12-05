<template>
<span class="state" :data-tone="TONE[status] || 'muted'"><i></i>{{ STATUS[status] || status || '—' }}</span>
</template>

<script>
export default {
 props: ['status'],  
}
</script>
