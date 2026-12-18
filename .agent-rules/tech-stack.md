# 技術選型

[主規範](../AGENTS.md)

選型依據見 [ADR 0001](../docs/adr/0001-rebuild-on-postgresql-entity-relation-model.md)。新增依賴前先確認本表；本表以外的執行期依賴需先記錄理由。

| 項目 | 選型 | 說明 |
|---|---|---|
| 語言 | Python 3.12+ | 三個消費系統皆為 Python，共用 client library |
| 資料庫 | PostgreSQL 16+ | `pg_trgm` 字面檢索；`pgvector` ≥ 0.8 向量檢索（`hybrid` 預設）；Row-Level Security 強制權限 |
| DB 驅動 | psycopg 3 | 連線一律使用非擁有者 role |
| Migration | Flyway（SQL migration） | 與 Corgi 相同；不使用 ORM 自動建表 |
| MCP | 官方 Python MCP SDK | Streamable HTTP（部署）與 stdio（本機） |
| CLI | 標準庫 `argparse` | CLI 只做 library 的薄封裝 |
| 快照驗證 | jsonschema | 直接執行 JSON Schema Draft 2020-12，另檢查跨欄位識別與參照 |
| 測試 | pytest＋拋棄式 PostgreSQL | 每個測試獨立資料庫，以 Flyway 建 schema；不 mock 資料庫 |
| Embedding | OpenAI-compatible `/embeddings` | 本庫只綁定介面與設定；本機使用 Ollama `bge-m3`（1024 維），測試用決定性假供應方 |
| 參考擷取器 | Nuxt：Node 20+；Spring：讀 OpenAPI JSON＋原始碼標註掃描 | 與核心分離；核心不依賴 Node 或 JDK |

不採用：SQLite（無 RLS、不適合多系統共用服務）、HTTP REST 查詢介面（v1 範圍外）。
