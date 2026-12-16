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
- lexical 模式將搜尋文字去除頭尾空白後，依標題或 ID 精確比對、`keywords` 精確比對、標題與摘要的 pg_trgm 詞相似度排序。同分時先看標題相似度，再依服務、實體種類與 ID 排序。撰寫快照時，將「理賠」「進度」等兩字詞與「改地址」等口語同義詞放入 `keywords`。
- 命中回傳 `complete`，每筆摘要包括 `SnapshotRef`、實體種類、ID、標題、摘要與必要角色標記。無匹配或無授權一律回 `no_version` 與空清單。預設最多回傳 20 筆。

預設 hybrid 以 RRF 合併向量與字面排序，semantic 取向量候選。兩者都優先顯示完全相符的標題或 ID。詳見[模式與降級](consumer-migration.md)。

以搜尋命中作為關聯查詢起點時，用命中的實體 ID、種類和 `snapshot.commit` 固定版本。需要重播事發時間時，先解析部署，再把解析出的 commit 帶入搜尋。[Bloodhound 與 Charlotte 遷移指南](consumer-migration.md)

以 `uv run --locked pytest -vs tests/test_search.py` 重播 DR-A8、A13～A15。
離線品質評估需設定測試資料庫與 [embed 環境變數](cli.md#匯入後補算向量)，再執行
`DOGSTACK_EVAL_REAL=1 uv run --locked pytest -vs tests/test_search.py -k dr_a13`。
預設假供應方只驗證契約。真實模型須另確認 Top-1 ≥ 85%、Top-5 ≥ 95%，且 A8 無退步。
