<script setup lang="ts">
import ClaimBadge from "~/components/ClaimBadge.vue"
import { useClaims as loadClaims } from "../composables/useClaims"

definePageMeta({
  assistant: {
    title: "合成案件一覽",
    summary: "呈現合成案件的列表、詳情與統計。",
    audiences: ["staff"],
    kind: "navigate",
  },
})

const { list, save } = loadClaims()
const detail = await useClaimDetail()
const counters = await useCaseCounters()
</script>

<template>
  <main>
    <ClaimBadge />
    <p>{{ list }} {{ detail }} {{ counters }}</p>
    <button type="button" @click="save">儲存案件</button>
  </main>
</template>
