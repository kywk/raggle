# Dogstack MCP

每個伺服器實例使用一組 `DOGSTACK_DSN`、`DOGSTACK_CONSUMER` 和 `DOGSTACK_PURPOSE`。連線使用該消費系統的資料庫登入角色。用途須與 `dataset_reader.purpose` 一致。[資料庫角色設定](store.md#配置資料庫角色)

## Streamable HTTP

部署端設定專用 `DOGSTACK_MCP_BEARER`，並將同一密鑰配置為 Corgi Project 的 `mcp.token_env` 所指向的環境變數。啟動 `/mcp`，遠端連線由 HTTPS 反向代理接入。代理若保留對外 Host，使用 `--allow-host` 加入該 Host 值，必要時含連接埠。

```sh
uv run --locked dogstack-mcp --transport streamable-http --allow-host dogstack.example.invalid
```

Corgi 轉接器在每次 HTTP 請求帶上 `Authorization: Bearer …`。使用既有 MCP SDK 的 `initialize` 握手，Corgi 可由 `server/discover` 探測後回退至 `2025-11-25`。每次 `tools/call` 取 `params._meta["com.github.whippet.corgi/grant"]` 的 `user_id`、`project_id`、`workspace_id`、`task_id`、`expires_at`。期限使用含時區的 ISO 8601。Corgi 轉接器負責向 Gateway 消費單次授權，Dogstack 驗證轉接器身分後才接受該 metadata。[MCP 版本相容性](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)

Bearer 驗證失敗回 HTTP 401，稽核不採記未驗證的身分。授權缺漏、格式錯誤或過期回 MCP 工具錯誤，並寫入 `access_audit`。查詢時由 client library 重驗消費系統綁定、期限、用途、資料集與受眾，無法取得資源時回 `no_version`。

## stdio

本機 MCP client 啟動 `uv run --locked dogstack-mcp --transport stdio`，並透過子行程環境固定 `DOGSTACK_USER_ID`、`DOGSTACK_PROJECT`、`DOGSTACK_WORKSPACE`，可另設 `DOGSTACK_TASK_ID`。由本機程序啟動者管理讀者身分。Corgi 授權只在驗證過的 HTTP 連線使用。

## 工具

成功結果可由 `structuredContent` 讀取，欄位沿用 client library。`tools/list` 提供完整輸入 schema。

| 工具 | 主要參數 |
|---|---|
| `search` | `text`，選填 `mode`、`kind`、`service`、`commit`、`limit` |
| `find` | `kind`、`filters`，選填 `text`、`service`、`commit`、`limit` |
| `get` | `service`、`kind`、`entity_id` 或 `symbol`，選填 `commit` |
| `graph` | `service`、`kind`、`entity_id`，選填 `commit` 或 `versions`、`relation_kinds`、`direction`、`max_depth`、`field_path` |
| `resolve_deployment` | `environment`、`service`、含時區的 `at`，選填 `instance`、`artifact` |
| `export_catalog` | 使用伺服器設定的消費系統及用途 |

Bloodhound 先用 `search` 取得操作 ID 與 commit，再用 `get` 取證據並以 `graph` 追蹤使用端、呼叫端與欄位路徑。Charlotte 先用 `resolve_deployment` 取得事發版本。每筆候選提供部署區間、實例、產物、選填的發布標籤及快照中繼資料。再以 `get` 對該 commit 查出 `error_code` 或精確堆疊符號。[消費系統的 client library 改寫方式](consumer-migration.md)

`graph.versions` 接受以服務為鍵、commit 或 commit 陣列為值的物件，也接受 `resolve_deployment` 的 `candidates[].snapshot` 組成的陣列。請在選擇集中包含起點服務及所有要走訪的服務。結果在每條關聯的 `source.snapshot` 與 `target.snapshot` 標記端點版本。

## 重播查詢

以下是 `tools/call` 的 `params` 範例。HTTP 仍須由轉接器附上該次授權的 `_meta`。一般探索省略 `mode` 使用 `hybrid`，也可選 `semantic`。兩者共用伺服器端的 [embed 設定](cli.md#匯入後補算向量)。保留 `structuredContent.hits[].sources` 與降級標示 `structuredContent.degraded`。重播固定版本時改用下例。

```json
{"name":"search","arguments":{"text":"理賠","kind":"operation","service":"demo-claims-api","commit":"2222222222222222222222222222222222222222","mode":"lexical"}}
```

`find` 直接傳入物件。非法鍵會回工具錯誤，請依[白名單](consumer-migration.md#結構化條件)修正條件。

```json
{"name":"find","arguments":{"kind":"operation","service":"demo-claims-api","filters":{"effect":"read","response_path":"items[].claimId"}}}
```

對照[合成重播](search.md#合成重播)，DR-A17 從上游操作以 `direction="incoming"`、`relation_kinds=["call","uses"]`、`max_depth=8` 走訪，核對每跳證據、`coverage_gaps` 與 `paths[].stop_reason`。DR-A18 從 `schema_field` 以 `direction="outgoing"`、`relation_kinds=["supplies"]` 查供給，再以相同授權呼叫 `export_catalog` 比對確認前後的操作。
