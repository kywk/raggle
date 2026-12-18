# 實作計畫（重建版）

依[規格](../requirements/spec.md)與[架構](../architecture/overview.md)。舊計畫（階段 1a～4d、DS-01～DS-11）已被 [ADR 0001](../adr/0001-rebuild-on-postgresql-entity-relation-model.md) 取代，保留於 git 歷史；其驗收語意已併入 DR-A1～A12。

原則：不做 v1 遷移與向下相容；但同一計畫內 Bloodhound 與 Charlotte 的測試必須維持通過，不留破損狀態。

## 階段

| 階段 | 內容 | 相依 | 出口條件 |
|---|---|---|---|
| P1a 基礎 | Python 3.12 專案骨架、Flyway migration、拋棄式 PostgreSQL 測試設施、快照 schema（實體＋關聯）與驗證 | 無 | 合成快照可通過驗證；不合格快照錯誤可定位 |
| P1b 匯入與版本 | 原子匯入、冪等／衝突、預覽／正式、部署紀錄與解析 | P1a | DR-A2、A3、A4 |
| P1c 存取控管 | 消費系統綁定、資料集×用途、受眾、即時重驗、RLS、CI 寫入身分、稽核紀錄 | P1b | DR-A5、A6、A12 |
| P1d 查詢 | search（pg_trgm＋keywords）、get、graph（含停止理由）、錯誤碼定位 | P1c | DR-A1、A8、A9、A10 |
| P1e 介面 | CLI、MCP（Streamable HTTP＋stdio）、Corgi 授權 metadata 驗證 | P1d | DR-A11 |
| P2a 目錄包匯出 | 依受眾產出決定性目錄包 v1 | P1d | DR-A7 |
| P2b 參考擷取器 | Nuxt（頁面宣告與 API 呼叫）、Spring（OpenAPI＋標註）＋合成 fixtures | P1a（快照 schema） | 合成 fixtures 產出與預期快照一致 |
| P2c Skill | 指導 AI agent 對任意 repo 產生→驗證→預覽匯入快照 | P2b、P1e | 以 skill 在合成 repo 從零完成一次預覽匯入 |
| P3 消費系統改寫 | Bloodhound adapter 改走 client library；Charlotte 改用部署解析與錯誤碼定位（取代 Locator） | P1d | 兩個 repo 的既有驗收以新介面重播通過 |
| P4a 多樣態查詢 | DR-16 向量儲存、DR-17 混合檢索、DR-18 結構化查詢 | P1d | DR-A13～A16 |
| P4b 呼叫鏈與參數供給 | DR-19 Spring 出站呼叫鏈、DR-20 `supplies` | P2b | DR-A17、A18 |
| P5a 通用分析腳本 | DR-22 `analyze`、DR-23 欄位來源與覆蓋檔、DR-24 CI 範本 | P4b（DR-20） | DR-A19～A21 |
| P5b 符號層級 | DR-25 呼叫圖供應者、DR-26 保留策略 | P5a | DR-A22、A23 |

P2b 可在 P1a 完成後與 P1b～P1e 平行。P4a 與 P4b 可平行。保戶智能客服（customer-assistant）首個整合需要 DR-16、17、18、20、22、23、24；DR-19、25、26 平行進行、不阻擋該專案。P3 由各 repo 依自身任務表執行，本 repo 只負責提供穩定 client library 與遷移說明。

## 現況（2026-12-18）

- P1～P4、P5a 完成（DR-01～DR-24）。P5b（DR-25、DR-26）等 CodeGraph 授權與 CI 可安裝性確認，未開工，也不阻擋智能客服。
- 智能客服首個整合已用到 DR-16、17、18、20、22、23、24：以 `cp-assistant` 的 `assistant.catalog` 匯出目錄包、`assistant.planning` 供規劃查詢；embedding 為 Ollama `bge-m3`（1024 維）。
- 跨 repo 交接以 CP 後端 `docs/cowyao/handoff.md` 為準。

## 部署端（不在本 repo 公開）

- 各服務真實擷取設定、資料集負責人名單、消費系統綁定、受眾上限：以 MR 審核的私有設定檔維護。
- 正式 PostgreSQL、CI 寫入身分、Corgi 工具綁定：由部署方建立後，以 DR 驗收在站點重播。
