---
name: dogstack-snapshot
description: 為服務 repo 產生、驗證或預覽匯入 Dogstack 快照時使用。辨識 Nuxt、Spring 或其他框架，選擇擷取設定，並回報有證據的覆蓋缺口。
---

# 產生 Dogstack 預覽快照

以下命令從 Dogstack repo 根目錄執行。先確認來源 checkout、已登記的服務 ID、來源 repo URL 與目標資料集。用 `git -C "$repo" rev-parse HEAD` 取得完整 commit，確認擷取檔案與該 commit 一致。在 `local/` 或 `.local/` 建立本次的輸出目錄，以下以 `$out` 指代該目錄，`$snapshot` 指代其中的快照 JSON 路徑。

## 1. 辨識來源與設定

- **Nuxt**。從 `package.json` 的 Nuxt 依賴、`nuxt.config.*` 與 `pages/` 或 `app/pages/` 確認。沿用服務設定。若需建立，依實際頁面目錄、`definePageMeta`、已查證的讀寫 wrapper 與服務路徑前綴填寫。由服務來源確認受眾與角色。[Nuxt 設定欄位](../../extractors/nuxt/README.md#設定)
- **Spring**。從 Maven 或 Gradle 的 Spring 依賴和 Java controller 確認。取得同一 commit 產生的 OpenAPI 3 JSON，並使其路徑相對於來源 checkout。沿用服務設定，或依 Java 標註與操作證據填寫 `audience_annotations`、`write_annotations` 和 `overrides`。[Spring 判定規則](../../extractors/spring/README.md#判定規則)
- **其他框架**。沿用服務已有的 snapshot-v2 擷取器。若需自建，依契約將已確認的功能、操作與關聯轉成實體及證據。受眾未知時使用空陣列，操作效果未知時填 `write`。為無法擷取或確認的項目登記 `coverage_gaps`，並保留已知證據位置。[快照契約](../../docs/guides/snapshots.md)

## 2. 擷取

將命令中的 fixture、設定與識別換成本次來源。擷取成功後應有一份指定服務與 commit 的快照 JSON。合成範例使用固定測試識別。

```sh
mkdir -p local
npm ci --prefix extractors/nuxt
node extractors/nuxt/cli.mjs --root fixtures/nuxt --config fixtures/nuxt/config.json \
  --commit 1111111111111111111111111111111111111111 > local/nuxt.snapshot.json
```

```sh
mkdir -p local
uv run --locked python -m extractors.spring --root fixtures/spring --openapi openapi.json \
  --config fixtures/spring/config.json --service demo-widgets --repo https://example.invalid/demo-widgets \
  --commit 4444444444444444444444444444444444444444 > local/spring.snapshot.json
```

## 3. 驗證、預覽匯入與回報

將 `DOGSTACK_DSN` 設為已登記給目標服務的 CI 連線。先以 Dogstack 契約驗證格式及參照。驗證結束碼為 0 且報告的 `service` 與 `commit` 都符合本次來源時，再執行預覽匯入。[資料庫角色設定](../../docs/guides/store.md#配置資料庫角色)

```sh
uv run --locked python skills/dogstack-snapshot/scripts/inspect_snapshot.py "$snapshot" > "$out/coverage.json"
```

```sh
uv run --locked dogstack import "$snapshot" > "$out/import.json"
```

以 `import.json` 的 `status: complete` 與 `snapshot` 確認匯入成功。回報服務、commit、快照摘要、實體及關聯數量。逐筆列出 `coverage.json` 的缺口原因、範圍與證據位置。若有擷取器範圍以外的來源，附上檢查依據並標示待補的範圍。

## 4. 選用正式化與匯出目錄包

使用者要求正式化且來源已合併時，以服務 CI 連線執行 `dogstack promote --service "$service" --commit "$commit"`。確認回傳 `complete`。若也要求目錄包，切換至已授權的消費系統讀者連線與身分，再以 `dogstack export-catalog > "$out/catalog.json"` 匯出供 MR 審核。[CLI 連線及讀者身分](../../docs/guides/cli.md#連線與讀者身分)
