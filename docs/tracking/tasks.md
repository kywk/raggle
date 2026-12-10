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

## 平行化

- DR-11、DR-12 只依賴 DR-02，可與 DR-03～DR-09 平行。
- DR-06 與 DR-07 可平行。
- Bloodhound、Charlotte 改寫在 DR-14 後由各 repo 任務表承接。

## 待部署端決定

- 正式 PostgreSQL 與 Flyway 執行位置、CI 寫入 role 的發放方式。
- 資料集負責人、消費系統綁定與受眾上限的正式設定與審核者。
