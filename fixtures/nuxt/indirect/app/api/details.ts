import useClaimDetail from "~/composables/use-claim-detail"
import { fetchDeepDetail } from "./detail/deep"

export function claimDetail(refresh = false) {
  if (refresh) return useClaimDetail()
  return queryDemo("/api/claims/detail", { method: "GET" })
}

export const deepClaimDetail = () => fetchDeepDetail()
