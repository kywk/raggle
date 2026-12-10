# Dogstack 共用軟體知識庫規格（重建版）

本版取代 snapshot-v1 規格，決策理由見 [ADR 0001](../adr/0001-rebuild-on-postgresql-entity-relation-model.md) 與 [ADR 0002](../adr/0002-five-layer-access-control-with-audience.md)，用語以 [GLOSSARY](../../GLOSSARY.md) 為準。舊驗收 DS-A1～A9 中仍成立的語意已併入下方 DR 驗收。

## Problem Statement

多個 AI 產品需要同一份「軟體在某個版本下長什麼樣」的知識：

- 面向保戶的智能客服（`customer-assistant`）要知道保戶網站有哪些**功能**、每個功能的網址，以及哪些**讀取操作**可以替保戶查資料。
- Charlotte 要從錯誤碼找到程式符號與原始碼位置，並知道事發當時部署的是哪個版本。
- Bloodhound 要追蹤**操作**之間的呼叫與欄位層級的傳遞。
- 之後還會有業務員入口與內部人員儀表板的智能客服。

snapshot-v1 只記錄呼叫與欄位讀取證據，沒有功能、語意描述、讀寫效果、型別與錯誤碼，只能完全比對，也無法區分「這個知識給誰看」。產品各自補索引會造成多份不一致的事實，而且任何「保戶端看見內部功能」都是擴權。

## Solution

Dogstack 重建為上線規格的共用知識服務：

- 各**服務**的 CI 以外部擷取器產生**快照**，寫進 PostgreSQL 中統一的實體＋**關聯**模型。每筆知識都附**證據**。
- **消費系統**透過 CLI、client library 或 MCP 查詢，以中文全文檢索找功能與操作，並依**部署紀錄**解析事發版本。
- 每次讀取都經過五層存取控管：**消費系統**綁定、**資料集**×**用途**授權、**受眾**交集、即時重驗、資料庫 Row-Level Security。
- 對需要低延遲、面向終端使用者的產品，Dogstack 依其受眾匯出經 MR 審核的**目錄包**；該產品執行期只讀目錄包，不直接查 Dogstack。
- Dogstack 提供 skill 與參考擷取器，讓 AI agent 能對任何 repo 產生、驗證並匯入快照。

## User Stories

### 服務維護者與 CI 寫入者

1. As a 服務 CI 寫入者, I want to 以固定 commit 執行擷取器並上傳快照, so that 知識與程式碼版本一一對應。
2. As a 服務 CI 寫入者, I want to 在 MR 階段上傳**預覽快照**, so that 審核者能看到這次變更造成的知識差異，又不影響正式結果。
3. As a 服務 CI 寫入者, I want to 合併後把快照升為**正式快照**, so that 消費系統與目錄包只讀到已合併的版本。
4. As a 服務 CI 寫入者, I want to 重送同一份快照不產生重複資料, so that CI 重試是安全的。
5. As a 服務 CI 寫入者, I want to 同一識別但內容不同時被拒絕並看到衝突原因, so that 不會無聲覆蓋已發布的知識。
6. As a 服務 CI 寫入者, I want to 匯入中斷時讀者仍看到上一份完整快照, so that 查詢永遠是一致的版本。
7. As a 服務 CI 寫入者, I want to 我的 CI 身分只能寫自己服務的**資料集**, so that 一個服務的 CI 被入侵也無法汙染其他服務。
8. As a 服務維護者, I want to 擷取器回報無法解析的動態路由或呼叫，並記為覆蓋缺口, so that 下游知道哪裡的知識不完整。
9. As a 服務維護者, I want to 格式驗證失敗時拿到可定位的錯誤（哪個實體、哪個欄位）, so that 能快速修正擷取器設定。
10. As a 服務維護者, I want to 用 AI agent 依 skill 為一個新 repo 產生快照, so that 新服務不需要先寫專用擷取器就能接入。
11. As a 前端服務維護者, I want to 以頁面宣告的名稱、用途說明、同義詞、受眾與必要角色產生**功能**, so that 功能描述跟著程式碼版控。
12. As a 前端服務維護者, I want to 擷取器依呼叫方式把前端 API 呼叫分成**讀取**或**寫入**，並建立「功能使用操作」的**關聯**, so that 能回答某個頁面用了哪些 API。
13. As a 後端服務維護者, I want to 擷取器從 OpenAPI 文件與程式標註產生**操作**、參數、回應欄位型別與讀寫效果, so that 操作知識有型別與語意。
14. As a 後端服務維護者, I want to 對無法自動判斷讀寫效果的操作提供人工覆寫清單, so that 以 POST 實作的查詢不會被誤判為寫入，反之亦然。
15. As a 後端服務維護者, I want to 未標記**受眾**的操作與功能永不被匯出, so that 漏填設定的後果是「看不到」而不是「擴權」。
16. As a 發布流程, I want to 記錄某快照在某環境的生效與結束時間, so that 能查詢任一時間點實際部署的版本。
17. As a 發布流程, I want to 回滾建立新的生效區間, so that 歷史查詢能正確反映回滾。
18. As a 發布流程, I want to 部署紀錄先於快照抵達時標示「快照尚未就緒」, so that 查詢者知道等待的原因。

