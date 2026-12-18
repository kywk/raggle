# Dogstack 共用軟體知識庫規格（重建版）

本版取代 snapshot-v1 規格，決策理由見 [ADR 0001](../adr/0001-rebuild-on-postgresql-entity-relation-model.md)、[ADR 0002](../adr/0002-five-layer-access-control-with-audience.md) 與 [ADR 0003](../adr/0003-multimodal-retrieval-on-postgresql.md)、[ADR 0004](../adr/0004-analysis-pipeline-deterministic-first-ai-overlay.md)，用語以 [GLOSSARY](../../GLOSSARY.md) 為準。舊驗收 DS-A1～A9 中仍成立的語意已併入下方 DR 驗收。

## Problem Statement

多個 AI 產品需要同一份「軟體在某個版本下長什麼樣」的知識：

- 面向保戶的智能客服（`customer-assistant`）要知道保戶網站有哪些**功能**、每個功能的網址，以及哪些**讀取操作**可以替保戶查資料。
- Charlotte 要從錯誤碼找到程式符號與原始碼位置，並知道事發當時部署的是哪個版本。
- Bloodhound 要追蹤**操作**之間的呼叫與欄位層級的傳遞；副作用分析要從一個被修改的操作，沿跨服務**呼叫鏈**找出所有受影響的操作與前端功能。
- 之後還會有業務員入口與內部人員儀表板的智能客服。

snapshot-v1 只記錄呼叫與欄位讀取證據，沒有功能、語意描述、讀寫效果、型別與錯誤碼，只能完全比對，也無法區分「這個知識給誰看」。產品各自補索引會造成多份不一致的事實，而且任何「保戶端看見內部功能」都是擴權。

## Solution

Dogstack 重建為上線規格的共用知識服務：

- 各**服務**的 CI 以外部擷取器產生**快照**，寫進 PostgreSQL 中統一的實體＋**關聯**模型。每筆知識都附**證據**。
- **消費系統**透過 CLI、client library 或 MCP 查詢。同一份知識可用多種方式查：混合檢索（向量語意＋中文字面）、結構化屬性條件、關聯圖多跳追蹤；並依**部署紀錄**解析事發版本。
- 每次讀取都經過五層存取控管：**消費系統**綁定、**資料集**×**用途**授權、**受眾**交集、即時重驗、資料庫 Row-Level Security。
- 對需要低延遲、面向終端使用者的產品，Dogstack 依其受眾匯出經 MR 審核的**目錄包**；該產品執行期只讀目錄包，不直接查 Dogstack。
- Dogstack 提供通用分析腳本 `dogstack analyze`：先以框架擷取器與呼叫圖引擎確定性地擷取功能、操作、符號與專案內／跨專案關聯，再由 AI 補缺描述與同義詞並寫入服務 repo 的覆蓋檔、經 MR 審核；各服務 CI 只做確定性擷取與匯入。沒有擷取器的框架才以 AI 全面分析，且每筆都附證據。
- 每個欄位標示來源（擷取、宣告、AI 提案、已審核）；AI 提案的受眾、讀寫效果、必要角色與參數供給在審核前不生效。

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

### 語意檢索與多樣態查詢

50. As a 智能客服的 agent, I want to 用口語、換句話說的提問檢索功能與操作（例如「我搬家了要通知你們」找到變更地址）, so that 不需要維護者預先列出每一種說法。
51. As a 消費系統, I want to embedding 服務故障時檢索仍回傳字面結果並標示降級, so that 一個相依服務故障不會讓整個查詢停擺。
52. As a 平台管理者, I want to 更換 embedding 模型時只重算向量、不重新擷取快照, so that 歷史快照不可變且換模型成本可控。
53. As a 智能客服的 agent, I want to 以結構化條件查操作（例如「回應含 `policy_num` 的讀取操作」）, so that 規劃查詢步驟時不必靠文字猜測。
54. As a 智能客服的 agent, I want to 知道某操作的參數可由哪個操作的回應欄位**供給**, so that 能規劃多步查詢而不需要看到任何資料值。

### 呼叫鏈與副作用分析

