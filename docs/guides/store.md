# 知識儲存與受控查詢

## 配置資料庫角色

Flyway 使用資料表擁有者遷移 schema。部署端依經 MR 審核的私有設定建立資料集與角色對照。

1. 為每個資料集設定 `dataset.id` 及 `owner_id`，並透過 `service.dataset_id` 登記服務。
2. 為每個消費系統建立獨立登入角色，授予 `dogstack_app`。在 `consumer.db_role` 登記登入角色名稱，填入 Corgi Project、Workspace 與受眾上限。以 `dataset_reader` 逐一登記允許的資料集、消費系統與用途。
3. 為每個服務的 CI 建立獨立登入角色，授予 `dogstack_ci`，並在 `service.ci_role` 登記。讀取與 CI 登入角色均使用 `NOBYPASSRLS`，由部署方配置其連線資訊。

## 發布與版本選擇

- `dogstack.store.import_snapshot(connection, snapshot)` 驗證後原子匯入預覽快照，回傳 `SnapshotRef`。同服務、同 Git commit 重送相同內容會取得原參照，內容相異則拋出 `SnapshotConflict`。
- `promote_snapshot(connection, service, commit)` 將預覽快照正式化。發布流程透過 `dogstack.deployment.record_deployment` 記錄生效區間，透過 `end_deployment` 關閉區間。回滾寫入新區間，舊區間仍可依歷史時間查詢。
- 受控查詢預設取最新正式快照，明確傳入 commit 可查預覽。跨服務關聯的可見性依目標服務的最新正式快照判斷。目錄包來源只選正式快照中的功能與可見讀取操作。

## 消費系統接入

以消費系統自己的資料庫登入角色連線，從已驗證的呼叫身分建立 `ReaderIdentity`。每次呼叫使用閒置連線，client library 會建立讀取交易，即時檢查綁定、用途、資料集及受眾，並寫入含任務識別及命中快照的稽核紀錄。無法取得的資源一律回傳 `no_version`。

### Bloodhound

用 `dogstack.read.get(connection, reader, service=service, kind="operation", entity_id=operation_id, commit=commit)` 取代快照檔直讀。`entities` 內含完整屬性及可見的原始碼證據。重用已保存的參照前，以相同服務、實體識別與 commit 重查。

- 查詢使用某操作的功能或呼叫它的操作時，呼叫 `dogstack.graph.graph` 並傳入相同的實體參數、`direction="incoming"` 及 `relation_kinds=("uses", "call")`。
- 追蹤欄位的消費者時，傳入 `field_path`、`direction="outgoing"`、`max_depth` 及 `relation_kinds=("read", "forward", "derive", "validate", "deserialize")`。欄位型別在 `nodes[].entity["attributes"]["type"]`，欄位路徑、投影與別名可從關聯及證據取得。
- `max_depth` 預設為 1，可設為 0 至 16。每條路徑標記 `leaf`、`cycle` 或 `depth_limit`。循環路徑保留回到已造訪節點的最後一筆關聯。
- `status` 為 `partial_coverage` 時，保留已找到的路徑並呈現 `coverage_gaps` 與停止理由。達到深度上限時也回傳 `partial_coverage`。`no_dependency` 表示在此次授權、版本及關聯篩選下沒有相依，且所走訪的範圍未回報缺口。起點不可用時回傳 `no_version`。

### Charlotte

先呼叫 `dogstack.deployment.resolve_deployment`，傳入環境、服務、事發時間及選填的實例或產物。部署紀錄已登記但快照還未正式化時會回傳 `snapshot_not_ready`。同時命中多個 commit 時，保留 `ambiguous_version` 與候選，待確認後再傳入 commit。

以 `dogstack.graph.locate_error(connection, reader, service=service, code=error_code, commit=commit)` 取代 Locator。從 `raises` 關聯讀取拋出錯誤的符號與檔案行號，從同一路徑的 `implements` 取得可能拋出錯誤的操作。`nodes` 提供符號與操作的細節。若手上只有堆疊符號，呼叫 `dogstack.read.get` 並傳入 `kind="symbol"`、`symbol=stack_symbol` 及已解析的 commit。

### 目錄包

以 `dogstack.catalog.export_catalog(connection, reader)` 匯出目錄包 v1。匯出器依消費系統、用途與受眾上限，從每個服務的最新正式快照選取可見功能與讀取操作。來源快照以 Git commit 識別，清單只列出有內容進入目錄包的快照。目錄包格式見[規格](../requirements/spec.md#目錄包-v1權威定義)。

有參數的操作須在快照中填妥參數來源。若功能或操作需要的 `user_select` 來源操作或回應欄位不在目錄包中，匯出時也會排除該功能或操作。卡片只會對應目錄包中的操作。

CLI 提供同一份 JSON。將消費系統登入連線設為 `DOGSTACK_DSN`，再傳入已設定的身分與用途。

```sh
dogstack export-catalog --consumer demo-portal --purpose assist \
  --user-id demo-user --project demo-project --workspace demo-workspace
```
