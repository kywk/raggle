# 以 PostgreSQL 多樣態查詢同一份知識：混合檢索、結構化查詢與關聯圖；向量以模型分表、與快照解耦

v1 的檢索只有 pg_trgm 與人工 `keywords` 同義詞，「語意」完全依賴維護者預先想到的說法。保戶、業務員與內部人員三種智能客服的口語提問（例如「我搬家了要通知你們」對到「變更地址」）沒有共同字面，同義詞無法隨受眾與實體數量規模化。同時，副作用分析需要沿跨服務呼叫鏈多跳追蹤，智能客服的查詢規劃需要知道「哪個操作的回應能供給另一個操作的參數」。

決定同一份實體＋關聯資料以 PostgreSQL 的多種查詢方式提供，全部經 client library 這個唯一查詢實作：

1. **混合檢索**（`search`，預設 `hybrid`）：pgvector 向量相似度與 pg_trgm／`keywords` 字面比對各取候選，在 SQL 內以 Reciprocal Rank Fusion 合併；標題或 ID 完全相符者置頂。可指定 `lexical` 或 `semantic`。
2. **結構化查詢**（`find`）：依實體種類開放白名單屬性條件（例如操作的 method、effect、參數名稱、回應欄位路徑），轉為 JSONB 包含查詢並使用 GIN 索引；不接受呼叫端傳入 jsonpath 或 SQL。
3. **關聯圖**（`graph`）：維持 recursive CTE，新增 `supplies` 關聯（回應欄位 → 操作參數），並要求後端擷取器產出跨服務 `call` 與 `implements`。

向量存放在獨立的 `entity_embedding` 資料表，以「實體＋模型」為鍵，記錄模型名稱、維度與被嵌入文字的內容雜湊；每個模型建一個 HNSW 部分索引。向量在匯入後由 `dogstack embed` 補算，不寫進快照 JSON，也不參與快照 digest。embedding 供應方只綁定 OpenAI-compatible `/embeddings` 介面加上模型與維度設定；供應方不可用或快照尚未補算時，檢索降級為字面結果並標示 `degraded`，不失敗。

向量檢索必須在 RLS 下仍有正確召回，因此要求 pgvector ≥ 0.8 並啟用 iterative index scan，避免 HNSW 候選被 RLS 過濾後數量不足。

## Considered Options

- **維持字面檢索，只擴充同義詞**：成本最低，但同義詞由人工猜測，無法涵蓋換句話說，也無法隨三個受眾規模化。
- **向量直接存在 `entity.embedding` 欄位**：HNSW 需要固定維度，換模型等於改寫不可變的實體列，並與快照 digest 糾纏。
- **embedding 由擷取器寫進快照**：快照會綁定特定模型，換模型需重新擷取所有歷史 commit。
- **獨立向量資料庫（Qdrant、Milvus 等）**：多一套儲存，RLS 與五層存取控管無法延伸過去，等於第二套權限系統。
- **pg_graphql 或 PostGraphile 直連資料庫提供 GraphQL**：RLS 仍生效，但繞過 L1（Corgi 授權綁定身分）、L4（即時重驗）與稽核紀錄，違反 ADR 0002。若日後有消費系統需要 GraphQL，只能以建立在 client library 之上的轉接層提供，與 MCP 同級。
- **Apache AGE（openCypher）做關聯圖**：多一套擴充與查詢語言，與 RLS 的配合未經驗證；現有 recursive CTE 已涵蓋多跳、循環停止與版本選擇集。
- **全文檢索使用 zhparser／pg_jieba 斷詞**：需額外擴充與詞典維護；pg_trgm 對中文已足夠，語意部分由向量補足。

## Consequences

- 規格 Out of Scope 移除「啟用 embeddings 與向量檢索」；V4 預留的無維度 `entity.embedding` 欄位由新 migration 移除。
- CI 匯入後多一步 `dogstack embed`；正式部署需提供 embedding 端點與 pgvector ≥ 0.8。
- 檢索品質驗收新增換句話說題組；測試以決定性的假供應方驗證契約，以真實模型的離線評估驗證品質。
- Bloodhound 與 Charlotte 的 `search` 呼叫預設行為改變（hybrid），需要可重播的精確比對時明確指定 `lexical`。