### 資料集負責人與平台管理者

19. As a 資料集負責人, I want to 明列哪些「消費系統＋用途」能讀我的資料集, so that 未列入者預設拒絕。
20. As a 資料集負責人, I want to 撤銷某消費系統的讀取權後立即生效（包含快取與已知參照）, so that 撤權不需要等快取過期。
21. As a 平台管理者, I want to 每個消費系統與一個 Corgi Project 及其 Workspace 一對一綁定, so that 身分來源只有一個。
22. As a 平台管理者, I want to 為每個消費系統設定**受眾**上限, so that 保戶端智能客服永遠看不到業務員或內部人員的知識。
23. As a 平台管理者, I want to 透過 MR 審核的設定檔管理綁定、資料集讀者與受眾上限, so that 每次權限變更都有審核紀錄。
24. As a 平台管理者, I want to 應用連線帳號不是資料表擁有者，且 RLS 強制資料集與受眾規則, so that 應用程式 bug 也無法繞過權限。

### 保戶智能客服（customer-assistant）

25. As a customer-assistant 的維護者, I want to 匯出只含 policyholder 受眾、**正式快照**的**目錄包**, so that 執行期不依賴 Dogstack 可用性。
26. As a customer-assistant 的維護者, I want to 目錄包只含 effect 為 read 的操作, so that 任何寫入操作都不可能出現在白名單候選中。
27. As a customer-assistant 的維護者, I want to 目錄包帶有來源快照與內容摘要, so that 能追溯每一版目錄包來自哪些 commit。
28. As a customer-assistant 的維護者, I want to 目錄包的輸出是決定性的（同樣輸入得到同樣 digest）, so that MR diff 只顯示真正的變更。
29. As a customer-assistant 的維護者, I want to 每個操作標明參數來源（session、使用者從另一操作結果中選取、固定值）, so that 前端執行器不需要 AI 模型提供任何保戶資料。
30. As a customer-assistant 的維護者, I want to 每個回應欄位預設 llm_visible=false, so that 開放任何欄位給模型都必須是明確的審核決定。
31. As a customer-assistant 的維護者, I want to 操作可指向一個詳情**功能**, so that 回覆卡片能附上前往詳情頁的連結。
32. As a customer-assistant 的維護者, I want to 以中文關鍵字（含兩字詞與同義詞）檢索功能與操作, so that 「改地址」「理賠進度」這類口語能找到正確功能。
33. As a customer-assistant 的維護者, I want to 功能區分 navigate 與 transactional_entry, so that 智能客服能導覽到交易頁，但明確知道那是交易入口。

### Charlotte

