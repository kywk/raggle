# 分工任務（重建版）

依[實作計畫](implementation-plan.md)。每項任務可交給單一 agent 執行；交付時附對應驗收編號、執行的測試命令與輸出摘要、未完成項。只用合成資料。

## 已取代

DS-01～DS-11（snapshot-v1、SQLite 索引、KnowledgeMatrix）已被 [ADR 0001](../adr/0001-rebuild-on-postgresql-entity-relation-model.md) 取代。其語意對照：DS-A1～A3 → DR-A1～A3；DS-A4 → DR-A4；DS-A5、A7 → DR-A5、A6；DS-A8（skill 版本）沿用 Corgi 分配機制，不在本表重做；DS-A9 屬各產品。

## 任務

> 進度（2026-12-11）：DR-01～DR-15 全部完成並合併；另完成 Nuxt 間接呼叫追蹤、部署解析逐筆回傳區間與快照中繼資料、graph 版本選擇集三項擴充（分別回應 cp 目錄包、Charlotte、Bloodhound 整合需求）。

| 任務 | 內容 | 前置 | 完成條件 |
|---|---|---|---|
| DR-01 骨架 | 建立 Python 3.12 套件結構、依賴（psycopg3、MCP SDK、pytest）、Flyway 設定、拋棄式 PostgreSQL 測試 fixture；移除 v1 程式與 fixtures | 無 | `pytest` 可起一個空 DB 並跑完 migration；v1 程式已刪除 |
| DR-02 快照 schema | 定義快照 JSON schema（實體種類、關聯種類、證據、覆蓋缺口、audiences 與 effect 必填）＋驗證器＋合成快照（一個保戶網站前端、一個後端、一個內部服務） | DR-01 | 合成快照驗證通過；缺 audiences／effect、斷參照、未知 kind 各有可定位錯誤 |
| DR-03 資料表與匯入 | Flyway migration（實體、關聯、快照、部署、資料集、消費系統）；原子匯入、冪等、衝突、預覽→正式 | DR-02 | DR-A2、DR-A3 測試通過 |
| DR-04 部署解析 | 部署紀錄寫入、回滾區間、多版本候選、快照尚未就緒狀態 | DR-03 | DR-A4 測試通過 |
| DR-05 存取控管 | 消費系統綁定、資料集×用途、受眾交集、即時重驗、`no_version` 一致回應、稽核紀錄；RLS policy 與非擁有者 role；CI 寫入 role | DR-03 | DR-A5、A6、A12 通過，含以不同 DB role 直接 SQL 的越權測試 |
| DR-06 檢索 | search：pg_trgm＋keywords 精確比對＋排序；預留 embedding 欄位與 provider 介面（不啟用） | DR-05 | DR-A8：合成中文題組 Top-1 ≥ 90%，含兩字詞與同義詞 |
| DR-07 關聯查詢 | get、graph（方向、深度上限、循環停止、停止理由、覆蓋缺口）、錯誤碼 → 符號 → 證據 → 操作 | DR-05 | DR-A1、A9、A10 通過 |
| DR-08 CLI | `search`、`get`、`graph`、`resolve-deployment`、`import`、`promote`、`export-catalog`；輸出 JSON | DR-06、DR-07 | 各子命令以主接縫測試覆蓋 |
| DR-09 MCP | Streamable HTTP＋stdio；bearer 驗證；Corgi 授權 metadata → 讀者身分；過期拒絕 | DR-08 | DR-A11 通過；轉接層測試涵蓋參數對應 |
| DR-10 目錄包匯出 | 依消費系統受眾上限產出目錄包 v1（規格權威定義）；決定性排序與 digest | DR-06、DR-07 | DR-A7 通過；同輸入兩次輸出 digest 相同 |
| DR-11 Nuxt 擷取器 | 掃頁面宣告（名稱、用途、同義詞、受眾、必要角色、kind）、路由樣板、API 呼叫讀寫分類、路徑前綴對照設定、feature→operation `uses` | DR-02 | 合成 Nuxt fixture 產出與預期快照一致；無法解析的呼叫記為覆蓋缺口 |
| DR-12 Spring 擷取器 | 讀 OpenAPI JSON（操作、參數、回應欄位型別、summary）＋掃程式標註判讀寫與受眾；人工覆寫清單 | DR-02 | 合成 Spring fixture 產出與預期快照一致；以 POST 實作的查詢可由覆寫清單標為 read |
| DR-13 Skill | 撰寫 agent skill：辨識 repo 類型→選擇或產生擷取設定→產出快照→驗證→預覽匯入→回報覆蓋缺口；附兩個擷取器的使用範例 | DR-09、DR-11、DR-12 | 由 agent 依 skill 對一個未見過的合成 repo 完成預覽匯入 |
| DR-14 遷移說明 | [Bloodhound 與 Charlotte 遷移指南](../guides/consumer-migration.md)，涵蓋 client library 接入、舊介面替換與驗收 | DR-07 | 兩個 repo 的改寫任務可直接引用 |
| DR-15 驗證命令 | 補 `.agent-rules/verification.md` 的可重播驗證命令與 `.agent-rules/tracking.md` 追蹤方式 | DR-08 | 新加入的 agent 可依文件重播 DR-A1～A12 |