55. As a 後端服務維護者, I want to 擷取器依設定的出站 client wrapper 找出每個操作呼叫了哪些上游操作，並建立 `call` 關聯與 `implements` 關聯, so that 跨服務呼叫鏈有原始碼證據。
56. As a 副作用分析系統, I want to 從一個被修改的上游操作反向逐跳找出所有直接與間接呼叫它的操作，再延伸到使用這些操作的前端功能, so that 變更影響能涵蓋整個服務架構。
57. As a 副作用分析系統, I want to 呼叫鏈上每一跳都帶證據、快照版本與停止理由, so that 不會把未擷取到的呼叫誤判為無影響。
58. As a 後端服務維護者, I want to 無法對到操作的出站呼叫（動態網址、非 HTTP 協定如 RFC 或訊息佇列）記為覆蓋缺口, so that 下游知道呼叫鏈在哪裡斷掉。
59. As a 副作用分析系統, I want to 沿專案內的方法呼叫（controller 方法 → service → 出站 client）追到跨服務呼叫, so that 呼叫鏈能定位到每一跳的程式符號。

### 通用分析腳本與 AI 補缺

60. As a 服務維護者, I want to 以一個命令分析前端或後端 repo 並產出快照, so that 新服務不必先學各個擷取器。
61. As a 服務維護者, I want to 讓 AI 為缺少描述的功能、操作與網址補上標題、用途說明與同義詞，寫成 repo 內可審核的覆蓋檔, so that 描述品質提升且每一筆都有審核紀錄。
62. As a 服務 CI 寫入者, I want to CI 只做確定性擷取並合併已審核的覆蓋檔, so that 同一個 commit 永遠產出同一份快照，不依賴模型可用性。
63. As a 資料集負責人, I want to AI 提案的受眾、讀寫效果、必要角色與參數供給在人工審核前一律不生效, so that 模型推測不會造成擴權。
64. As a 消費系統, I want to 查詢結果標示每個欄位的來源, so that 能區分程式擷取、維護者宣告與 AI 提案的知識。
65. As a 服務維護者, I want to 沒有擷取器的框架可由 AI 全面分析，但每筆實體與關聯都必須附檔案與行號, so that 新框架也能接入且知識可追溯。
66. As a 平台管理者, I want to 舊快照的符號層級資料可依保留策略清除並標示, so that 儲存量可控且查詢不會把已清除當成無關聯。

## Implementation Decisions

### 模組

- **知識模型與儲存**：PostgreSQL 16+ 上的實體＋關聯資料表，以 Flyway SQL migration 管理。`pg_trgm` 提供中文字面檢索，同義詞欄位補足兩字詞；`pgvector` ≥ 0.8 提供語意檢索（見下節「多樣態查詢」）；屬性存於 JSONB 並以 GIN 索引支援結構化查詢。
- **向量補算器**：`dogstack embed` 為已匯入快照的實體向量化，寫入以模型區分的向量表；embedding 供應方為 OpenAI-compatible `/embeddings`，模型名稱與維度由設定決定。
- **匯入器**：驗證快照 JSON schema 與參照完整性，以單一交易原子發布；冪等（同識別同內容不變）、衝突（同識別異內容拒絕）。
- **存取控管**：五層，見下節；應用層與 RLS 各自強制。
- **查詢服務**：一個 Python client library 是唯一的查詢實作；CLI、MCP（Streamable HTTP 與本機 stdio）只是它的薄封裝。
- **目錄包匯出器**：依消費系統的受眾上限，從正式快照產出目錄包 v1。
- **參考擷取器**：Nuxt 前端（頁面與 API 呼叫）與 Spring 後端（OpenAPI＋程式標註＋出站 client wrapper 呼叫）。擷取器是外部產出者，Dogstack 核心不依賴 Node 或 JDK；各服務的實際設定留在該服務 repo 或 `local/`。
- **分析協調器**：`dogstack analyze <repo>` 辨識技術棧，依序執行框架擷取器、呼叫圖供應者、合併覆蓋檔，輸出快照；`--enrich` 由 AI 產生或更新覆蓋檔提案。
- **呼叫圖供應者**：可替換的介面，把語言層級的符號與呼叫、匯入轉成快照實體與關聯；第一個實作讀取 CodeGraph 的 SQLite 索引。
- **Skill**：指導 AI agent 執行 `analyze --enrich`、審閱提案，以及對沒有擷取器的框架做全 AI 分析（產生快照 → 驗證 → 預覽匯入 → 檢查覆蓋缺口）。
- **CI 範本**：GitLab CI include 範本，供服務 repo 在 MR 階段預覽匯入、合併後 promote、匯入後補算向量。

