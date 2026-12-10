<script setup lang="ts">
definePageMeta({
  assistant: {
    title: "理賠案件詳情",
    summary: "查看一筆合成案件。",
    keywords: ["進度"],
    audiences: ["staff"],
    required_roles: ["claims"],
    kind: "navigate",
  },
})

const route = useRoute()
const detail = await queryDemo(`/api/claims/${route.params.claimId}`, { method: "get" })
const runtimePath = useRuntimeConfig().public.demoPath
const extra = () => queryDemo(runtimePath)
const runtimeMethod = useRuntimeConfig().public.demoMethod
const status = () => queryDemo("/api/claims/status", { method: runtimeMethod })
const unmapped = () => queryDemo("/outside/claims")
</script>

<template>
  <main>{{ detail }}</main>
</template>
