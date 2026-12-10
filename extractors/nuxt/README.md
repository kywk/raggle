# Nuxt 擷取器

從指定 Git commit 的 Nuxt 頁面產生 Dogstack 快照 v2。使用 Node.js 20+、Vue SFC parser 和 Babel parser 讀取 JavaScript 與 TypeScript。服務 CI 須先 checkout 要擷取的 commit，再把對應 SHA 傳給擷取器。

## 執行

在 Dogstack repo 根目錄以合成資料重播。

```sh
npm ci --prefix extractors/nuxt
mkdir -p local
node extractors/nuxt/cli.mjs --root fixtures/nuxt --config fixtures/nuxt/config.json \
  --commit 1111111111111111111111111111111111111111 > local/nuxt.snapshot.json
uv run --locked pytest extractors/nuxt/test_nuxt_snapshot.py
```

最後一個命令會執行 CLI、比對預期快照，並呼叫 DR-02 的 `validate_snapshot` 驗證格式及參照。正式擷取時可直接將 stdout 交給驗證或匯入流程，並把服務專用設定留在服務 repo 或 `local/`。

## 設定

| JSON 欄位 | 用途 |
|---|---|
| `service`、`repo` | 快照的服務識別與來源 repo |
| `pages_dir` | 相對於 `--root` 的頁面目錄，預設 `pages`。Nuxt 4 可指定 `app/pages` |
| `src_dir` | 相對於 `--root` 的原始碼目錄，預設為 `pages_dir` 的上一層。用於解析 `~/`、`@/`。可用 `"."` 指定根目錄 |
| `auto_import_dirs` | 相對於 `--root` 的目錄清單，每個目錄掃描第一層 JS／TS 模組。預設為 `src_dir` 下的 `composables`，可傳入 `[]` 停用 |
| `max_import_depth` | 最多追蹤的跨檔案次數，預設 `3`。設為 `0` 時只分析頁面內的指令碼 |
| `exclude_dir_prefixes` | 略過名稱符合前綴的子目錄，預設 `["_"]`。傳入 `[]` 可掃描全部子目錄 |
| `read_wrappers`、`write_wrappers` | `{ "函式名稱": "預設 HTTP 方法" }`。呼叫形式為 `wrapper(path, options?)`。使用靜態 `options.method` 覆寫 HTTP 方法，讀寫分類依 wrapper 設定 |
| `api_prefixes` | `[{ "prefix": "/api", "service": "demo-api", "target_prefix": "/v1" }]`。以完整路徑區段比對，採最長前綴。省略 `target_prefix` 時保留原路徑 |

快照的 `config_digest` 是設定檔原始位元組的 SHA-256。

## 擷取範圍

- 掃描 `.vue` 的內嵌 `<script>` 和 `<script setup>`。功能來自 `definePageMeta({ assistant: { title, summary, keywords, audiences, required_roles, kind } })` 的靜態宣告。`keywords` 和 `required_roles` 可省略，`audiences` 必須明列。`kind` 接受 `navigate` 或 `transactional_entry`。
- 依 `.vue` 檔案路徑推導功能網址，支援 `index.vue`、`(group)`、`[param]` 與靜態 `definePageMeta.path`。功能識別使用相對於頁面目錄的檔名，移除副檔名後做 URL 編碼。動態覆寫、選用參數和 catch-all 路由記為 `dynamic_route`。[Nuxt pages 文件](https://nuxt.com/docs/4.x/directory-structure/app/pages)
- 識別指令碼中對已設定 wrapper 的呼叫。從頁面追蹤本機相對路徑及 `~/`、`@/` 匯入所引用的匯出，包含 API 函式、composable 與靜態匯入的子元件。支援具名重新匯出，以及指定目錄下的具名和預設 auto-import。預設匯出的 auto-import 名稱取檔案名稱的 camelCase。已追蹤的元件或匯出會停止重訪。[Nuxt composables 文件](https://nuxt.com/docs/4.x/directory-structure/app/composables)
- wrapper 路徑接受字串和以 `route.params.name` 插入完整路徑區段的樣板字串。操作參數統一為 `{name}`，參數名稱須與後端操作一致。動態路徑、動態 HTTP 方法及未對照的服務會產生覆蓋缺口，第一筆證據指向 wrapper 呼叫行，後續 `call-chain` 證據依頁面至該處的順序排列。無法解析的本機匯入及超過深度上限的匯入，會以停止位置記錄覆蓋缺口。
- 同一功能對同一操作只產生一筆 `uses`，保留各呼叫位置。呼叫證據的 `method` 為 `call-scan:read` 或 `call-scan:write`。跨服務操作的受眾與正式讀寫屬性由後端快照提供。同服務呼叫會建立操作實體，受眾為空，讀寫分類衝突時取 `write`。
