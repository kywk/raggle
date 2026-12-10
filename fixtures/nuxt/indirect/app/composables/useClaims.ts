import { listClaims, loadRuntimeClaim, saveClaim } from "@/api/claims"

export function useClaims() {
  return { list: listClaims(), save: saveClaim, extra: loadRuntimeClaim() }
}
