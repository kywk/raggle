import * as details from "../api/details"

export default function useClaimDetail() {
  return Promise.all([details.claimDetail(), details.deepClaimDetail()])
}
