# 混合檢索與結構化查詢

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

## 選擇檢索模式

省略 `mode` 即用 `hybrid`，以 RRF 合併向量與字面排名。`semantic` 取向量候選，兩種模式都優先顯示完全相符的標題或 ID。每筆 `hits[].sources` 列出命中來源（`lexical`、`semantic` 或兩者）。

查詢端與補算端須使用[同一模型與維度](cli.md#匯入後補算向量)。供應方離線或所選快照沒有可用向量時，兩種模式都回退至字面搜尋。有命中時，結果頂層的 `degraded` 為 `lexical_only`。無命中仍回 `no_version`。主動指定 `mode="lexical"` 不呼叫向量供應方，也不標示降級。

以搜尋命中作為關聯查詢起點時，用命中的實體 ID、種類和 `snapshot.commit` 固定版本。需要重播事發時間時，先解析部署，再把解析出的 commit 帶入搜尋。[Bloodhound 與 Charlotte 遷移指南](consumer-migration.md)

## 依回應欄位找操作

```python
from dogstack.search import find

result = find(
    connection, reader, service="demo-claims-api", kind="operation",
    filters={"effect": "read", "response_path": "items[].claimId"},
)
```

所有條件都要符合。路徑使用快照中的原字串，`$.items[*].claimId` 不會匹配。傳入 `jsonpath` 等[白名單](consumer-migration.md#結構化條件)以外的鍵會被拒絕。可加 `text` 縮小字面範圍。

## 合成重播

依[驗收準備](../../.agent-rules/verification.md#準備)設定測試資料庫，在 repo 根目錄執行。確認各情境都有收集並通過，略過或未收集不能算通過。

```sh
uv run --locked pytest -vs tests/test_search.py
uv run --locked pytest -v -k dr_a17
uv run --locked pytest -v tests/test_graph.py::test_dr_a18_supplies
```

| 情境 | 核對結果 |
|---|---|
| DR-A13 | 首組為換句話說題組，Top-1 ≥ 85%、Top-5 ≥ 95%。後兩組比較 A8，hybrid 的 Top-1 不低於 lexical。 |
| DR-A14 | 離線與未補算時保留字面命中及降級標示，向量查詢也看不到其他受眾的實體。 |
| DR-A15 | 對相同快照換模型補算，各模型均能檢索，快照參照與 digest 不變。 |
| DR-A16 | 上例只命中「查詢案件清單」，非法鍵遭拒。 |
| DR-A17 | 需先整合 DR-19 的三層服務與測試。從上游反查服務 A 的兩個操作、服務 C 的操作與前端功能，逐跳核對快照及證據，動態網址須列入缺口與停止理由。 |
| DR-A18 | 從欄位查出宣告及推斷兩條供給邊，確認前後比對目錄包。詳見 [CLI 走訪](cli.md#追蹤呼叫與參數供給)。 |

DR-A13 預設使用假供應方，只驗證契約。真實模型品質另在離線環境設定 [embed 環境變數](cli.md#匯入後補算向量)，執行
`DOGSTACK_EVAL_REAL=1 uv run --locked pytest -vs tests/test_search.py -k dr_a13`，記錄模型版本與上述三組成績。