### 實體與關聯

實體種類：`service`、`snapshot`、`feature`、`operation`、`schema_field`、`symbol`、`error_code`、`deployment`。每個實體都屬於一個快照與一個資料集，並帶可搜尋文字欄位 `title`、`summary`、`keywords[]`。

`symbol` 屬性：`language`、`symbol_kind`（class、interface、method、function、component、module）、`signature`、`file`、`range`（起訖行）。快照格式升為 `schema_version: 3`，不接受 v2。

| 關聯 | 起點 → 終點 | 用途 |
|---|---|---|
| `uses` | feature → operation | 功能使用哪些操作 |
| `navigates_to` | feature → feature | 功能之間的導覽 |
| `call` | operation → operation | 服務間呼叫（後端擷取器依出站 client wrapper 產生） |
| `supplies` | schema_field → operation | 回應欄位可供給另一操作的參數（`field_path` 為參數名稱）；證據方法區分 `declared` 與 `inferred` |
| `read` / `forward` / `derive` / `validate` / `deserialize` | 欄位 → 欄位 | 欄位層級影響（沿用 v1 語意） |
| `raises` | symbol → error_code | 錯誤碼定位 |
| `implements` | symbol → operation | 操作的實作位置 |
| `invokes` | symbol → symbol | 專案內函式或方法呼叫（呼叫圖供應者產生） |
| `imports` | symbol（module）→ symbol（module） | 專案內模組匯入 |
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
| `search` | 文字、模式（`hybrid` 預設／`lexical`／`semantic`）、實體種類、服務、版本選擇 | 排序後的實體摘要、命中快照、各筆命中來源；降級時標示 `degraded` |
| `find` | 實體種類、白名單屬性條件、選填文字、版本選擇 | 符合條件的實體摘要與命中快照 |
| `get` | 實體 id、版本選擇 | 實體完整內容與證據 |
| `graph` | 起點實體、關聯種類、方向、深度上限、選填版本選擇集 | 關聯路徑、各端點的快照、停止理由、覆蓋缺口 |
| `resolve_deployment` | 環境、服務、時間、可選實例或產物識別 | 快照或候選清單＋理由 |
| `export_catalog` | 消費系統 | 目錄包 v1 |

### 多樣態查詢

同一份實體＋關聯資料提供三種查詢方式，全部只經 client library 實作，CLI 與 MCP 為薄封裝：

- **混合檢索**：向量與字面各取候選，在 SQL 內以 Reciprocal Rank Fusion 合併；標題或 ID 完全相符者置頂；`keywords` 同義詞保留為加權。被嵌入文字為實體的 `title`、`summary`、`keywords` 與種類專屬描述（操作的參數名稱與回應欄位標籤、功能的用途）；只含知識描述，不含任何業務資料值。
- **結構化查詢**：每種實體公開一份可篩選屬性白名單（操作：`method`、`effect`、參數名稱與位置、回應欄位路徑；功能：`kind`、`url_template`），條件轉為 JSONB 包含查詢；不接受 jsonpath 或 SQL。
- **關聯圖**：recursive CTE 多跳追蹤，支援 `uses`、`call`、`supplies` 等關聯混合遍歷，保留循環停止、停止理由、覆蓋缺口與版本選擇集。

向量儲存與降級：

- 向量存於以「實體＋模型」為鍵的獨立資料表，記錄模型、維度與被嵌入文字的內容雜湊；每個模型一個 HNSW 部分索引；不寫進快照、不參與快照 digest。內容雜湊未變的實體跨快照沿用既有向量。
- RLS 在向量查詢同樣生效；以 pgvector iterative index scan 確保過濾後的召回數量。
- embedding 供應方不可用、或快照尚未補算時，`hybrid` 與 `semantic` 回傳字面結果並標示 `degraded: lexical_only`。

