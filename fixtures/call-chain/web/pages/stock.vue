<script setup lang="ts">
definePageMeta({
  assistant: { title: "庫存看板", summary: "查看庫存和預估用量", audiences: ["staff"], kind: "navigate" },
})
const report = await loadDashboard("/dashboard")
</script>

<template><main>{{ report }}</main></template>