## 第二階段：多樣態查詢與呼叫鏈（[ADR 0003](../adr/0003-multimodal-retrieval-on-postgresql.md)）

> 進度（2026-12-16）：DR-16、DR-17、DR-18、DR-20、DR-22、DR-23 完成並合併（全套 52 passed）；DR-A13 真實模型（bge-m3）離線報告待補。
> 進度（2026-12-16 Wave 2）：DR-19、DR-21、DR-24 完成並合併（全套 55 passed，含 DR-A17、DR-A21）。
> 進度（2026-12-18）：DR-A13 真實模型（Ollama `bge-m3`，1024 維）離線評估完成：Top-1 87.5%、Top-5 100%，達門檻（[驗收命令](../../.agent-rules/verification.md#dr-a13-真實模型離線評估)）。智能客服（cowyao）已消費 DR-16～24 的成果。
> 進度（2026-12-24）：使用者授權使用 CodeGraph，DR-25、DR-26 完成（全套 67 passed，含 DR-A22、DR-A23）。CodeGraph 1.6.7 為 MIT 授權，可在 Debian 系容器安裝執行，Alpine 不行。新增遷移 V11。

| 任務 | 內容 | 前置 | 完成條件 |
|---|---|---|---|
| DR-16 向量儲存與補算 | migration：移除 `entity.embedding`、新增以模型區分的向量表與 HNSW 部分索引；`raggle embed`（批次、內容雜湊沿用、OpenAI-compatible 供應方、決定性假供應方）；pgvector ≥ 0.8 檢查 | DR-15 | DR-A15 通過 |
| DR-17 混合檢索 | `search` 新增 `mode`（hybrid 預設），SQL 內 RRF 合併、完全相符置頂、iterative scan、降級標示；合成換句話說題組 | DR-16 | DR-A13（以假供應方驗契約＋真實模型離線報告）、DR-A14 通過；DR-A8 不退步 |
| DR-18 結構化查詢 | `find`：各實體種類屬性白名單、JSONB 包含查詢、GIN 索引；CLI 與 MCP 封裝 | DR-15 | DR-A16 通過 |
| DR-19 Spring 呼叫鏈 | Spring 擷取器出站 client wrapper 設定、同服務方法追蹤、`implements` 與 `call`、動態網址與非 HTTP 覆蓋缺口；合成三層服務 fixture | DR-12 | DR-A17 通過 |
| DR-20 參數供給 | 快照 schema 新增 `supplies`；擷取器宣告設定與名稱型別推斷；目錄包 `user_select:` 只採宣告或已確認者 | DR-12、DR-10 | DR-A18 通過 |
| DR-21 文件與遷移 | 更新 search 指南、CLI／MCP 指南、Bloodhound 與 Charlotte 遷移說明（預設 hybrid、需重播時指定 lexical） | DR-17、DR-18 | 指南可重播 DR-A13～A18 |

## 第三階段：通用分析腳本、欄位來源與符號層級（[ADR 0004](../adr/0004-analysis-pipeline-deterministic-first-ai-overlay.md)）

| 任務 | 內容 | 前置 | 完成條件 |
|---|---|---|---|
| DR-22 分析協調器 | 快照 `schema_version: 3`（欄位來源、`invokes`、`imports`、symbol 屬性）；`raggle analyze`：技術棧辨識、呼叫既有 Nuxt／Spring 擷取器、合併覆蓋檔、驗證與覆蓋缺口報告 | DR-20 | DR-A19 通過 |
| DR-23 欄位來源與覆蓋檔 | 欄位來源儲存與優先序；權限類 `ai_proposed` 不生效（應用層＋RLS＋匯出器）；`.dogstack/metadata.yaml` schema；`analyze --enrich` 與 skill 改寫（提案附證據、審閱流程、全 AI 模式） | DR-22 | DR-A20 通過；skill 可在合成 repo 產生提案 |
| DR-24 CI 範本 | `ci/gitlab/raggle.gitlab-ci.yml`：MR 預覽匯入、合併後 promote、匯入後 `embed`；只用確定性步驟 | DR-22、DR-16 | DR-A21 以合成服務重播通過 |
| DR-25 呼叫圖供應者 | 供應者介面；CodeGraph SQLite 轉接（在拋棄式 checkout 建索引）；`invokes`、`imports`、`implements`；`graph` 混合走訪 | DR-22 | DR-A22 通過；授權與 CI 可用性已確認 |
| DR-26 保留策略 | `raggle prune`、快照「符號層級已清除」標示、`graph` 回 `partial_coverage` | DR-25 | DR-A23 通過 |
| DR-27 更名 | 套件、指令、環境變數與文件由 Dogstack 改為 Raggle，保留[已存資料的識別](../adr/0005-rename-to-raggle.md)，消費系統改用新名後移除相容層 | DR-24 | 全套測試通過；套件不再提供舊的匯入、指令與環境變數 |

## 平行化

- DR-11、DR-12 只依賴 DR-02，可與 DR-03～DR-09 平行。
- DR-06 與 DR-07 可平行。
- Bloodhound、Charlotte 改寫在 DR-14 後由各 repo 任務表承接。

## 待部署端決定

- 正式 PostgreSQL 與 Flyway 執行位置、CI 寫入 role 的發放方式。
- 正式 CI runner 須使用 glibc 映像並固定 CodeGraph 版本，amd64 尚未實測。`prune` 的執行身分與排程也待決定。
- 正式環境的 embedding 端點與 pgvector ≥ 0.8 可用性（本機以 Ollama `bge-m3`、1024 維評估與運行；本庫只綁定 OpenAI-compatible 介面與設定）。
- 資料集負責人、消費系統綁定與受眾上限的正式設定與審核者（含 `cp-assistant` 的 `assistant.catalog`、`assistant.planning` 授權）。

## 跨 repo 交接

智能客服（cowyao）的整體進度、環境與待決事項以 CP 後端 `docs/cowyao/handoff.md` 為準，本 repo 不另存交接。

### DR-16、DR-17 部署讀者回歸（2026-12-24）

新增批次補算逾時設定，互動查詢維持原逾時。以合成資料驗證已安裝 CLI 的讀者、
混合命中、降級、版本切換及撤權。詳見[重播步驟](../../.agent-rules/verification.md#部署讀者與版本切換重播)。
實際宿主 PATH、核准目錄及跨版本整批拒收由消費端另驗。

## 2026-12-25 部署身分分離（Charlotte CH-44）

從 46d7f8d 在 feature/service-deployer 加入 V12 與[角色切換](../guides/store.md#分離-ci-與-cd)。DR-A4、DR-A5、DR-A6 相關測試 `uv run --locked pytest -q tests/test_deployment.py tests/test_access.py` 在 PostgreSQL 16 通過 6 項，無略過。涵蓋原 CI 相容、綁定後禁寫、跨服務、唯讀與發布拒權。部署端另行配置獨立登入。