GraphQL 不在本版提供；若日後需要，只能以建立在 client library 之上的轉接層提供（與 MCP 同級），不得直連資料庫。

### 呼叫鏈擷取

- Spring 擷取器以設定的出站 client wrapper（類別與方法 → 目標服務、HTTP 方法、路由樣板引數位置）找出每個操作實作中的出站呼叫，追蹤同服務內的方法呼叫至深度上限，產生 `implements`（實作符號 → 操作）與 `call`（操作 → 上游操作）。
- 上游操作以「服務＋方法＋路由樣板」識別；上游服務尚未匯入時仍建立關聯端點，其屬性待上游快照提供。
- 動態網址、未對照的目標服務與非 HTTP 協定（RFC、訊息佇列等）記為覆蓋缺口，證據指向呼叫行。
- `supplies` 關聯來源：擷取器設定中的明確宣告（`declared`），以及欄位名稱與型別比對的推斷（`inferred`）。目錄包的 `user_select:` 參數來源只能採用 `declared`，或經消費系統審核確認的 `inferred`。

### 欄位來源與審核

- 實體的 `title`、`summary`、`keywords`、`audiences`、`effect`、`required_roles` 與關聯的 `supplies`，各自帶來源：`extracted`（程式擷取）、`declared`（維護者在程式或設定中宣告）、`ai_proposed`（AI 提案）、`reviewed`（AI 提案經 MR 審核）。
- 優先序：`declared` > `reviewed` > `extracted` > `ai_proposed`。
- **描述類**（`title`、`summary`、`keywords`）的 `ai_proposed` 立即可檢索。
- **權限類**（`audiences`、`effect`、`required_roles`、`supplies`）的 `ai_proposed` 在審核前視同未填：受眾為空、效果為 `write`、參數供給不進目錄包；RLS 與目錄包匯出器以生效值判斷。
- 查詢結果可選擇回傳欄位來源（`get` 預設回傳，`search` 以參數開啟）。

### 分析流程（`dogstack analyze`）

1. **辨識**：依 repo 內容判斷技術棧（Nuxt、Spring，日後擴充），讀取服務 repo 的擷取設定。
2. **確定性擷取**：框架擷取器產生功能、操作、欄位、`uses`、`call`、`supplies`（宣告）；呼叫圖供應者產生符號、`invokes`、`imports`、`implements`。
3. **合併覆蓋檔**：讀取服務 repo 的 `.dogstack/metadata.yaml`（只含已審核或提案的描述、同義詞、權限提案），依欄位來源優先序合併。
4. **驗證與輸出**：快照 schema 驗證、參照完整性、覆蓋缺口報告；輸出快照 JSON 供 `import`。

`--enrich`（只在維護者本機或指定 job 執行，不在一般 CI）：以 AI 找出缺少描述、同義詞或受眾的功能、操作與網址，產生或更新 `.dogstack/metadata.yaml` 提案，每筆附依據的檔案與行號；由維護者在 MR 審核後把狀態改為 `reviewed`。

全 AI 模式（沒有擷取器的框架）：由 skill 指導 AI 直接產生快照，每筆實體與關聯必須附證據，來源標為 `ai_proposed`，證據方法標為 `ai-extracted`；權限類欄位同樣在審核前不生效。

### 呼叫圖供應者

- 介面：輸入 repo checkout 與 commit，輸出符號與 `invokes`、`imports`、`implements` 候選（含檔案與行號）。
- 第一個實作：讀取 CodeGraph（`codegraph index` 產生的 `.codegraph/` SQLite），在 CI 的拋棄式 checkout 中建立索引，不寫回服務 repo。
- 供應者不可用時，快照仍可產出，並以快照層級覆蓋缺口標示「無符號層級」。

### 保留策略

