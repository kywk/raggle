# 通用分析流程：先確定性擷取、AI 只補缺並寫入經 MR 審核的覆蓋檔；欄位標示來源，AI 提案的權限欄位不生效

知識庫要涵蓋多個前端與後端服務的功能、操作、網址、專案內與跨專案呼叫圖，並在各服務 CI 中持續更新。單靠框架擷取器，描述與同義詞品質取決於維護者是否填寫；單靠 AI，同一個 commit 每次可能產出不同結果，推測出的呼叫邊也無法重現，副作用分析會把「AI 沒看到」誤當成「沒有影響」，AI 推測的受眾更會直接造成擴權（違反 ADR 0002）。

決定 Dogstack 提供通用分析腳本 `dogstack analyze`，分成兩段：

1. **確定性擷取**（CI 執行）：框架擷取器（功能、操作、欄位、`uses`、`call`、宣告的 `supplies`）加上可替換的呼叫圖供應者（符號、`invokes`、`imports`、`implements`），再合併服務 repo 內已審核的覆蓋檔 `.dogstack/metadata.yaml`。同一 commit 永遠產出同一份快照。
2. **AI 補缺**（`analyze --enrich`，維護者本機或指定 job）：只為缺漏的描述、同義詞與權限欄位產生提案，寫進覆蓋檔、附依據證據，經 MR 審核後才轉為 `reviewed`。

每個欄位標示來源 `extracted | declared | ai_proposed | reviewed`，優先序 `declared` > `reviewed` > `extracted` > `ai_proposed`。描述類的 AI 提案立即可檢索；權限類（受眾、讀寫效果、必要角色、參數供給）的 AI 提案在審核前視同未填。沒有擷取器的框架才以 AI 全面分析，每筆都必須附檔案與行號。

呼叫圖供應者的第一個實作讀取 CodeGraph 索引，在 CI 的拋棄式 checkout 內建立，不寫回服務 repo；介面可替換為 tree-sitter 或其他工具。符號層級資料量大，只保留於預覽、最新正式與被部署紀錄引用的快照，其餘以 `prune` 清除並標示，查詢回傳 `partial_coverage` 而非誤報無關聯。

## Considered Options

- **全部交給 AI 分析並直接寫入資料庫**：接入最快，但結果不可重現、權限欄位無審核、CI 依賴模型可用性與成本。
- **只用框架擷取器，不用 AI**：完全可重現，但描述與同義詞要人工補，三種受眾的口語檢索品質無法提升。
- **AI 在 CI 中執行但只寫描述欄位**：仍不可重現；同一 commit 在不同時間匯入會產生不同快照，與「同識別異內容拒絕」衝突。
- **自建 tree-sitter 呼叫圖**：不依賴第三方工具，但要為每種語言維護解析規則；先以轉接層使用現成工具，保留替換空間。
- **符號層級永久保留**：不可變快照 × 每個 commit × 全部符號，儲存量隨時間線性成長，而歷史符號層級查詢幾乎只發生在被部署過的版本。

## Consequences

- 快照格式升為 `schema_version: 3`（欄位來源、`invokes`、`imports`、symbol 屬性），v2 不再接受。
- 服務 repo 多一個受審核的 `.dogstack/metadata.yaml`；AI 提案以 MR diff 呈現。
- RLS policy 與目錄包匯出器改以「生效值」判斷受眾與效果，`ai_proposed` 的權限欄位一律不生效。
- CodeGraph 的授權與 CI 可安裝性須由部署端確認；供應者不可用時快照仍可產出並標示無符號層級。
- 一般 CI 不呼叫任何 AI；`--enrich` 的模型與成本由執行者負責。