34. As a Charlotte agent, I want to 依環境、服務與事發時間解析當時部署的快照, so that 調查針對正確版本。
35. As a Charlotte agent, I want to 多版本並存且缺少實例識別時拿到候選清單與理由, so that 不會誤判版本。
36. As a Charlotte agent, I want to 以錯誤碼或堆疊符號查到程式符號與原始碼位置, so that 不必維護自己的 Locator 清單。
37. As a Charlotte agent, I want to 查到某錯誤碼由哪些操作可能拋出, so that 能縮小調查範圍。

### Bloodhound

38. As a Bloodhound agent, I want to 從一個操作與欄位路徑反查所有讀取、轉傳、衍生、驗證、反序列化該欄位的消費者, so that 能逐跳分析影響。
39. As a Bloodhound agent, I want to 欄位帶型別, so that 型別變更的影響判斷不需要猜測。
40. As a Bloodhound agent, I want to 查到哪些前端功能使用某個操作, so that 影響分析能延伸到使用者畫面。
41. As a Bloodhound agent, I want to 結果區分「無版本」「覆蓋不足」「已驗證無相依」, so that 不會把未知當成不受影響。
42. As a Bloodhound 維護者, I want to 透過 Dogstack client library 查詢而不是自己讀快照檔, so that 授權與版本選擇不被繞過。

### 未來的業務員與內部人員智能客服

43. As a 業務員入口智能客服的維護者, I want to 用 sales_agent 受眾匯出自己的目錄包, so that 不需改動 Dogstack 即可接入。
44. As a 內部人員儀表板的維護者, I want to 實體帶 required_roles, so that 我的後端能在執行期依使用者角色再過濾。
45. As a 內部人員儀表板的維護者, I want to Dogstack 不保存任何使用者角色, so that 角色只有一個事實來源。

### 稽核者

46. As a 稽核者, I want to 每次查詢與匯出都記錄消費系統、用途、讀者、任務識別與命中的快照, so that 事後能回答「誰在何時看見了什麼」。
47. As a 稽核者, I want to 無權限與不存在的回應不可區分, so that 回應本身不洩漏受限知識是否存在。
48. As a 稽核者, I want to 過期的 Corgi 工具授權一律被拒, so that 舊任務無法重放取得知識。
49. As a 稽核者, I want to 每一版目錄包都對應一個 MR 與審核者, so that 白名單變更可追溯。

## Implementation Decisions

### 模組

- **知識模型與儲存**：PostgreSQL 16+ 上的實體＋關聯資料表，以 Flyway SQL migration 管理；`pg_trgm` 提供中文檢索，另以同義詞欄位補足兩字詞；預留 `pgvector` 欄位與 embedding provider 介面（OpenAI-compatible `/embeddings`），v1 不啟用。
- **匯入器**：驗證快照 JSON schema 與參照完整性，以單一交易原子發布；冪等（同識別同內容不變）、衝突（同識別異內容拒絕）。
- **存取控管**：五層，見下節；應用層與 RLS 各自強制。
- **查詢服務**：一個 Python client library 是唯一的查詢實作；CLI、MCP（Streamable HTTP 與本機 stdio）只是它的薄封裝。
- **目錄包匯出器**：依消費系統的受眾上限，從正式快照產出目錄包 v1。
- **參考擷取器**：Nuxt 前端（頁面與 API 呼叫）與 Spring 後端（OpenAPI＋程式標註）。擷取器是外部產出者，Dogstack 核心不依賴 Node 或 JDK；各服務的實際設定留在該服務 repo 或 `local/`。
- **Skill**：指導 AI agent 對任意 repo「產生快照 → 驗證 → 預覽匯入 → 檢查覆蓋缺口」。

### 實體與關聯

實體種類：`service`、`snapshot`、`feature`、`operation`、`schema_field`、`symbol`、`error_code`、`deployment`。每個實體都屬於一個快照與一個資料集，並帶可搜尋文字欄位 `title`、`summary`、`keywords[]`。

