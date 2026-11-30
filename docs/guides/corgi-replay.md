# Corgi 共讀、Skill 版本與背景重播

此範例依 Corgi 的 `contracts/http-v1.md`，使用 Python 3.10 以上與合成資料。Corgi 以 Project 隔離消費端，以 `(project_id, workspace_id)` 識別 Workspace。租戶與 Project 的一對一對照由部署端維護。三個合成 Project 刻意使用相同的 Workspace ID `qa`，並各自分配 Agent。[合成設定](../../fixtures/corgi-tenants.json)

## 啟用共讀

資料擁有者核准完整快照投影，包含欄位、來源位置、跨服務參照與覆蓋缺口。矩陣逐筆列出資料集、擁有者、來源 repo、精確快照參照、可讀租戶及用途。新增快照參照須取得該筆核准。產品後端依已驗證的登入或工作負載身分建立 `ReaderScope`，由受信任的程式路徑指定用途。

| 產品 | 合成租戶 | Corgi Project／Workspace | 合成 Agent | 可讀資料集 |
|---|---|---|---|---|
| Bloodhound | `synthetic-bloodhound` | `qa-bloodhound`／`qa` | `qa-evidence-analysis` | `shared-contract`、`analysis-private` |
| Charlotte | `synthetic-charlotte` | `qa-charlotte`／`qa` | `qa-case-analysis` | `shared-contract`、`case-private` |
| LADDI | `synthetic-laddi` | `qa-laddi`／`qa` | `qa-widget-draft` | `shared-contract`、`widget-private` |

```python
from pathlib import Path

from dogstack.index import SnapshotIndex, SnapshotSelector
from dogstack.knowledge import Dataset, KnowledgeMatrix, ReaderScope, TenantBinding, knowledge_access
from dogstack.snapshot import read_json

fixture = read_json(Path("fixtures/corgi-tenants.json"))
matrix = KnowledgeMatrix(
    (TenantBinding(row["tenant_id"], row["project_id"], (row["workspace_id"],))
     for row in fixture["products"]),
    (Dataset(**row) for row in fixture["datasets"]),
)
scope = ReaderScope("synthetic-bloodhound", "qa-bloodhound", "qa", "qa-reader")
current_grants = {(scope, "evidence.replay", "synthetic/orders/v1")}
access = knowledge_access(
    scope, "evidence.replay", current_matrix=lambda: matrix,
    authorize_reader=lambda reader, purpose, version: (reader, purpose, version.snapshot_ref) in current_grants,
)

with SnapshotIndex(":memory:") as index:
    index.import_snapshot("synthetic/orders/v1", read_json(Path("fixtures/orders.snapshot.json")))
    cached_ref = SnapshotSelector("order-service", snapshot_ref="synthetic/orders/v1")
    print(index.query((cached_ref,), access=access)[0].status.value)  # complete
    current_grants.clear()
    print(index.query((cached_ref,), access=access)[0].status.value)  # no_version
```

正式接線以 `current_matrix` 讀取現行核准設定，以 `authorize_reader` 執行既有來源政策。清單查詢、已知參照、補查及快取命中的參照一律重走 `SnapshotIndex.query`。未核准、未匯入及撤權共用 `no_version`。快取可留參照或查詢條件，每次交付內容前重新查詢。事發版本查詢先由宿主依當下身分篩選部署紀錄，再對解析的參照套用相同的索引授權。使用衍生結果前可用 `evidence_is_readable` 重查原快照參照與內容摘要。

CI 的預設身分僅用於該部署核准的快照驗證及發布。自動派工維持停用，等平台、產品及身分管理者核准 CI 憑證驗證、原使用者映射、限域 consumer key 和撤銷流程後，再以正反例驗收。產品後端保管自己的 Project key，依當下驗證結果填入 `X-Gateway-User-ID`。管理配置的憑證由站點管理者另行保管。

## 固定與回退 Skill

共用來源用不同 ID 發行每版內容，例如 `dogstack.evidence.v1` 和 `dogstack.evidence.v2`。`SkillRelease.pin` 記錄 ID 和指示文字 UTF-8 位元組的 SHA-256。部署端持續保存可供歷史任務查證的版本。各 Project 使用獨立 Agent 分配，由 Corgi 保存分配修訂。合成範例由 Charlotte 獨立升版與回退。

1. 平台在目標 Agent 的 `skills` 核准所需 ID，並將 Worker 可讀的該版成品與摘要部署到位。採委派設定時，在該 Project／Workspace 的分配指定一個版本於 `customization.skills`。
2. 啟用 E2 治理時，從 `/v1/admin/projects/{project_id}/workspaces/{workspace_id}/agents/{agent_id}/drafts` 建立分配草稿。以最新的 `base_revision` 與完整分配設定預檢，依回傳的 `draft_version` 取得所需的具名核准並發布。回退從同一目標的 `/revisions/{revision}/restore` 建立草稿，經同流程發布成新修訂。
3. Worker 用 Corgi 傳來的 `Assignment.skills` 呼叫 `SkillCatalog.assigned`，核對持久化的 `SkillPin`。任務若遇上分配切換或成品內容與摘要不符，應以失敗處理。重播記錄保留實際 Skill ID、摘要及用到的 `EvidencePin`，站點可用任務診斷中的 `agent_revision` 與 `assignment_revision` 對帳。

Skill 發布及回退只改變該分配選用的 Artifact。資料集核准與即時來源授權由共讀入口判定。

## 背景送件與結果

`CorgiConsumer.agents` 依 `workspace_id` 探索 Agent。`CorgiConsumer.submit` 呼叫 `POST /v1/tasks`，由 Project key 和 `X-Gateway-User-ID` 授權，JSON 固定為 `workspace_id`、`agent_id`、`input` 及 `idempotency_key`。`input` 由產品決定，合成測試將來源修訂、Skill 與證據參照放在這一層。`CorgiConsumer.task` 以 `GET /v1/tasks/{id}` 核對回應所屬 Project、Workspace、使用者與 task ID。

| 時點 | 產品負責的動作 |
|---|---|
| 送件前 | 持久保存原身分、來源 ID 與修訂、操作 ID、Agent、完整輸入及冪等鍵。`task_idempotency_key` 可依這組 scope 和操作識別產生穩定的鍵。 |
| 重啟或回應遺失 | 若已有 `task_id` 就繼續查詢，否則在授權仍有效時以原身分、鍵和輸入重送。任何一項業務輸入需要變更時，重新建立操作並換鍵。同鍵異內容以 `409 idempotency_conflict` 處理。 |
| 收到成功 | 以 `TaskView.usable_result_ref` 核對來源修訂及當下授權。產品在 `authorize` 中核對使用者、資料來源與原證據，並在領域儲存端核對結果擁有者、格式與歸屬。套用時以交易比對目前修訂及該修訂下的有效操作。每次讀取已存結果同樣重驗授權。 |
| 停用 AI | 使用各產品既有的確定性流程。Dogstack 依同一授權重播固定的證據快照。 |

## 本機重播

```sh
python3 -B -m unittest discover -s tests -p 'test_corgi_acceptance.py' -v
```

測試用記憶體內的 HTTP 回應和 SQLite 重播三個獨立 Project。宿主重啟情境的暫存資料庫置於 `local/`。合成結果、正式站點的驗收依賴及效能量測見[交接紀錄](../tracking/handoff/corgi-ds07-11.md)。
