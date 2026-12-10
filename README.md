# Dogstack

多個 AI 產品共用的軟體知識庫：記錄各服務在特定版本下有哪些功能、操作、欄位、錯誤碼與彼此關聯，每筆都附原始碼證據，並依「消費系統＋用途＋受眾」控管可見範圍。

> **重建中**：snapshot-v1（SQLite、只用標準庫）已由 [ADR 0001](docs/adr/0001-rebuild-on-postgresql-entity-relation-model.md) 取代，改為 PostgreSQL 上的實體＋關聯模型；不做遷移與向下相容。`docs/guides/` 下的 v1 指南與 `docs/tracking/handoff/` 為歷史紀錄，待重建完成後改寫或移除。

## 文件入口

| 文件 | 內容 |
|---|---|
| [GLOSSARY.md](GLOSSARY.md) | 用語 |
| [docs/requirements/spec.md](docs/requirements/spec.md) | 規格、目錄包 v1 權威定義、驗收 DR-A1～A12 |
| [docs/architecture/overview.md](docs/architecture/overview.md) | 架構、資料模型、存取控管落點 |
| [docs/adr/](docs/adr/) | 架構決策 |
| [docs/tracking/implementation-plan.md](docs/tracking/implementation-plan.md) | 階段計畫 |
| [docs/tracking/tasks.md](docs/tracking/tasks.md) | 分工任務 |

## 消費系統

| 消費系統 | 用途 |
|---|---|
| 保戶智能客服（customer-assistant） | 匯出目錄包：功能導覽與可查詢的讀取操作 |
| Charlotte | 事發版本解析、錯誤碼 → 符號 → 原始碼位置 |
| Bloodhound | 操作與欄位層級的多跳影響追蹤 |
| 業務員／內部人員智能客服（規劃中） | 以各自受眾匯出目錄包 |

## 模組所有權

Dogstack 擁有知識模型、匯入、存取控管、查詢與目錄包匯出。各產品擁有自己的業務流程、終端使用者身分與角色、目錄包審核。各服務擁有自己的擷取設定。知識可見不等於可呼叫：呼叫 API 的權限永遠由各後端決定。

公開範例只用合成服務與資料；真實服務名稱、路由、快照與試點結果留在部署端或 `local/`。
