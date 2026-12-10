export const listClaims = () => queryDemo("/api/claims/list", { method: "GET" })

export function saveClaim() {
  return changeDemo("/api/claims/list", { method: "PATCH" })
}

export function loadRuntimeClaim() {
  const path = useRuntimeConfig().public.demoPath
  return queryDemo(path)
}

export const unrelatedClaim = () => queryDemo("/api/claims/unrelated")
