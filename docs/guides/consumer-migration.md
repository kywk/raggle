# Bloodhound 與 Charlotte 遷移指南

| 舊入口 | PostgreSQL client library |
|---|---|
| Bloodhound 直接讀快照 JSON、`scope.json` | 擷取器以 `snapshot-v3` 交付合成快照，`bloodhound_report` 與分析器用 `raggle.read.get`、`raggle.graph.graph` 查詢 |
| Charlotte `SnapshotIndex`、接受部署清單的 `resolve_deployment`、直接查詢部署與快照表 | `DogstackResolver` 用 `raggle.deployment.resolve_deployment` 取得部署區間、標籤、`SnapshotRef` 與快照中繼資料 |
| Charlotte `Locator` | 錯誤碼用 `raggle.graph.locate_error`，堆疊符號用 `raggle.read.get` |

## 由 dogstack 改用 raggle

先移除舊的 `dogstack` 套件再安裝新版。將 `dogstack.*` 匯入改為 `raggle.*`，`DOGSTACK_*` 改為 `RAGGLE_*`，指令改為 `raggle`。查詢介面與回傳格式不變。舊名已不再接受，未改用的消費系統會在匯入或讀取設定時失敗。資料庫角色等[已存識別](../adr/0005-rename-to-raggle.md)維持不變。

## 登記並匯入合成資料集

以下範例使用 Python 3.12 以上。在 Raggle repo 根目錄執行 `uv sync`，以 `uv run python` 執行範例。消費系統在自己的 Python 專案安裝同一版 `raggle` 套件。本機可用 `uv add --editable /path/to/raggle` 接上 checkout。

