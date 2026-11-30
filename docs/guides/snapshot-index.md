# SQLite 快照索引與授權查詢

在專案根目錄使用 Python 3.10 以上執行。索引使用標準函式庫 `sqlite3`，由 `SnapshotIndex` 開啟專用資料庫並管理交易。每個執行緒各自開啟索引，資料庫路徑可以共用。

## 匯入與查詢

下例使用 CI 輸出的兩份 v1 快照。兩個合成服務從 `catalog` 的 `GET /items/{id}` 讀取 `items[*].sku`，各自保留讀取位置。

```python
from pathlib import Path

from dogstack.index import OperationIdentity, QueryAccess, SnapshotIndex, SnapshotSelector
from dogstack.snapshot import read_json

database = Path("local/snapshots.sqlite3")
grants = {
    ("analyst", "field-impact"): {
        ("warehouse", "synthetic/warehouse"),
        ("frontdesk", "synthetic/frontdesk"),
    },
}

def authorize(reader, purpose, snapshot):
    return (snapshot.service, snapshot.repo) in grants.get((reader, purpose), ())

access = QueryAccess("analyst", "field-impact", authorize)
upstream = OperationIdentity(
    "catalog", "http", version="v1", method="GET", route="/items/{id}"
)

with SnapshotIndex(database) as index:
    warehouse = index.import_snapshot(
        "warehouse/build/1", read_json(Path("local/warehouse.json"))
    )
    frontdesk = index.import_snapshot(
        "frontdesk/build/1", read_json(Path("local/frontdesk.json"))
    )
    results = index.query(
        (
            SnapshotSelector(warehouse.service, commit=warehouse.commit),
            SnapshotSelector(frontdesk.service, commit=frontdesk.commit),
        ),
        access=access,
        operation=upstream,
        direction="output",
        path=("items", None, "sku"),
    )
    for result in results:
        for match in result.matches:
            version = result.snapshots[0]
            print(version.service, version.commit, match.relation["evidence"])
```

`import_snapshot` 驗證格式、參照與內容摘要，並用同一筆交易寫入快照及關聯。CI 選定固定的 `snapshot_ref`，重送時沿用原參照及發布類別。同一參照若出現不同摘要或發布類別，會回報 `SnapshotConflictError`。每個新版用自己的參照完整發布，舊版保留供重播。正式環境正在使用的版本由部署紀錄決定。

`query` 依選擇器順序回傳結果。以 `commit` 查詢正式版本。PR 匯入指定 `preview=True` 並使用獨立參照，讀者以 `snapshot_ref` 精確選取。查詢比對完整的操作身分，包含提供者、協定、版本及 HTTP 方法與路由，或其他協定的操作名稱。帶上 `direction` 和 `path` 時，會精確比對關聯目標端的欄位。使用 `operation` 單獨查詢可取得操作層級與欄位層級的關聯。省略 `operation` 可取得該服務宣告的自有操作。

產品服務以通過驗證的身分與用途建立 `QueryAccess`。索引對每次查詢重新執行授權函式，交付函式明確核准的快照資訊和證據。部署端可依 repo、服務、預覽狀態和版本決定權限。儀表板消費端 探索操作時使用同一入口，實際業務資料由服務依當下身分授權。

跨產品共讀使用 `knowledge_access` 建立同一種 `QueryAccess`，把已驗證的租戶／Project／Workspace、共讀矩陣及即時來源權限一起套用。[共讀設定範例](corgi-replay.md#啟用共讀)

| 結果 | 意義 |
|---|---|
| `complete` | 所選版本可讀，並回傳符合查詢的關聯位置或操作目錄。 |
| `no_version` | 選擇器未取得可讀版本。未匯入與未獲授權共用此結果。 |
| `ambiguous_version` | 同一 commit 有多個可讀快照。用 `snapshots` 中的精確參照重查。 |
| `partial_coverage` | 所選快照有覆蓋缺口。回應附 `coverage_gaps` 及已找到的證據。 |
| `no_dependency` | 所選快照的擷取範圍完整，且沒有符合條件的關聯。其結論限於該快照。 |

## 依部署時間查詢

將讀者有權查看的 `Deployment` 紀錄交給 `resolve_deployment`。部署關聯使用匯入時的精確參照。對同一服務的可讀正式快照，解析結果會標記 `snapshot_ready=True`。以下延續上例。

```python
from datetime import datetime, timezone
from dogstack.deployments import Deployment, ResolutionStatus

deployed_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
history = (
    Deployment(
        environment="production",
        service=warehouse.service,
        release_id="warehouse-release-1",
        artifact_id="warehouse-artifact-1",
        effective_from=deployed_at,
        snapshot_ref=warehouse.snapshot_ref,
    ),
)

with SnapshotIndex(database) as index:
    resolution = index.resolve_deployment(
        history, access=access, environment="production",
        service=warehouse.service, at=deployed_at,
    )
    if resolution.status is ResolutionStatus.RESOLVED:
        chosen = resolution.candidates[0].deployment
        result, = index.query(
            (SnapshotSelector(chosen.service, snapshot_ref=chosen.snapshot_ref),),
            access=access,
            operation=upstream,
        )
        print(result.status.value, result.snapshots[0].commit)
```

部署先抵達時回傳 `pending_snapshot`，快照匯入後可用同一部署紀錄重查。並存版本回傳 `ambiguous` 及候選，可帶 `instance_id` 或 `artifact_id` 縮小範圍。回滾使用新的生效區間，指向當時重新啟用的快照。

## 重播驗收

```sh
python3 -B -m unittest discover -s tests -v
```

| 驗收 | 測試證據 |
|---|---|
| DS-A1 | 兩個消費端的同欄位使用位置分別為 warehouse 第 18 行和 frontdesk 第 7、24 行，證據保留來源與別名。 |
| DS-A2、DS-A3 | 完整新版移除關聯後可重播舊版。第二筆關聯寫入時中斷會回滾。重送同一份快照只保留一份證據。並行匯入同一參照時只有一個版本發布，較晚匯入的舊版仍依部署區間解析。 |
| DS-A4 | 以生效時間重播待補快照、並存、切換及回滾。 |
| DS-A5 | 受限 repo 回應與缺少版本相同。PR 只在精確參照查詢可選取，部署解析會維持待補狀態。 |
| DS-A6 | v1 快照保留動態路由的覆蓋缺口。未知格式匯入失敗時，已發布版本仍可查詢。 |
