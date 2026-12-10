# 文字檢索

以消費系統自己的資料庫角色建立閒置連線，並從已驗證的呼叫身分建立 `ReaderIdentity`。每次 `search` 會重驗消費系統綁定、資料集與用途授權、受眾，並由 PostgreSQL RLS 複查。稽核紀錄包含此呼叫回傳的快照。[角色與身分設定](store.md)

```python
from dogstack.search import search

result = search(
    connection,
    reader,
    text="理賠進度",
    kind="feature",
    service="demo-policyholder-web",
    limit=5,
)
```

- `kind` 與 `service` 可省略。預設檢索授權範圍內各服務的最新正式快照。傳入 `commit` 可選取指定快照，包含具備授權的預覽快照。
- 搜尋文字去除頭尾空白後，依標題精確比對、`keywords` 精確比對、標題與摘要的 pg_trgm 詞相似度排序。同分時先看標題相似度，再依服務、實體種類與 ID 排序。撰寫快照時，將「理賠」「進度」等兩字詞與「改地址」等口語同義詞放入 `keywords`。
- 命中回傳 `complete`，每筆摘要包括 `SnapshotRef`、實體種類、ID、標題、摘要與必要角色標記。無匹配或無授權一律回 `no_version` 與空清單。預設最多回傳 20 筆。

資料庫執行 migration 前須可用 `pg_trgm` 與 `pgvector`。`entity.embedding` 與 `dogstack.embeddings.EmbeddingProvider` 為後續版本預留。

## 消費系統改寫

- Bloodhound 將快照檔直讀改為透過消費系統身分查詢。從文字定位操作時，用 `search(..., kind="operation", service=...)` 取得操作 ID 與快照，再以該 ID、種類、服務及 `snapshot.commit` 呼叫 `dogstack.read.read_entity`，以同一版本的實體進入影響分析。
- Charlotte 先用 `dogstack.deployment.resolve_deployment` 解析事發版本，取得唯一已就緒的快照後，把服務及 `snapshot.commit` 帶入查詢。從文字尋找候選時，可選 `kind="error_code"` 或 `kind="symbol"`，再把命中 ID 交給關聯查詢。遭遇多版並存時，使用實例或產物識別縮小版本範圍。
