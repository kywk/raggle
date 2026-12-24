# Raggle CLI

在專案根目錄執行 `uv sync --locked`，再以 `uv run --locked raggle --help` 查看子命令。已安裝套件的 Python 環境也可執行 `python -m raggle`。

## 連線與讀者身分

由部署端設定 `RAGGLE_DSN`。也可在子命令前傳入 `--dsn`。查詢使用所屬消費系統的資料庫登入角色。匯入與正式化使用已登記給該服務的 CI 登入角色。[資料庫角色設定](store.md#配置資料庫角色)

| 查詢參數 | 環境變數 | 內容 |
|---|---|---|
| `--consumer` | `RAGGLE_CONSUMER` | 消費系統 |
| `--purpose` | `RAGGLE_PURPOSE` | 已獲資料集授權的用途 |
| `--user-id` | `RAGGLE_USER_ID` | 讀者識別 |
| `--project` | `RAGGLE_PROJECT` | Corgi Project |
| `--workspace` | `RAGGLE_WORKSPACE` | Corgi Workspace |
| `--task-id` | `RAGGLE_TASK_ID` | 選填的稽核任務識別 |
| `--expires-at` | `RAGGLE_EXPIRES_AT` | 選填的授權期限，使用含時區的 ISO 8601 |

命令列值優先。每次查詢由 client library 重驗權限並寫入稽核。stdout 輸出一筆 JSON，查詢狀態照原值呈現，包含資源無法取得時的 `no_version`。執行錯誤以 JSON 寫入 stderr 並傳回結束碼 1。參數解析錯誤以 argparse 用法訊息回報，結束碼為 2。

## 匯入及正式化

以合成後端快照為例。服務與資料集須已登記。

```sh
uv run --locked raggle import fixtures/demo-claims-api.snapshot.json
uv run --locked raggle promote --service demo-claims-api \
  --commit 2222222222222222222222222222222222222222
```

`import` 建立預覽快照，重送相同內容會取得相同參照。兩個命令成功皆回傳 `{"status":"complete","snapshot":…}`。快照無法取得時，`promote` 回傳 `{"status":"no_version","snapshot":null}`。

## 查詢

以下範例假設讀者身分已設定，且已取得合成資料集的讀取授權。版本預設使用最新正式快照，也可用 `--commit` 指定已知版本。

```sh
uv run --locked raggle search 理賠 --kind operation --service demo-claims-api
uv run --locked raggle get --service demo-claims-api --kind operation \
  --id 'demo-claims-api:POST /demo/claims/search'
```

`search` 預設為 `--mode hybrid`，也可選 `semantic`。檢查 `hits[].sources` 與頂層 `degraded`。需重播時固定服務與 commit，指定 `lexical`。已知回應欄位時可用 `find`，以 JSON 物件傳入[白名單條件](consumer-migration.md#結構化條件)。

```sh
uv run --locked raggle search 理賠 --mode lexical --kind operation \
  --service demo-claims-api --commit 2222222222222222222222222222222222222222
uv run --locked raggle find --service demo-claims-api --kind operation \
  --filters '{"effect":"read","response_path":"items[].claimId"}'
```

Bloodhound 可用 `get` 取得操作及證據，再走訪使用這項操作的功能與呼叫端。追蹤欄位時加上 `--field-path`，並讀取 `paths[].stop_reason` 及 `coverage_gaps`。[Bloodhound 的 client library 改寫方式](store.md#bloodhound)

```sh
uv run --locked raggle graph --service demo-claims-api --kind operation \
  --id 'demo-claims-api:POST /demo/claims/search' --direction incoming \
  --relation-kind uses --relation-kind call --max-depth 2
```

要重播指定版本，用 `--versions` 傳入 JSON 對照，例如下列兩個合成快照。同一服務有並存版本時，可將該服務的值寫成 commit 陣列。也可傳入 `resolve-deployment` 輸出中 `candidates[].snapshot` 組成的 JSON 陣列。

```sh
uv run --locked raggle graph --service demo-claims-api --kind operation \
  --id 'demo-claims-api:POST /demo/claims/search' --direction incoming \
  --versions '{"demo-claims-api":"2222222222222222222222222222222222222222","demo-policyholder-web":"1111111111111111111111111111111111111111"}'
```

Charlotte 可用 `resolve-deployment` 解析事發版本。每筆候選帶有部署區間、實例、產物、選填的發布標籤及快照中繼資料。多個版本並存時，使用選填的 `--instance` 或 `--artifact` 縮小候選範圍。取得 commit 後，用 `get --kind symbol --symbol <堆疊符號> --commit <commit>` 查詢證據，由 client library 的 `locate_error` 處理錯誤碼定位。[Charlotte 的 client library 改寫方式](consumer-migration.md#charlotte)

```sh
uv run --locked raggle resolve-deployment --environment demo-stage \
  --service demo-claims-api --at 2025-01-01T08:00:00+08:00
```

## 追蹤呼叫與參數供給

DR-A17 使用三層服務的上游識別與完整版本對照，沿入向 `call`、`uses` 反查。DR-A18 使用測試建立的合成欄位 `search-id`，沿出向 `supplies` 查目標操作。兩組資料由各自的[情境測試](search.md#合成重播)建立，單獨匯入前述 API 快照不含這些關聯。

```sh
uv run --locked raggle graph --service "$UPSTREAM_SERVICE" --kind operation \
  --id "$UPSTREAM_ID" --versions "$VERSIONS_JSON" --direction incoming \
  --relation-kind call --relation-kind uses --max-depth 8
uv run --locked raggle graph --service demo-claims-api --kind schema_field \
  --id search-id --direction outgoing --relation-kind supplies
uv run --locked raggle export-catalog
```

每跳查看 `paths[].relations[]` 的 `source.snapshot`、`target.snapshot` 和 `evidence`。供給證據的 `method` 可為 `declared` 或 `inferred`。以同一消費系統匯出目錄包，確認只有宣告或已確認的供給可用於 `user_select:`。

## 清除舊版符號

符號層級占快照的大部分空間。`prune` 清除已被取代的正式快照的符號與其關聯、證據。預覽快照、各服務最新正式快照及部署紀錄引用過的 commit 會保留。功能、操作、欄位及其關聯不受影響。

```sh
uv run --locked raggle prune --dry-run
uv run --locked raggle prune --service demo-claims-api
```

須以資料表擁有者的連線執行，服務 CI 與讀者身分會回 `permission_denied`。先用 `--dry-run` 核對清單，清除後無法復原，重送同一份快照也不會補回。每個快照各用一個交易，期間會短暫暫停寫入部署與正式化紀錄。請先登記部署，再清除。

清除後的快照留有 `symbols_pruned` 缺口。查詢需要符號的關聯時，`graph` 回 `partial_coverage`，`stop_reason` 為 `symbols_pruned`。`get --kind symbol` 仍回 `no_version`。

## 匯入後補算向量

測試叢集可用 `pgvector/pgvector:pg16`，V7 要求 vector 擴充套件至少 0.8。
以該服務 CI 身分執行 `raggle embed --service "$SERVICE" --commit "$COMMIT" --batch-size 64`。
設定 `RAGGLE_EMBED_BASE_URL`（含版本前綴，程式接上 `/embeddings`）、
`RAGGLE_EMBED_MODEL`、`RAGGLE_EMBED_DIMENSIONS`（模型輸出維度 1–2000），
需要授權時由環境提供 `RAGGLE_EMBED_API_KEY`。模型名稱須唯一識別版本及維度。
合成測試可加 `--fake`。輸出的 computed 與 reused 分別是新計算與沿用筆數。

若長描述或冷啟動使補算逾時，可在執行 `raggle embed` 時設定
`RAGGLE_EMBED_BATCH_TIMEOUT=240`（每次 HTTP 連線及讀取的逾時秒數，整數 1–3600，
預設 10）。也可調小 `--batch-size`。搜尋仍使用 10 秒，供應方失效時可降級。
調整逾時不會提高模型的輸入上限。長描述需另核對服務的上下文容量及截斷行為。