| 關聯 | 起點 → 終點 | 用途 |
|---|---|---|
| `uses` | feature → operation | 功能使用哪些操作 |
| `navigates_to` | feature → feature | 功能之間的導覽 |
| `call` | operation → operation | 服務間呼叫 |
| `read` / `forward` / `derive` / `validate` / `deserialize` | 欄位 → 欄位 | 欄位層級影響（沿用 v1 語意） |
| `raises` | symbol → error_code | 錯誤碼定位 |
| `implements` | symbol → operation | 操作的實作位置 |
| `defined_in` | 任一實體 → 證據 | 原始碼位置 |

識別規則（跨 repo 共用契約）：

- operation id：`{service}:{METHOD} {route_template}`，路由參數一律正規化為 `{name}`。
- feature id：`{service}:feature/{slug}`。
- 前端 API 呼叫以「服務＋方法＋路由樣板」對到後端操作；前端路徑前綴與後端服務的對照表屬於前端服務的擷取器設定。

操作屬性：`effect: read | write`（必填，無法判定時為 `write`）、`audiences[]`（必填，空值即不輸出）、`required_roles[]`、參數與回應欄位（含型別）。

受眾 enum：`policyholder | sales_agent | staff`。

### 五層存取控管

1. **消費系統綁定**：消費系統 ↔ Corgi Project ↔ Workspace 一對一，讀者必須有 user_id。
2. **資料集授權**：資料集有負責人，讀者以「消費系統＋用途」明列，未列入者預設拒絕。
3. **受眾**：消費系統有受眾上限，查詢與匯出取交集；未標記受眾的實體永不輸出。`required_roles` 只做標記，由消費系統執行期判斷。
4. **即時重驗**：每次查詢重讀權限設定；無權限與不存在回應一致；快取或已知參照使用前重驗。
5. **Row-Level Security**：應用連線以一般 role 設定 session 變數（消費系統、用途、受眾上限），RLS policy 強制第 2、3 層；資料表擁有者 role 不供應用程式使用。

寫入身分：每個服務的 CI 有獨立寫入身分，只能寫自己的資料集。MCP 讀者身分取自 Corgi 工具授權 metadata（user_id、project、workspace、task、expires_at），bearer 驗證失敗或授權過期一律拒絕。

知識可見不等於可呼叫：Dogstack 的權限只決定知識能否被看見或推薦，永不授予呼叫 API 的權限。

### 查詢介面

| 能力 | 輸入 | 輸出 |
|---|---|---|
| `search` | 文字、實體種類、服務、版本選擇 | 排序後的實體摘要與命中快照 |
| `get` | 實體 id、版本選擇 | 實體完整內容與證據 |
| `graph` | 起點實體、關聯種類、方向、深度上限、選填版本選擇集 | 關聯路徑、各端點的快照、停止理由、覆蓋缺口 |
| `resolve_deployment` | 環境、服務、時間、可選實例或產物識別 | 快照或候選清單＋理由 |
| `export_catalog` | 消費系統 | 目錄包 v1 |

查詢結果狀態沿用 v1：`complete`、`no_version`、`ambiguous_version`、`partial_coverage`、`no_dependency`；無權限一律回 `no_version`。

### 目錄包 v1（權威定義）

目錄包只含 `effect = read`、受眾在消費系統上限交集內、來自正式快照的實體。輸出依 id 排序，digest 為排除 `generated_at` 與 `digest` 本身後的內容雜湊。

```text
{
  bundle_version: 1,
  generated_at, consumer, audiences[],
  source_snapshots[{ service, snapshot_ref, content_digest }],
  digest,
  features[{
    id, title, summary, keywords[], url_template,
    params[{ name, source }],
    kind: navigate | transactional_entry,
    required_roles[]
  }],
  operations[{
    id, service, method, route, effect: "read",
    summary, keywords[],
    params[{ name, in: path | query | body,
             source: session | user_select:<operation id>#<field path> | fixed:<value> }],
    response_fields[{ path, type, label, llm_visible: false }],
    detail_feature_id
  }],
  cards[{ id, operation_id, template }]
}
```

