# Raggle

多個 AI 產品共用的軟體知識庫：記錄各服務在特定版本下有哪些功能、操作、欄位、錯誤碼與彼此關聯，每筆都附原始碼證據，並依「消費系統＋用途＋受眾」控管可見範圍。

專案原名 Dogstack，舊的匯入名稱、指令與環境變數已移除，請依[更名步驟](docs/guides/consumer-migration.md)改用新名。資料庫角色等[已存識別](docs/adr/0005-rename-to-raggle.md)維持不變。

> snapshot-v1（SQLite、只用標準庫）已由 [ADR 0001](docs/adr/0001-rebuild-on-postgresql-entity-relation-model.md) 取代，v1 程式與文件已移除，不做遷移與向下相容。快照採用 PostgreSQL 上的實體與關聯模型。

## 現況

- DR-01～DR-27 完成，全套測試 67 passed（含 DR-A17、DR-A21～A23）。`analyze` 以 CodeGraph 補上[符號層級](docs/guides/snapshots.md#符號層級)，`prune` [清除舊版符號](docs/guides/cli.md#清除舊版符號)。
- 檢索預設 `hybrid`（RRF 合併向量與字面）。embedding 以 OpenAI-compatible 供應方補算；本機評估與智能客服實驗使用 Ollama 的 `bge-m3`（1024 維）。DR-A13 真實模型離線結果：Top-1 87.5%、Top-5 100%，見[驗收命令](.agent-rules/verification.md#dr-a13-真實模型離線評估)。
- 智能客服實驗（cowyao）已把 Raggle 當作唯一知識來源：以消費系統 `cp-assistant` 讀取，用途 `assistant.catalog` 匯出目錄包、`assistant.planning` 供 agent 規劃查詢，受眾上限 policyholder。細節見[存取設定](docs/guides/store.md#智能客服讀者cp-assistant)。
- 跨 repo 交接與整體進度以 CP 後端 `docs/cowyao/handoff.md` 為準，本 repo 不另存交接紀錄。

## 本機開發

使用 Python 3.12 以上與 `uv`。資料庫測試需要 PostgreSQL 16 以上，將 `RAGGLE_TEST_DSN` 設為測試叢集的維護連線。存取控管測試用管理角色建立拋棄式資料庫與測試角色，再以 `SET SESSION AUTHORIZATION` 切換成測試角色。

```sh
uv sync
uv run pytest tests/test_migrations.py
```

`db_dsn` fixture 為每個測試建立獨立資料庫，依版本順序套用 `db/migrations/` 的 SQL，並在測試結束後刪除該資料庫。未設定 `RAGGLE_TEST_DSN` 時，使用該 fixture 的測試會略過。

正式環境從專案根目錄執行 Flyway CLI。Flyway 讀取 `flyway.toml`，請由部署端設定 `FLYWAY_URL`（JDBC URL）、`FLYWAY_USER` 與 `FLYWAY_PASSWORD`，再以有權建立資料表及群組角色的管理身分執行 `flyway migrate`。可先由叢集管理員建立 `dogstack_app` 與 `dogstack_ci` 兩個 `NOLOGIN NOBYPASSRLS` 群組角色。

## 文件入口

| 文件 | 內容 |
|---|---|
| [GLOSSARY.md](GLOSSARY.md) | 用語 |
| [docs/requirements/spec.md](docs/requirements/spec.md) | 規格、目錄包 v1 權威定義、驗收 DR-A1～A12 |
| [docs/architecture/overview.md](docs/architecture/overview.md) | 架構、資料模型、存取控管落點 |
| [docs/adr/](docs/adr/) | 架構決策 |
| [docs/tracking/implementation-plan.md](docs/tracking/implementation-plan.md) | 階段計畫 |
| [docs/tracking/tasks.md](docs/tracking/tasks.md) | 分工任務與進度 |
| [docs/guides/snapshots.md](docs/guides/snapshots.md) | 快照格式、參照與驗證 |
| [docs/guides/store.md](docs/guides/store.md) | 資料庫角色、快照發布與受控查詢 |
| [docs/guides/search.md](docs/guides/search.md) | 文字檢索、版本選擇與消費系統改寫 |
| [docs/guides/release.md](docs/guides/release.md) | MCP 手動發布、離線預檢、健康驗收與回復 |
| [docs/guides/mcp.md](docs/guides/mcp.md) | MCP 工具、傳輸及 Corgi 授權 |
| [docs/guides/cli.md](docs/guides/cli.md) | CLI 子命令、向量補算與走訪 |
| [docs/guides/consumer-migration.md](docs/guides/consumer-migration.md) | Bloodhound 與 Charlotte 遷移指南 |
| [skills/raggle-snapshot/SKILL.md](skills/raggle-snapshot/SKILL.md) | 由 agent 擷取、驗證及預覽匯入服務快照 |

## 消費系統

| 消費系統 | 用途 |
|---|---|
| 保戶智能客服（customer-assistant；本機實驗為 cowyao，消費系統 `cp-assistant`） | 匯出目錄包（`assistant.catalog`）；agent 以 `search`／`find`／參數供給規劃查詢（`assistant.planning`） |
| Charlotte | 事發版本解析、錯誤碼 → 符號 → 原始碼位置 |
| Bloodhound | 操作與欄位層級的多跳影響追蹤 |
| 業務員／內部人員智能客服（規劃中） | 以各自受眾匯出目錄包 |

## 模組所有權

Raggle 擁有知識模型、匯入、存取控管、查詢與目錄包匯出。各產品擁有自己的業務流程、終端使用者身分與角色、目錄包審核。各服務擁有自己的擷取設定。知識可見不等於可呼叫：呼叫 API 的權限永遠由各後端決定。

公開範例只用合成服務與資料；真實服務名稱、路由、快照與試點結果留在部署端或 `local/`。

## 授權

Copyright 2026 yu-zhi.chen。以 [Apache License 2.0](LICENSE) 授權，散布時請保留 [NOTICE](NOTICE)。
