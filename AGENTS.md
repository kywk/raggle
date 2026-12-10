# dogstack 工作規範

維護多系統共用的軟體知識庫（PostgreSQL 上的實體＋關聯模型、五層存取控管、CLI／MCP／目錄包匯出）；公司案例保存在 local/。

用語以 [GLOSSARY](GLOSSARY.md) 為準，決策見 [docs/adr/](docs/adr/)。需求以 [規格](docs/requirements/spec.md) 為準。介面變更先讀 [架構](docs/architecture/overview.md)，排程與分工見 [實作計畫](docs/tracking/implementation-plan.md) 與 [任務](docs/tracking/tasks.md)。依工作類型載入下列細則。

重建規則：snapshot-v1 不做遷移與向下相容；權限相關改動不得放寬受眾、資料集讀者或 RLS（見 [ADR 0002](docs/adr/0002-five-layer-access-control-with-audience.md)）；改動查詢介面時須同步提供 Bloodhound 與 Charlotte 的改寫說明。

| 細則 | 用途 |
|---|---|
| [tech-stack.md](.agent-rules/tech-stack.md) | 技術選型 |
| [project-structure.md](.agent-rules/project-structure.md) | 目錄職責 |
| [tracking.md](.agent-rules/tracking.md) | 工作追蹤 |
| [verification.md](.agent-rules/verification.md) | 成果驗收 |

公開程式、文件、測試與 CI 皆須能僅用合成資料運作。真實服務名稱、內部路由、專有 SDK 映射、快照、案件日誌及試點結果留在部署端私有空間。

本機測試部署、試點設定與執行結果一律放在 repo 根目錄的 `local/` 或 `.local/`，禁止提交或以 `git add -f` 加入。包含真實輸入、產生的快照、報告、截圖與資料庫。公開的 `fixtures/` 和 `tests/` 只收可獨立重播的合成資料。提交前以 `git diff --cached --name-status` 核對清單；將檔案移出私有目錄不會使它成為公開資料。
