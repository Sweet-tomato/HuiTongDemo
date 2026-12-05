<template>
<span class="brand" :class="{ 'brand-lg': lg }">
    <span class="mark" aria-hidden="true"><svg viewBox="0 0 40 40" fill="none">
      <rect x="1.5" y="1.5" width="37" height="37" stroke="currentColor" stroke-width="1"/>
      <path d="M20 8.5c5.4 4.2 8.4 8 8.4 12.4 0 5-3.7 8.6-8.4 8.6s-8.4-3.6-8.4-8.6C11.6 16.5 14.6 12.7 20 8.5Z" stroke="currentColor" stroke-width="1.2"/>
      <circle cx="20" cy="21.4" r="2.6" fill="currentColor"/></svg></span>
    <span class="brand-text"><b>{{ name }}</b><em>{{ sub }}</em></span></span>
</template>

<script>
export default {
  props: { lg: Boolean, name: String, sub: String },
  

}
</script>
