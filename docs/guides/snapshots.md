# 匯出與驗證服務快照

各服務的 CI 在固定的來源 commit 執行擷取器。擷取器交付 UTF-8 JSON，填入服務、來源 repo、完整 Git commit、擷取器名稱與版本，以及擷取設定的 `sha256:<hex>` 摘要。每份快照包含該次的操作、關聯和覆蓋缺口清單，可用空清單表示該次未產出任何項目。[快照 v1 JSON Schema](../../dogstack/snapshot-v1.schema.json)

在 Dogstack checkout 使用 Python 3.9 以上執行。依序提供擷取器輸出的 JSON 路徑和 CI 產物路徑。

```sh
python3 -m dogstack export extractor-output.json snapshot.json
python3 -m dogstack validate snapshot.json
```

`export` 補上 `content_digest`，整份驗證通過後以原子操作寫入產物。輸入已帶有摘要時會一併核對。摘要取自移除頂層 `content_digest` 後的整份 JSON。以 Python `json.dumps` 設定 `sort_keys=True`、`separators=(",", ":")`、`ensure_ascii=False` 與 `allow_nan=False`，將結果編成 UTF-8 後計算 SHA-256，並加上 `sha256:` 前綴。陣列順序納入摘要。

`validate` 支援多個檔案。任一檔案驗證失敗會回傳結束碼 `1`。結構與參照錯誤會在 stderr 附上檔名與 JSON Pointer，例如 `/relations/0/target/operation`。未知快照版本會在 `/schema_version` 回報不相容。

## 操作與證據

- 跨快照以 `provider`、`protocol`、選用的 `version`，加上 HTTP `method` 與 `route` 或其他協定的 `name` 辨識同一操作。`id` 用於同一份快照內的參照。HTTP 方法用大寫，路由參數用上游契約的樣式，例如 `/customers/{customerId}`。查詢參數、展開、投影和別名放在使用位置的 `evidence`。
- `inputs` 與 `outputs` 列出已辨識的欄位。路徑以欄位名稱陣列表示，陣列元素用 `null`，例如 `["items", null, "price"]`。`aliases` 中的 `path` 是原欄位路徑，`alias` 是消費端使用的路徑。
- 關聯由快照服務的 `source` 指向其依賴的 `target`。`call` 參照兩個操作，`read` 指向一個欄位。欄位參照同時帶有 `direction` 和 `path`，並對應操作已宣告的欄位。每個使用位置以自己的關聯記錄。
- `evidence` 的 `file` 為相對於 repo 根目錄的路徑，並附上 `symbol` 或從 `1` 起算的 `line`，可以兩者都提供。來源服務、repo、commit 與擷取器由外層快照提供。遇到動態路由或欄位時，以 `coverage_gaps` 保留原因和位置，已知範圍可用 `scope` 指向操作或欄位。

## 重播合成案例

```sh
python3 -m dogstack validate fixtures/orders.snapshot.json fixtures/support.snapshot.json
python3 -m unittest discover -s tests
```

DS-A1 的契約重播會找到兩個服務對 `customer-directory` 的 `profile.email` 讀取，分別定位到 `src/orders/create.py:19` 與 `src/support/panel.py:43`，並保留 `contactEmail` 別名。DS-A6 的重播會保留動態路由與欄位的來源，並驗證未知版本的錯誤位置。[預期查詢結果](../../fixtures/email-usage.expected.json)
