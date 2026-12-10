<script setup lang="ts">
definePageMeta({
  assistant: {
    title: "理賠進度",
    summary: "查看已送件案件的進度。",
    keywords: ["理賠", "案件"],
    audiences: ["policyholder"],
    kind: "navigate",
  },
})

const claims = await queryDemo("/api/claims/search", { body: {} })
const next = () => queryDemo("/api/claims/search?page=2")
const nearby = () => queryDemo("/api/claimstore", { method: "get" })
const check = () => queryDemo("/api/local/health", { method: "GET" })
</script>

<template>
  <main>{{ claims }}</main>
</template>
