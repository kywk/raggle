<script setup lang="ts">
definePageMeta({
  path: "/claims/:claimId/note",
  assistant: {
    title: "新增案件備註",
    summary: "前往填寫備註的交易入口。",
    audiences: ["policyholder"],
    kind: "transactional_entry",
  },
})

const route = useRoute()
const save = () => changeDemo(`/api/claims/${route.params.claimId}/note`, { method: "PATCH" })
const updateStatus = () => changeDemo("/api/local/health", { method: "GET" })
</script>

<template>
  <button type="button" @click="save">儲存備註</button>
</template>
