# 產生與驗證服務快照

服務 CI 在固定的 Git commit 執行擷取器，產生 UTF-8 JSON。填入 `schema_version: 3`、服務識別 `service`、來源 `repo`、完整 `commit`、擷取器名稱與版本 `extractor`，以及擷取設定的 SHA-256 摘要 `config_digest`。服務與快照由這些頂層欄位識別，部署紀錄由部署流程提供。[快照 JSON Schema](../../raggle/snapshot-v3.schema.json)

`entities`、`relations`、`evidence` 和 `coverage_gaps` 可使用空陣列。每筆實體、關聯與覆蓋缺口透過 `evidence_ids` 引用本快照的證據，證據附來源檔案、擷取方法，以及從 1 起算的行號或程式符號。`coverage_gaps` 的 `scope` 可指向本快照內的實體，省略時代表整份快照。

## 實體與參照

- `entities[].kind` 支援 `feature`、`operation`、`schema_field`、`symbol` 和 `error_code`。每個實體有 `title`、`summary` 和 `keywords`，以 `kind` 與 `id` 在快照中識別。
- 功能 ID 格式為 `{service}:feature/{slug}`。操作 ID 格式為 `{service}:{METHOD} {route}`，例如 `demo-claims-api:GET /demo/claims/{claimId}`。方法使用大寫，路由參數使用 `{name}`。
- 關聯的 `source` 與 `target` 都使用 `{kind, id}`，跨服務時另填 `service`。驗證器檢查本快照內的參照是否存在，以及跨服務功能與操作 ID 的服務前綴。跨服務的目標由後續版本解析與查詢流程定位。
- `detail_feature_id`、`cards[].operation_id` 與 `user_select` 中的操作 ID 可透過服務前綴表示跨服務。欄位實體的 `operation_id` 指向同一份快照中的操作。

## 目錄包來源欄位

