<script setup lang="ts">
const status = await queryDemo("/api/claims/badge", { method: "GET" })
</script>

<template>
  <span>{{ status }}</span>
</template>