先在本機合成測試資料庫執行 Flyway migration。部署端管理者建立資料集、服務、消費系統與資料集讀者。以下角色名稱與資料皆為合成範例，登入連線資訊由測試部署提供。[資料庫角色設定](store.md#配置資料庫角色)

```sql
CREATE ROLE demo_bh_reader LOGIN NOBYPASSRLS;
CREATE ROLE demo_ch_reader LOGIN NOBYPASSRLS;
GRANT dogstack_app TO demo_bh_reader, demo_ch_reader;

CREATE ROLE demo_api_ci LOGIN NOBYPASSRLS;
CREATE ROLE demo_web_ci LOGIN NOBYPASSRLS;
CREATE ROLE demo_review_ci LOGIN NOBYPASSRLS;
GRANT dogstack_ci TO demo_api_ci, demo_web_ci, demo_review_ci;

INSERT INTO dataset (id, owner_id) VALUES
    ('demo-impact', 'demo-impact-owner'),
    ('demo-diagnosis', 'demo-diagnosis-owner');
INSERT INTO service (id, dataset_id, ci_role) VALUES
    ('demo-claims-api', 'demo-impact', 'demo_api_ci'),
    ('demo-policyholder-web', 'demo-impact', 'demo_web_ci'),
    ('demo-claims-review', 'demo-diagnosis', 'demo_review_ci');
INSERT INTO consumer (id, project_id, workspace_id, audiences, db_role) VALUES
    ('demo-bloodhound', 'demo-bh-project', 'demo-bh-workspace',
     ARRAY['policyholder', 'staff'], 'demo_bh_reader'),
    ('demo-charlotte', 'demo-ch-project', 'demo-ch-workspace',
     ARRAY['staff'], 'demo_ch_reader');
INSERT INTO dataset_reader (dataset_id, consumer_id, purpose) VALUES
    ('demo-impact', 'demo-bloodhound', 'impact-analysis'),
    ('demo-diagnosis', 'demo-bloodhound', 'impact-analysis'),
    ('demo-diagnosis', 'demo-charlotte', 'incident-analysis');
```

本例授權 Bloodhound 跨兩個資料集追蹤欄位，Charlotte 只讀 `demo-diagnosis`。各產品的整合測試應依案例所需登記資料集與用途。使用服務自己的 CI 登入角色驗證、匯入及正式化快照。`import_snapshot` 內建格式與參照驗證，兩個消費系統的 CLI 驗收使用 DR-08 的命令。[快照格式與驗證](snapshots.md)

先在具備 pgvector ≥ 0.8 的叢集套用 [Flyway migrations](../../db/migrations/) 至最新版本，再更新伺服器與 client library。設定下列範例所用的三個 CI 連線環境變數，對應前述 `demo_api_ci`、`demo_web_ci`、`demo_review_ci`。Charlotte 的合成部署紀錄以 `demo-claims-review` 示範並存、待正式化與回滾。部署流程有發布標籤時，傳入 `record_deployment(release=...)`。

```python
from datetime import UTC, datetime
from os import environ
from pathlib import Path

import psycopg

from raggle.deployment import record_deployment
from raggle.snapshot import read_json
from raggle.store import import_snapshot, promote_snapshot

fixtures = {
    "demo-claims-api": "RAGGLE_DEMO_API_CI_DSN",
    "demo-policyholder-web": "RAGGLE_DEMO_WEB_CI_DSN",
    "demo-claims-review": "RAGGLE_DEMO_REVIEW_CI_DSN",
}
for service, dsn in fixtures.items():
    snapshot = read_json(Path("fixtures") / f"{service}.snapshot.json")
    with psycopg.connect(environ[dsn], autocommit=True) as connection:
        ref = import_snapshot(connection, snapshot)
        promote_snapshot(connection, ref.service, ref.commit)

        if service == "demo-claims-review":
            next_ref = import_snapshot(connection, snapshot | {"commit": "b" * 40})
            first, rollout, cutover, rollback = (
                datetime(2026, 1, day, tzinfo=UTC) for day in range(1, 5)
            )
            target = {"service": service, "environment": "demo-stage"}
            record_deployment(
                connection, **target, artifact="demo-stable", commit=ref.commit,
                instance="one", started_at=first, ended_at=cutover, release="demo-v1",
            )
            record_deployment(
                connection, **target, artifact="demo-next", commit=next_ref.commit,
                instance="two", started_at=rollout, ended_at=rollback, release="demo-v2",
            )
            record_deployment(
                connection, **target, artifact="demo-stable", commit=ref.commit,
                instance="two", started_at=rollback, release="demo-v1",
            )
```

## 從 Corgi 工具授權建立讀者身分

以 [Raggle MCP](mcp.md) 接入 Corgi 時，由 MCP 伺服器驗證轉接器 bearer 並讀取每次工具呼叫的授權。直接使用 client library 的產品轉接層須先驗證轉接器身分與該次工具授權，從 metadata 的 `user_id`、`project_id`、`workspace_id`、`task_id`、`expires_at` 建立 `ReaderIdentity`。下例假設授權欄位已驗證，且期限已解析成含時區的 `datetime`。消費系統、用途與資料庫連線由伺服器端固定，使用的用途須與 `dataset_reader.purpose` 相同。

```python
from datetime import UTC, datetime

from raggle.access import ReaderIdentity


def reader_from_grant(grant, *, consumer, purpose):
    expires_at = grant.get("expires_at")
    if (
        not isinstance(expires_at, datetime)
        or expires_at.utcoffset() is None
        or expires_at <= datetime.now(UTC)
    ):
        raise PermissionError("工具授權無效")
    return ReaderIdentity(
        consumer=consumer,
        purpose=purpose,
        user_id=grant["user_id"],
        project=grant["project_id"],
        workspace=grant["workspace_id"],
        task_id=grant["task_id"],
        expires_at=expires_at,
    )
```

Bloodhound 用 `demo_bh_reader` 連線，指定 `demo-bloodhound` 與 `impact-analysis`。Charlotte 用 `demo_ch_reader`，指定 `demo-charlotte` 與 `incident-analysis`。下文的 `connection` 為各自登入角色的閒置 `psycopg.Connection`，例如以 `psycopg.connect(dsn, autocommit=True)` 開啟。`reader` 為該次授權建立的 `ReaderIdentity`。client library 每次開啟讀取交易，重驗綁定、用途、期限、資料集和受眾，並記錄稽核。[五層存取控管](../adr/0002-five-layer-access-control-with-audience.md)

## Bloodhound

**BH-11 擷取器。** 將 Java 擷取結果輸出為 `snapshot-v3`。以 `{service}:{METHOD} {route_template}` 識別操作，為操作填 `effect` 與 `audiences`。將欄位輸出成 `schema_field`（`operation_id`、`direction`、`path`、`type`），為可查詢的欄位也標記受眾。跨服務關聯的端點填入 `service`，各筆證據保留檔案、行號或符號。欄位消費關聯從來源欄位指向消費端欄位，保留投影與別名。以 CLI `import`、`promote` 重播 A–H，並用 `graph` 查回案例 A 的消費關聯及證據行號。[Spring 擷取器範例](../../extractors/spring/README.md)

**BH-12 影響查詢。** 從 `bloodhound_report` adapter 與分析器移除快照 JSON、`scope.json` 與舊索引讀取。先取起點操作，已知版本時傳入完整 commit，省略時取最新正式快照。若輸入是文字，可先用 `search` 指定 `kind="operation"`，取得操作 ID 及 `snapshot.commit`。只傳 `commit` 時會固定起點服務，跨服務端點依預設版本規則解析。[文字檢索](search.md)

重播部署時，依下方 CH-11 用相同環境與時間解析每個涉及的服務。確認各服務的候選都有可用快照後，將各次解析的 `candidate.snapshot` 合併為清單，傳入 `graph(versions=snapshots)`。已知 commit 時也可直接傳入 `{service: commit}`，並存版本可用陣列。選擇集須包含起點服務，走訪範圍以集合中的服務與快照為限。`versions` 與 `commit` 擇一使用。保留各路徑的起點、端點與關聯所屬快照，讓報告可辨識每個並存版本。所選快照缺失、尚未就緒或無權讀取時，回傳 `no_version`。

```python
from raggle.graph import graph
from raggle.read import get

request = {
    "service": "demo-claims-api",
    "kind": "operation",
    "entity_id": "demo-claims-api:GET /demo/claims/{claimId}",
}
operation = get(connection, reader, **request)
if operation.status == "complete":
    pinned = request | {"commit": operation.snapshot.commit}
    callers = graph(
        connection, reader, **pinned,
        direction="incoming", relation_kinds=("uses", "call"),
    )
    consumers = graph(
        connection, reader, **pinned, field_path="status", max_depth=6,
        direction="outgoing", relation_kinds=("read", "forward", "derive", "validate", "deserialize"),
    )
```

合成範例的 `call` 與 `forward` 均附 `demo/ReviewController.java` 第 21 行證據，`forward` 將 `status` 投影為 `caseState`。要查使用搜尋操作的前端功能，可用 `demo-claims-api:POST /demo/claims/search` 作為起點查入向 `uses`，取得第 19 行證據。關聯證據在 `paths[].relations[].evidence`，一般路徑的 `stop_reason` 為 `leaf`、`cycle` 或 `depth_limit`。單次查詢最多 5000 條路徑，超過時以 `path_limit` 結束並回 `partial_coverage`。循環路徑保留回到已走訪節點的最後一筆關聯。深度預設為 1，可設為 0 至 16。

查詢包含 `call` 時，Bloodhound 以 `direction="incoming"`、`relation_kinds=("call", "uses")` 和至少 3 跳追蹤三層服務到前端。已知路徑會保留，另以截至缺口操作的路徑標示 `dynamic_url`、`unmapped_service`、`non_http`、`ambiguous_method` 或 `call_depth`。查詢需要符號層級而快照沒有時，路徑以 `symbols_unavailable` 或 `symbols_pruned` 結束，並附快照層級的缺口。只查 `uses`、`call` 等關聯時不受影響。起點本身有缺口時，這條路徑的關聯陣列可為空。用操作與快照對照 `coverage_gaps[].scope`，可取得同類缺口的各筆行號證據。

Charlotte 讀取 `graph` 時，遇到上述停止理由應保留 `partial_coverage`，只列出已確認的功能，並提示尚有無法解析的呼叫。已知路徑的 `leaf` 只表示該分支走完。

**BH-13 欄位型別。** 從 `nodes[].entity["attributes"]` 取欄位的 `operation_id`、`direction`、`path` 與 `type`，用 `nodes[].evidence` 和快照參照說明判定依據。Raggle 的 `type` 是字串，擷取器與分析器須約定能保存列舉值的表示法，例如 `enum:["closed","pending"]`。擷取結果若只有 `string`，列舉值相容性應標為未知。新增至少兩個合成案例，例如型別未變且相容，以及新增下游無法接受的列舉值，分別核對判定與證據。

**BH-14 整合驗收。** 以本機 PostgreSQL 重播 A–H 及 BH-13 案例，讓 `fixtures/bh-10/verify.py` 走 client library。依下方的存取控管驗收重播跨租戶、撤權及無權限情境，跑既有測試並在 Bloodhound devlog 記錄命令、耗時與結果。

## Charlotte

**CH-10 合成資料。** 把 C1–C9 的快照、部署區間、符號、錯誤碼、關聯與證據放入合成資料集，依前面的範例登記 Charlotte、用途與資料集讀者。CLI 以 `import`、`promote` 發布快照，`resolve-deployment` 驗證 C4 回滾與並存。C1 可由已知錯誤碼實體 ID 用 `graph` 查入向 `raises`，再以命中的符號查出向 `implements` 和 `defined_in`。Python client 的 `locate_error` 可直接用錯誤碼值完成定位。部署紀錄由寫入端用 `record_deployment` 登記。

**CH-11 事發版本。** `DogstackResolver` 傳入環境、服務、含時區的事發時間，以及觀測資料中已確認的 `instance` 或 `artifact`。用 `DeploymentResolution.candidates` 取代直接讀取部署與快照表的 RLS 查詢。每筆候選對應一筆部署紀錄，提供 `started_at`、`ended_at`、`instance`、`artifact` 及 `release`。有效區間為 `[started_at, ended_at)`，`ended_at` 為空值時持續生效。未填的 `instance` 或 `release` 為空值，回滾新增一段指向舊 commit 的區間。`artifacts` 仍列出該 commit 在本次查詢命中的產物，可用 `artifact` 取得該筆部署的產物。

候選的 `snapshot` 提供既有的 `SnapshotRef`。`snapshot_metadata` 提供 `service`、`repo`、`commit`、`snapshot_ref`、`content_digest` 和 `extractor` 的 `name`、`version`。`snapshot_ref` 採用與目錄包一致的 commit 表示法。快照待就緒時，`snapshot` 與 `snapshot_metadata` 都是 `None`。Python 的區間時間為含時區的 UTC `datetime`，CLI 和 MCP 的 JSON 以 ISO 8601 字串表示，空值為 `null`。每次解析都會重驗權限並寫入稽核。

| `status` | 轉接層處理 | 合成重播（UTC） |
|---|---|---|
| `complete` | 所有候選對應同一個已正式化的 commit。以 `snapshot.commit` 固定後續查詢，部署細節取自各筆候選。 | 2026-01-01 選到初版，01-04 回滾後仍選初版。 |
| `ambiguous_version` | 傳回候選及 `reason`；補上實例或產物識別後重查。 | 01-02 兩版並存，`reason` 為 `multiple_active_versions`。 |
| `snapshot_not_ready` | 呈現該版本快照待就緒，待正式化後用相同條件重查。 | 01-02 指定 `instance="two"` 時，可取得部署區間及 commit，快照欄位為 `None`。 |
| `no_version` | 統一回報無可用版本，不使用預設最新版本繼續調查。 | 指定未命中的實例或事發時間，或該讀者無權讀取。 |

**CH-12 錯誤碼與堆疊定位。** 移除 `Locator` 型別、設定與 fixtures 的定位段落。使用事發版本查詢，從 `raises` 關聯的來源找拋出錯誤的符號與證據，從該路徑中的 `implements` 找可能拋出錯誤的操作，從 `defined_in` 或節點的 `evidence` 取得原始碼位置。只有堆疊符號時，使用 `get(kind="symbol", symbol=...)` 精確比對符號屬性。

```python
from datetime import UTC, datetime

from raggle.deployment import resolve_deployment
from raggle.graph import locate_error
from raggle.read import get

resolution = resolve_deployment(
    connection, reader, environment="demo-stage", service="demo-claims-review",
    at=datetime(2026, 1, 4, tzinfo=UTC),
)
if resolution.status == "complete":
    metadata = resolution.candidates[0].snapshot_metadata
    version = {"service": metadata.service, "commit": metadata.commit}
    location = locate_error(connection, reader, **version, code="DEMO_CLAIM_NOT_FOUND")
    stack = get(
        connection, reader, **version, kind="symbol", symbol="demo.ReviewController#getSummary",
    )
```

範例的 `raises` 證據位於 `demo/ReviewController.java` 第 23 行，`implements` 指向 `demo-claims-review:GET /demo/review/claims/{claimId}`。以 `rg Locator charlotte/ tests/` 檢查移除結果，逐案比對 C1–C6 定位摘要。回應為 `partial_coverage` 時，呈現已讀到的證據，並把 `coverage_gaps` 與路徑停止理由列進報告。

若已有錯誤碼實體 ID，可用 `graph(kind="error_code", entity_id=..., direction="incoming", relation_kinds=("raises",), versions=resolution)`，一次取得該服務所有可用候選快照的定位路徑。若要繼續走訪其他服務，將相同事發時間各次解析的候選快照合併後傳入 `versions`，用路徑上的快照參照標記證據版本。

**CH-13 與 CH-14 授權及整合驗收。** 用上述 Corgi 授權建立固定用途的讀者身分。以本機 PostgreSQL 和合成資料集重播 C1–C9，包含 C9 與下方存取控管驗收。C4 逐欄比對改寫前後的輸出，分別驗證精確版本、並存、回滾、快照尚未正式化。跑既有測試，並在 Charlotte devlog 記錄命令與結果。

## 結果與存取控管驗收

- 同一查詢的資源不存在或無權讀取時，client library 都回 `no_version`，附空結果。部署解析的 `reason` 也一律為 `no_version`。轉接層對這兩種結果使用相同的狀態與回應內容，並停止交付先前保存的證據。
- `no_dependency` 表示起點可讀，查詢涵蓋的範圍沒有已知缺口，也沒有匹配的關聯。`partial_coverage` 表示有涵蓋缺口或路徑因深度上限中止，仍可交付已查到的證據並註明限制。
- 先用兩套合成 Project／Workspace 和各自的資料庫登入角色各做一次成功查詢，再交換另一套身分，確認跨租戶綁定會被拒絕。另以 Charlotte 查詢未授權的 `demo-impact` 實體，與不存在的服務或實體逐欄比對回應。共用資料集以明列的用途授權，亦須測試相同身分改用未授權的用途。
- 以資料集管理者撤銷某筆 `dataset_reader`，使用相同讀者、連線及已保存的 commit 或證據參照重查，確認下一次查詢即回 `no_version`。產品可以保存查詢條件與參照，交付或重用證據前要經相同查詢重新授權。另以過期的 Corgi 授權重播，預期轉接層拒絕工具呼叫。

## Bloodhound 與 Charlotte 的檢索模式

兩者呼叫 `raggle.search.search` 預設改用 `mode="hybrid"`，共用 [embed 設定](cli.md#匯入後補算向量)。
Bloodhound 重播影響分析、Charlotte 重播事件定位時，請固定 service、commit 並傳
`mode="lexical"`（CLI 用 `--mode lexical`，MCP 傳 `mode`）。讀取命中的 `sources`
辨識字面與向量來源。若 `degraded == "lexical_only"`，請保留降級標示。

沿用前面 BH-12 的 `operation` 或 CH-12 的 `resolution`，在各自的連線及授權下重播。Bloodhound 固定報告中的操作版本，跨服務走訪另傳 `versions`。Charlotte 只在事發版本唯一且就緒後搜尋，保留原本的錯誤碼與符號精確定位流程。

```python
from raggle.search import search

# Bloodhound
if operation.status == "complete":
    hits = search(connection, reader, text="理賠", kind="operation",
                  service=operation.snapshot.service, commit=operation.snapshot.commit,
                  mode="lexical")

# Charlotte
if resolution.status == "complete":
    ref = resolution.candidates[0].snapshot
    hits = search(connection, reader, text="讀取理賠審核摘要", kind="operation",
                  service=ref.service, commit=ref.commit, mode="lexical")
```

切換前先比對相同讀者與版本下的字面結果，再依[合成重播](search.md#合成重播)檢查混合排名、供應方離線及跨受眾隔離。

## 結構化條件

Bloodhound 與 Charlotte 可用 `raggle.search.find(connection, reader, kind="operation",
filters={"effect": "read", "response_path": "items[].claimId"})`。MCP 的 `find` 接受相同查詢參數。
CLI 範例為 `raggle find --kind operation --filters '{"effect":"read","response_path":"items[].claimId"}'`。
可另傳 text 做字面篩選，service、commit 與 limit 同 search。

| 實體 | filters 可用鍵（值為非空字串） |
|---|---|
| operation | method、effect、param_name、param_in（同一參數）、response_path |
| feature | kind（對應 feature_kind）、url_template |
| schema_field | operation_id、direction、path、type |
| symbol | symbol |
| error_code | code |

## v3 欄位來源

Bloodhound 與 Charlotte 改用 `get` 回傳實體的 `field_sources` 判讀各欄位來源，使用回傳的生效權限值。圖查詢可指定 `relation_kinds=("supplies",)`，由關聯的 `origin` 與 evidence 的 method 辨識宣告與推斷。推斷邊不代表參數已核准，目錄包以該消費系統對該版關聯的確認為準。
