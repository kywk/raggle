# Dogstack 架構：知識如何從服務建置走到消費系統

需求見[規格](../requirements/spec.md)，決策見 [ADR 0001](../adr/0001-rebuild-on-postgresql-entity-relation-model.md)、[ADR 0002](../adr/0002-five-layer-access-control-with-audience.md)，用語見 [GLOSSARY](../../GLOSSARY.md)。

```mermaid
flowchart LR
    subgraph 服務 repo
      SRC[程式碼與設定] --> EX[擷取器<br/>外部產出者]
    end
    EX --> VAL[快照驗證]
    VAL -->|CI 寫入身分<br/>只寫自己的資料集| IMP[匯入器<br/>單一交易發布]
    CD[部署與回滾事件] --> IMP
    IMP --> PG[(PostgreSQL<br/>實體＋關聯<br/>pg_trgm / pgvector 預留<br/>RLS)]
    PG --> LIB[client library<br/>唯一查詢實作]
    LIB --> CLI[CLI<br/>人與 CI]
    LIB --> MCP[MCP<br/>Streamable HTTP / stdio]
    LIB --> EXP[目錄包匯出器]
    MCP -->|Corgi 工具授權| AG[Charlotte / Bloodhound / 其他 agent]
    EXP -->|MR 審核| BUN[消費系統執行期<br/>只讀目錄包]
```

## 元件

| 元件 | 職責 | 不負責 |
|---|---|---|
| 擷取器 | 從單一 repo 的固定 commit 產生快照 JSON；回報覆蓋缺口 | 寫資料庫、權限判斷 |
| 快照驗證 | JSON schema、參照完整性、受眾與 effect 必填檢查 | 語意正確性（由服務維護者負責） |
| 匯入器 | 原子發布、冪等、衝突拒絕、預覽／正式狀態、部署紀錄 | 跨資料集寫入 |
| PostgreSQL | 儲存、檢索索引、RLS 強制資料集與受眾 | 終端使用者角色 |
| client library | 查詢語意（search / get / graph / resolve_deployment / export_catalog）、應用層權限、稽核紀錄 | 呼叫業務 API |
| CLI / MCP | 參數轉換、身分建立（CLI 用設定身分，MCP 用 Corgi 授權 metadata） | 任何查詢邏輯 |
| 目錄包匯出器 | 依消費系統受眾上限，從正式快照產出決定性目錄包 | 審核（由消費系統 MR 負責） |
| Skill | 指導 AI agent 產生、驗證、預覽匯入快照 | 自動發布正式快照 |

## 資料模型

統一實體表以 `(snapshot, kind, id)` 識別，`kind` 為 `feature`、`operation`、`schema_field`、`symbol`、`error_code`；`service`、`snapshot`、`deployment`、`dataset` 為獨立控制表。每個實體帶：

- 所屬資料集、快照
- `title`、`summary`、`keywords[]`（pg_trgm 索引；兩字詞以 `keywords` 精確比對補足）
- `audiences[]`、`required_roles[]`（feature 與 operation 必填 audiences）
- 種類專屬屬性（operation 的 method、route、effect、params；feature 的 url_template、kind）
- 預留 embedding 欄位（v1 不寫入）

關聯表保存起點、終點、關聯種類、方向、欄位路徑與證據（檔案、行號或符號、擷取方法、投影、別名）。覆蓋缺口以實體或快照層級記錄。

識別規則與目錄包格式以[規格](../requirements/spec.md#目錄包-v1權威定義)為準。

## 存取控管落點

| 層 | 落點 |
|---|---|
| L1 消費系統綁定 | 設定檔（MR 審核）→ client library 建立讀者身分；MCP 由 Corgi 授權 metadata 建立 |
| L2 資料集 × 用途 | client library 檢查＋RLS policy |
| L3 受眾 | client library 過濾＋RLS policy；匯出器只取交集 |
| L4 即時重驗 | 每次查詢重讀權限設定；無權限回 `no_version`；快取參照重驗 |
| L5 RLS | 應用連線使用非擁有者 role，以 session 變數帶入消費系統、用途、受眾上限 |

寫入：每個服務的 CI role 只對自己的資料集有 INSERT；正式化（preview → release）由同一身分在合併後執行。

## 版本與部署

- 快照不可變；同一服務可同時有多個預覽快照與一個「最新正式快照」。
- 部署紀錄保存環境、服務、產物、快照參照、生效與結束時間、可選實例識別；回滾新增區間。
- 版本選擇：明確快照、最新正式、或「環境＋時間」解析。
- `graph` 重播部署時，可傳入包含起點服務的版本選擇集。跨服務端點與關聯證據使用所選快照，並存版本各自保留快照參照。同一服務內的關聯端點綁定在該關聯所屬快照。
- 版本選擇集會逐筆重驗資料集授權，任一快照無法取得即回 `no_version`。查詢交易將所選快照帶入關聯與證據的 RLS 檢查，端點仍須通過資料集與受眾控管。

## 擷取器外部化

Dogstack 核心只依賴 Python 與 PostgreSQL。參考擷取器（Nuxt、Spring）放在本 repo 的擷取器目錄，使用各自的執行環境，只用合成 fixtures 測試；各服務的真實設定（路徑前綴對照、讀寫覆寫清單）留在該服務 repo，產物留在 `local/` 或由 CI 直接上傳。

## 與 Corgi 的關係

- 需要即時檢索的 agent：Corgi 以工具綁定接 Dogstack MCP（Streamable HTTP），每次呼叫帶單次授權 metadata。
- 面向終端使用者的低延遲產品：不在執行期查 Dogstack，改用目錄包。
- Corgi 只授權工具呼叫；知識可見範圍永遠由 Dogstack 的五層控管決定。