- 功能與操作都必填 `audiences`，其他實體也可標記。空陣列代表無可見受眾。操作必填 `effect`，擷取器無法判定時填 `write`。`required_roles` 標記消費系統在執行期要比對的必要角色。
- 功能使用 `feature_kind` 表示目錄包中的 `kind`，值為 `navigate` 或 `transactional_entry`。`url_template`、`params` 與操作的 `detail_feature_id` 提供導覽資訊。
- `params[].source` 支援 `session`、`user_select:<operation id>#<field path>` 與 `fixed:<value>`。操作的參數可保留未辨識來源的欄位，匯出前須備妥目錄包要求的參數來源。
- `response_fields` 保存 `path`、`type` 和 `label`。`llm_visible` 可省略或明填 `false`，目錄包匯出時須使用 `false`。
- `cards[].template` 依消費系統詞彙提供。目錄包權威格式及來源快照摘要見規格。[目錄包 v1](../requirements/spec.md#目錄包-v1權威定義)

## 驗證

使用 Python 3.12 以上，載入並驗證擷取器交付的 JSON。結構或參照有誤時，`ContractError.pointer` 提供 JSON Pointer，例如 `/entities/0/audiences`。

```python
from pathlib import Path

from raggle.snapshot import read_json, validate_snapshot

validate_snapshot(read_json(Path("fixtures/demo-policyholder-web.snapshot.json")))
```

使用 `uv run pytest tests/test_snapshot.py` 驗證合成保戶網站前端、後端與內部服務快照，以及缺漏欄位與斷參照的錯誤位置。

Spring 服務的執行方式、標註設定與人工覆寫範例見[Spring 參考擷取器](../../extractors/spring/README.md)。

## 從固定 checkout 分析

在 Raggle 原始碼根目錄執行。Nuxt 先依鎖定檔還原 Node 模組。設定預設依序找服務的 `.dogstack/config.json`、`config.json`，或用 `--config` 指定。Spring 依 OpenAPI 和 Java 目錄辨識，可用 `--openapi`、`--java-root` 改相對路徑。Nuxt 依設定檔名或 pages 目錄辨識。

```sh
uv run raggle analyze --root fixtures/nuxt --commit 1111111111111111111111111111111111111111
uv run raggle analyze --root fixtures/spring --service demo-widgets --repo https://example.invalid/demo-widgets --commit 4444444444444444444444444444444444444444
```

stdout 為可匯入的 v3 JSON，stderr 報告覆蓋缺口與符號層是否可用。v2 須重新擷取。符號另填 language、symbol_kind、signature、file、range（起訖行陣列）。invokes 連接本專案符號，imports 限模組。

### 符號層級

`analyze` 預設以 [CodeGraph](https://www.npmjs.com/package/@colbymchenry/codegraph) 補上符號、`invokes`、`imports` 與擷取器未找到的 `implements`。先安裝指令，正式 CI 請固定版本：

```sh
npm install --global @colbymchenry/codegraph@1.6.7
```

CodeGraph 採 MIT 授權。1.6.7 已在 macOS 與 Debian 系 Linux 容器（arm64）驗證。Alpine（musl）可以安裝但無法執行，runner 請用 glibc 映像。

- 索引建在暫存副本中，結束後刪除，不寫入服務 repo。只複製 Git 未忽略的原始碼與 `tsconfig`、`package.json` 等設定。執行時關閉 CodeGraph 的使用統計。
- 找不到指令、執行失敗或以 `--symbols none` 停用時，快照仍會產出，並記錄 `symbols_unavailable` 缺口。CI 可檢查 stderr 的 `symbol_coverage`。
- 供應者名稱與版本會納入 `config_digest`。已匯入的 commit 若以不同供應者重新分析，內容會不同，匯入時回報衝突。
- 符號的受眾取所有可到達它的操作或頁面的交集，類別與模組取其成員的交集。沒有入口到達的符號受眾為空，查詢時不會出現。要公開時，以 `.dogstack/metadata.yaml` 宣告並審核。
- 證據方法為 `codegraph`。介面到實作等推論出的呼叫標為 `codegraph-inferred`。以名稱相近猜測的結果不收錄。
- 同一行會落在模組、類別與方法等多層符號內。自行替快照補證據的工具須選最內層的方法或函式。Bloodhound 的 `incident_links.py` 須先更新，否則會漏掉訊息事件。
- `embed` 也為符號計算向量，首次執行的筆數會明顯增加。內容相同的符號在之後的版本沿用既有向量。
- 改用其他工具時，實作 [`SymbolProvider`](../../raggle/symbols.py) 並傳入 `analyze(symbols=…)`。

Spring 設定可加 `"supplies": [{"field":"demo-widgets:POST /demo/widgets/search#output:items[].widgetId","operation":"demo-widgets:GET /demo/widgets/{widgetId}","param":"widgetId"}]`。同名同型別的推斷僅供查圖。消費系統審核後由管理者在 `supply_confirmation` 記錄 consumer_id、snapshot_id 和關聯 ordinal。多筆可用供給須明填參數來源，功能須對應可見操作的同名同來源參數。

## 欄位來源與審核

實體用 `field_sources` 對應欄位名稱與來源，供給關聯用 `origin`。維護者宣告優先，其次為已審核、擷取、AI 提案。省略實體來源的既有自訂擷取器欄位以 extracted 存入。明確宣告空陣列仍有效。未判定受眾、缺描述、缺同義詞、未對應到 Java 操作的保守 write 可提案。未審核的受眾與必要角色視為空陣列，效果視為 write，供給不生效。

服務的 `.dogstack/metadata.yaml` 使用 YAML 1.2 的 JSON 子集（UTF-8，雙引號鍵，不支援縮排式 YAML）。依 [schema](../../raggle/metadata.schema.json) 填 entries。每項包括實體 kind、id、field、value、status、file、line；supplies 使用目標 operation 的 id、param 參數名稱及來源 schema_field ID 作 value。檔案必須在服務目錄內，行號從 1 開始。相同實體欄位及參數不得重複。

使用 [快照 skill](../../skills/raggle-snapshot/SKILL.md) 產生提案，再以 `analyze --enrich proposals.json` 寫入。省略檔名時從 stdin 讀入。此命令只接收 ai_proposed，拒絕覆寫 reviewed，驗證通過後才更新覆蓋檔。一般 CI 不使用 --enrich。MR 審核後，維護者將同意的項目改為 reviewed，再用新 commit 產生快照。