`cards[].template` 的元件詞彙由各消費系統定義，Dogstack 只保存並原樣輸出。`llm_visible` v1 一律為 false；改為 true 必須經消費系統的審核流程。

## Testing Decisions

- 好的測試只驗證外部可觀察行為：給定快照與權限設定，查詢與匯出回傳什麼。不驗證內部資料表結構或 SQL 寫法。
- **唯一主接縫**：client library 與 CLI 對真實 PostgreSQL（每個測試用拋棄式資料庫，由 Flyway 建 schema）執行匯入、查詢、部署解析與目錄包匯出。不 mock 資料庫。
- **RLS 測試**：以不同 DB role 與 session 變數直接下 SQL，驗證跨資料集、跨受眾讀取回零筆、寫入他人資料集失敗。
- **MCP**：只測轉接層：參數對應、授權 metadata 驗證、過期拒絕。查詢語意由主接縫涵蓋。
- **參考擷取器**：以合成的小型 Nuxt 與 Spring fixtures 產生快照，與預期快照比對。
- **Prior art**：既有測試中的快照發布、版本查詢、撤權與跨 Project 隔離情境，改寫成新接縫後保留語意。
- 所有 fixtures 只用合成服務與資料。

### 驗收情境

| 編號 | 情境 | 預期 |
|---|---|---|
| DR-A1 | 匯入合成前端與後端快照，查詢某操作的使用者 | 回傳使用它的功能與呼叫它的操作，每筆附證據 |
| DR-A2 | 重送、衝突、匯入中斷 | 無重複；衝突被拒並附原因；讀者只看到完整版本 |
| DR-A3 | 預覽快照與正式快照並存 | 查詢預設正式；目錄包永不含預覽 |
| DR-A4 | 分批上線、回滾、多版本並存 | 回傳正確快照或候選清單＋理由 |
| DR-A5 | policyholder 上限的消費系統查詢 staff 專用操作 | 回應與「不存在」一致；目錄包不含該操作；RLS 層直接 SQL 也查不到 |
| DR-A6 | 撤銷資料集讀者後重查快取參照 | 立即拒絕 |
| DR-A7 | 匯出 customer-assistant 目錄包 | 只含 read、policyholder、正式；同輸入 digest 相同；未標受眾者不出現 |
| DR-A8 | 以中文兩字詞與同義詞檢索 | 命中預期功能（合成題組 Top-1 ≥ 90%） |
| DR-A9 | 以錯誤碼查符號與原始碼位置 | 回傳符號、檔案行號與可能拋出的操作 |
| DR-A10 | 欄位層級多跳追蹤含循環 | 正確停止並附停止理由與覆蓋缺口 |
| DR-A11 | MCP 以過期或偽造授權呼叫 | 拒絕且記錄稽核 |
| DR-A12 | CI 寫入身分寫入非自己的資料集 | 被拒 |

## Out of Scope

- 終端使用者角色的保存與授權判斷（由各消費系統負責）。
- 呼叫任何業務 API 或代理執行（Dogstack 只提供知識）。
- HTTP REST 查詢介面（v1 只有 CLI、library、MCP）。
- 啟用 embeddings 與向量檢索（只預留欄位與介面）。
- snapshot-v1 資料遷移與向下相容。
- 原始日誌儲存（留在觀測平台）。
- 各服務真實擷取設定、真實快照與試點結果（留在部署端或 `local/`）。

## Further Notes

- 目錄包的 `cards[].template` 詞彙與 `llm_visible` 審核流程屬於消費系統；本規格只規定欄位存在與預設值。
- Bloodhound 與 Charlotte 的 adapter 改寫列入同一實作計畫，不留破損狀態（ADR 0001 Consequences）。
- Corgi 目前只有「提交後輪詢」；MCP Streamable HTTP 是 Corgi 已支援的工具傳輸方式。