- 功能、操作、欄位、`uses`、`call`、`supplies` 與其證據永久保留。
- 符號、`invokes`、`imports` 只保留於：預覽快照、各服務最新正式快照、被部署紀錄引用的快照。
- `dogstack prune` 清除其餘快照的符號層級資料，並在快照記錄「符號層級已清除」；之後的 `graph` 在這些快照上回傳 `partial_coverage` 並附停止理由。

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
- **embedding**：主接縫測試使用決定性的假供應方（同文字同向量），驗證混合檢索、降級與換模型契約；DR-A13 的品質門檻以真實模型離線評估，不放進每次 CI。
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
| DR-A13 | 以換句話說、與標題及同義詞無共同字面的合成題組做 `hybrid` 檢索 | 合成題組 Top-1 ≥ 85%、Top-5 ≥ 95%；DR-A8 題組成績不低於 `lexical` |
| DR-A14 | embedding 供應方不可用，或快照尚未補算向量 | 回傳字面結果並標示 `degraded: lexical_only`；跨受眾實體在向量路徑同樣查不到 |
| DR-A15 | 新增第二個 embedding 模型並重算 | 快照與 digest 不變；可分別以兩個模型檢索 |
| DR-A16 | 以結構化條件查「回應含指定欄位路徑的讀取操作」 | 只回傳符合者；傳入白名單外屬性被拒 |
| DR-A17 | 合成三層服務：上游操作 ← 服務 A 兩個操作 ← 服務 C 一個操作 ← 前端功能，從上游操作反向追蹤 | 逐跳回傳完整呼叫鏈與功能，每跳附證據與快照；動態網址的出站呼叫記為覆蓋缺口並出現在停止理由 |
| DR-A18 | 匯入宣告與推斷的 `supplies` 並匯出目錄包 | `graph` 可查兩者並區分證據方法；目錄包只採用宣告或已確認者 |
| DR-A19 | 對合成 Nuxt 與 Spring repo 執行 `analyze`（含覆蓋檔） | 一次產出合法快照；`declared` 優先於覆蓋檔；同 commit 重跑 digest 相同 |
| DR-A20 | 覆蓋檔只有 AI 提案的受眾與效果 | policyholder 讀者查不到該實體；目錄包不含；改為 `reviewed` 後可見 |
| DR-A21 | 以 CI 範本在合成服務 repo 跑 MR 與合併流程 | MR 產生預覽快照，合併後 promote 並補算向量；不呼叫任何 AI |
| DR-A22 | 以合成 repo 的 CodeGraph 索引產生符號層級資料，從上游操作反向追蹤 | 回傳 `call` → `implements` → `invokes` 的混合路徑，每跳附檔案與行號；供應者不可用時快照標示無符號層級 |
| DR-A23 | 對舊正式快照執行 `prune` 後查詢 | 功能與操作仍可查；符號層級查詢回 `partial_coverage` 與停止理由；被部署紀錄引用的快照不受影響 |

## Out of Scope

- 終端使用者角色的保存與授權判斷（由各消費系統負責）。
- 呼叫任何業務 API 或代理執行（Dogstack 只提供知識）。
- HTTP REST 與 GraphQL 查詢介面（只有 CLI、library、MCP；GraphQL 日後僅能以 library 轉接層加入）。
- 非 HTTP 出站呼叫（RFC、訊息佇列）的呼叫鏈擷取（本版記為覆蓋缺口）。
- 在一般 CI 中呼叫 AI 或由 AI 直接寫入資料庫（AI 只產生覆蓋檔提案，經 MR 審核）。
- snapshot-v1 資料遷移與向下相容。
- 原始日誌儲存（留在觀測平台）。
- 各服務真實擷取設定、真實快照與試點結果（留在部署端或 `local/`）。

## Further Notes

- 目錄包的 `cards[].template` 詞彙與 `llm_visible` 審核流程屬於消費系統；本規格只規定欄位存在與預設值。
- Bloodhound 與 Charlotte 的 adapter 改寫列入同一實作計畫，不留破損狀態（ADR 0001 Consequences）。
- Corgi 目前只有「提交後輪詢」；MCP Streamable HTTP 是 Corgi 已支援的工具傳輸方式。
- 智能客服以同一消費系統依用途分開授權：`assistant.catalog`（匯出目錄包）與 `assistant.planning`（agent 查詢規劃）；兩者的受眾上限相同，不得為了方便放寬。設定見[存取設定](../guides/store.md#智能客服讀者cp-assistant)。
