# 套件更名為 Raggle，保留已存資料的識別

專案由 Dogstack 更名為 Raggle。套件、指令與環境變數改為 `raggle`、`raggle-mcp` 與 `RAGGLE_*`，CI 範本與 skill 一併改名。

下列名稱屬於已存資料或其他倉庫的內容，**繼續使用舊名**：

| 名稱 | 保留原因 |
|---|---|
| 資料庫角色 `dogstack_app`、`dogstack_ci`，以及 `dogstack_` 函式與 `dogstack.` 連線設定 | 寫在已套用的遷移與 RLS policy，部署端也已授權給登入角色 |
| 擷取器 `dogstack-nuxt`、`dogstack-spring` | 屬於快照內容。改名會使同一 commit 的摘要不同，重新匯入時被視為衝突 |
| 服務倉庫的 `.dogstack/` 設定與覆蓋檔 | 由各服務保管並經 MR 審核 |

舊的 `dogstack` 匯入名稱、`dogstack`、`dogstack-mcp` 指令與 `DOGSTACK_*` 環境變數仍可使用，新舊變數並存時以 `RAGGLE_*` 為準。Bloodhound 等消費系統全部改用新名後即可移除。

## Consequences

- 安裝新版前須先移除舊的 `dogstack` 套件，否則兩個套件會爭用相同檔案。
- 不需要資料庫遷移或重建索引。
- 既有 ADR 保留決策當時的名稱。
