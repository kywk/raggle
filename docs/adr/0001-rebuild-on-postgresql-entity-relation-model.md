# 砍掉重練：以 PostgreSQL 上的統一實體＋關聯模型取代 snapshot-v1

snapshot-v1 只描述「誰呼叫哪個操作、讀了哪個欄位」，沒有**功能**、語意描述、讀寫效果、型別、錯誤碼，也只能完全比對，無法同時滿足保戶智能客服、Charlotte 與 Bloodhound。專案仍在起步，決定不做遷移與向下相容：改為單一實體＋關聯模型（服務、快照、功能、操作、schema/欄位、符號、錯誤碼、部署紀錄），每個實體帶可搜尋文字欄位，儲存在 PostgreSQL（pg_trgm 檢索、預留 pgvector），schema 以 Flyway SQL migration 管理，直接以上線規格開發。語言維持 Python 3.12（psycopg3、MCP SDK），以便三個 Python 消費系統直接使用 client library。

## Considered Options

- 保留 SQLite、只放寬標準庫限制：最易本機重建，但無法作為多系統共用的上線服務，也沒有 Row-Level Security。
- 改用 Go 與 Corgi 同語言：運維一致，但三個消費系統皆為 Python；運維面以 Flyway 對齊已足夠。
- snapshot-v2 只加選填欄位保相容：會把 v1 的侷限帶進新模型，累積技術債。

## Consequences

- Bloodhound 的 Java extractor 與 Charlotte 的 `DogstackResolver` 必須在同一計畫內改寫，不留破損狀態；Charlotte 的錯誤碼定位改由本庫提供，取代其自有 `Locator`。
