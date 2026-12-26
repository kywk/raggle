# 知識儲存與受控查詢

## 配置資料庫角色

Flyway 使用資料表擁有者遷移 schema。部署端依經 MR 審核的私有設定建立資料集與角色對照。

1. 為每個資料集設定 `dataset.id` 及 `owner_id`，並透過 `service.dataset_id` 登記服務。
2. 為每個消費系統建立獨立登入角色，授予 `dogstack_app`。在 `consumer.db_role` 登記登入角色名稱，填入 Corgi Project、Workspace 與受眾上限。以 `dataset_reader` 逐一登記允許的資料集、消費系統與用途。
3. 為每個服務的 CI 建立獨立登入角色，授予 `dogstack_ci`，並在 `service.ci_role` 登記。讀取與 CI 登入角色均使用 `NOBYPASSRLS`，由部署方配置其連線資訊。

## 發布與版本選擇

- `raggle.store.import_snapshot(connection, snapshot)` 驗證後原子匯入預覽快照，回傳 `SnapshotRef`。同服務、同 Git commit 重送相同內容會取得原參照，內容相異則拋出 `SnapshotConflict`。
- `promote_snapshot(connection, service, commit)` 將預覽快照正式化。發布流程透過 `raggle.deployment.record_deployment` 記錄生效區間，透過 `end_deployment` 關閉區間。回滾寫入新區間，舊區間仍可依歷史時間查詢。
- 受控查詢預設取最新正式快照，明確傳入 commit 可查預覽。跨服務關聯的可見性依目標服務的最新正式快照判斷。目錄包來源只選正式快照中的功能與可見讀取操作。

## 消費系統接入

以消費系統自己的資料庫登入角色連線，從已驗證的呼叫身分建立 `ReaderIdentity`。每次呼叫使用閒置連線，client library 會建立讀取交易，即時檢查綁定、用途、資料集及受眾，並寫入含任務識別及命中快照的稽核紀錄。無法取得的資源一律回傳 `no_version`。

- [Bloodhound 遷移指南](consumer-migration.md#bloodhound)涵蓋操作查詢、欄位的多跳影響追蹤與型別判定。
- [Charlotte 遷移指南](consumer-migration.md#charlotte)涵蓋部署解析、錯誤碼與堆疊符號定位。

### 目錄包

以 `raggle.catalog.export_catalog(connection, reader)` 匯出目錄包 v1。匯出器依消費系統、用途與受眾上限，從每個服務的最新正式快照選取可見功能與讀取操作。來源快照以 Git commit 識別，清單只列出有內容進入目錄包的快照。目錄包格式見[規格](../requirements/spec.md#目錄包-v1權威定義)。

有參數的操作須在快照中填妥參數來源。若功能或操作需要的 `user_select` 來源操作或回應欄位不在目錄包中，匯出時也會排除該功能或操作。卡片只會對應目錄包中的操作。

CLI 提供同一份 JSON。將消費系統登入連線設為 `RAGGLE_DSN`，再傳入已設定的身分與用途。

```sh
raggle export-catalog --consumer demo-portal --purpose assist \
  --user-id demo-user --project demo-project --workspace demo-workspace
```

## 智能客服讀者（cp-assistant）

保戶智能客服（本機實驗 cowyao）以消費系統 `cp-assistant` 讀取，受眾上限只有 `policyholder`。同一個消費系統依用途分開授權，`dataset_reader` 逐一登記：

| 用途 | 使用者 | 說明 |
|---|---|---|
| `assistant.catalog` | `export-catalog` | 匯出目錄包 |
| `assistant.planning` | agent 的 `search`、`find`、參數供給查詢 | 規劃查詢步驟，只讀知識，不含業務資料值 |

- 兩種用途各自需要一筆 `dataset_reader`；缺少者依第 2 層一律回 `no_version`。授權寫入由部署端管理者執行，不放寬受眾或資料集讀者。
- 本機部署使用唯讀登入角色 `cowyao_reader`，連線字串放在 0600 私有檔，由宿主注入 agent 子程序。
- 混合檢索需要的 `RAGGLE_EMBED_*` 與補算端一致（本機為 Ollama `bge-m3`，1024 維）。
- 本機資料庫、角色與授權狀態屬私有部署，不放進本 repo；整體交接見 CP 後端 `docs/cowyao/handoff.md`。

## 分離 CI 與 CD

V12 起，每個服務可以另建只繼承 `dogstack_cd` 的獨立 LOGIN、NOBYPASSRLS 角色。先停止舊登記工作，由管理者把登入角色名稱填入 `service.cd_role`，再切換 CD 連線。Bloodhound 使用 BH_CD_DSN，Charlotte 使用 CHARLOTTE_CD_DSN。兩者沿用 record_deployment 和 end_deployment。部署角色只查自己的服務識別與部署、登記及關閉區間，不能讀快照或正式化。CI 仍可讀本服務部署，但不能再寫入。讀者與各寫入角色不可混用或交叉授予群組。

未設定的服務沿用原 CI 登記。撤權請停用登入並終止既有連線，保留綁定或換成專用停用角色。清空 cd_role 會重新授予 CI 部署寫權，僅用於明確回切。
