# DS-07～11 本機交接

本輪完成 Dogstack 的共讀政策、Skill 固定與回退範例、Corgi HTTP v1 消費端及合成重播。三個產品的正式取用與啟用由各站點驗收，PM 負責完整整合。[接線與重播指南](../../guides/corgi-replay.md)

## DS-07、DS-08／DS-A7

合成設定為三個租戶各配獨立 Project，共用 `qa` 作為 Workspace ID。矩陣記錄資料擁有者、確切的來源和快照參照，以及讀取租戶與用途。自動派工維持關閉，CI 依既有部署授權發布快照。[共讀矩陣](../../../fixtures/corgi-tenants.json)

| 預期 | 本機實際結果 |
|---|---|
| 三者用相同欄位與版本選擇器，都可讀共用資料與自有資料。 | 共用 `synthetic/orders/v1` 找到第 19 行。三份私有快照刻意使用同一服務及 commit，各租戶只取得自有版本的第 43 行與覆蓋缺口。 |
| 已知參照、補查及快取命中的參照也須重驗授權。 | 直接查其他租戶私有參照，回傳與查無版本相同的 `no_version`，沒有快照資訊、關聯、操作或覆蓋缺口。撤銷當前讀者或共讀核准後，沿用原查詢入口和參照也回 `no_version`。 |
| 缺少核准、用途或範圍錯誤皆拒絕。 | 未列入的已匯入參照、未知租戶、Project 不匹配、錯 Workspace、缺使用者及錯用途皆回 `no_version`。配置重複映射會被拒絕。 |

## DS-09／DS-A8

| 合成發布步驟 | Bloodhound 分配修訂／Skill | Charlotte 分配修訂／Skill | LADDI 分配修訂／Skill |
|---|---|---|---|
| 起始 | 1／`dogstack.evidence.v1` | 1／`dogstack.evidence.v1` | 1／`dogstack.evidence.v1` |
| Charlotte 升版 | 1／`dogstack.evidence.v1` | 2／`dogstack.evidence.v2` | 1／`dogstack.evidence.v1` |
| Charlotte 從修訂 1 回復 | 1／`dogstack.evidence.v1` | 3／`dogstack.evidence.v1` | 1／`dogstack.evidence.v1` |

兩次異動均重驗三個租戶的全部資料集。共用證據為 `synthetic/orders/v1`，摘要為 `sha256:b3eb7bef4b5789d795ba8c1e6f7eb075726ff07262580f6868bc0bf1485114d5`。已受理的任務可用原指派版本重播。驗收也確認 Skill 版本、同 ID 的指示內容或證據摘要不符時會拒絕使用。

## DS-10／DS-A9

下表為 Dogstack 合成宿主的結果。每組先保存來源修訂 `r1`、原身分及請求，模擬 Corgi 已受理但 202 回應遺失。重開宿主 SQLite 後重送，一次更改輸入確認 `409 idempotency_conflict`，再用新鍵送 `r2`。

| 產品 | 重送及重啟 | 晚到與撤權 | AI 路徑離線 |
|---|---|---|---|
| Bloodhound | 原欄位分析重送取得同一 task ID，Gateway 仍只有一件原任務。 | 報告來源保留 `r2`。來源撤權後拒絕取用結果，key 撤銷後回 `401`。 | 欄位分析證據讀回 `synthetic/analysis/v1` 第 43 行。 |
| Charlotte | 原案件分析重送取得同一 task ID，取回原 Skill。 | 案件來源保留 `r2`。來源撤權後拒絕取用結果，key 撤銷後回 `401`。 | 案件證據讀回 `synthetic/case/v1` 第 43 行。 |
| LADDI | 原 widget 草稿重送取得同一 task ID，取回原 Skill。 | Widget 來源保留 `r2`。來源撤權後拒絕取用結果，key 撤銷後回 `401`。 | Widget 證據讀回 `synthetic/widget/v1` 第 43 行。 |

各組也以不同使用者或其他 Project 的有效 key 查原 `task_id`，全部回 `404 not_found`。離線證據查詢的 Gateway 呼叫數增量為 0。局部重播執行一次，6 項全數通過。正式產品的報告、案件及釘選行為由產品端驗收。[合成測試](../../../tests/test_corgi_acceptance.py)

## DS-11 部署與資源量測

本機為 Darwin 27.2.0、arm64、15 個邏輯 CPU，使用 Python 3.13.15、SQLite 3.53.1、Zulu JDK 21.0.9。測量使用合成工作負載並依序執行。RSS 為程序生命週期內的峰值。表格的 p95 採最近秩法。

| 產品／版本 | 工作負載 | 本機觀測 |
|---|---|---|
| Dogstack | `orders` 與 `support` 各 50 版，100 次發布共 250 筆關聯，500 次雙來源限域欄位查詢。 | 匯入 p50／p95 為 0.406／0.595 ms，查詢為 0.028／0.032 ms。索引大小 335,872 B，Python 峰值 RSS 27.9 MiB。 |
| Bloodhound `3b73eb7` | `fixtures/bh-01/extract.json` 的 13 份 Java 檔，取 `catalog@1.0.0`、`summary@1.0.0` 和 `search@1.0.0`，一次產生 3 份快照及 16 筆關聯。 | `java -version` 啟動 71.5 ms。Java AST 階段 477.6 ms，含啟動、解析及 AST 傳回。整次擷取 480.8 ms。Python 峰值 RSS 31.4 MiB，子程序峰值 148.7 MiB。 |
| Charlotte `cd79bb1` | `replay("C5")` 25 次，各含模型離線與跨案件補查兩情境，合計 50 次 `investigate`。 | 調查 p50／p95 為 0.138／0.184 ms，含匯入與報告的兩案批次為 1.007／1.269 ms。Python 峰值 RSS 31.8 MiB。合成模型立即回應或回報離線，站點需另量測 Gateway 排隊、工作執行及輪詢的等待時間。 |
| LADDI `553b3b6` | Python 的 `fixture.v1`，以 `alpha` 讀取位置 1 的已釘選 widget，後端只用 `Demo` 與 SQLite。 | 新程序第一次讀取 32.846 ms，峰值 RSS 25.0 MiB。300 次程序內重讀 p50／p95 為 0.084／0.113 ms，該程序峰值 RSS 27.4 MiB。狀態皆 `ready`，模型呼叫數為 0。 |

```sh
python3 -B -m benchmarks.snapshot_index --versions 50 --queries 500
```

產品採固定修訂的公開合成程式和資料。Bloodhound 以 `extract_java_snapshots` 單次擷取三份快照，計時包住 `read_sources` 及整次擷取，JVM 使用 `-XX:-UsePerfData`。Charlotte 使用記憶體日誌與合成模型，分別計時整個 `replay` 和內層 `investigate`。LADDI 按合成指南用手寫定義 `preview`、`confirm`，以 `Dashboard.widget` 讀同一個已釘選版本。冷程序計入 Python 啟動、模組載入、SQLite 初始化及讀取。各探針的程式與輸出留在工作樹的 `local/`。

| LADDI 對照項目 | Python 本機基準 | 目標站點／Go 對照 |
|---|---|---|
| 乾淨主機依賴 | 產品要求 Python 3.11 以上，合成路徑依賴 Python 標準函式庫與 SQLite。 | 由 LA-10 提供目標 OS、架構、安裝限制與允許的執行環境。 |
| 大小 | `laddi/` 原始碼及靜態檔 67,301 B，合成 SQLite 40,960 B。 | 需以乾淨主機比較完整交付檔及執行依賴的大小。 |
| 冷啟動、常駐與峰值 RSS、CPU、延遲 | 上表已量到程序內讀取與峰值 RSS。 | 以同一已釘選定義、SQLite 資料、授權及流量重播，再量服務就緒、常駐與峰值 RSS、CPU 和 p95。須核對授權拒絕與結果一致。 |

本輪保留 Python 與既有 Java 擷取器。若部署方確認安裝限制或資源門檻有缺口，優先評估 LADDI 的已釘選唯讀路徑是否需要 Go 對照。上表為合成基準，正式決策依目標主機與代表性工作負載的同條件結果。

## 待站點驗收

| 依賴 | 交付方 | 待確認 |
|---|---|---|
| DS-07、DS-08 | 資料擁有者、站點平台與身分管理者 | 正式共讀清單與核准版本、租戶對 Project 的一對一映射、Workspace 分配與部署拓撲、使用者來源、撤權時效及 CI 身分。資料與核准紀錄存私有部署端。 |
| DS-09 | Corgi 平台、Skill 維護者、產品端 | 真實分配及 E2 管理授權、Worker 安裝摘要、逐產品升版與回退演練。 |
| DS-10 | PM、Corgi PT、BH-08～10、CH-07～09、LA-06～09 | 完整整合使用各宿主的測試身分、Worker 和領域結果儲存，驗證失敗及取消、撤權和各自的離線確定性路徑。 |
| DS-11 | BH-10、CH-09、LA-10、部署維運 | 代表性資料量與站點門檻、完整 JVM 資源與耗時、案件排隊及重試等待、LADDI 乾淨主機和低依賴部署評估。 |
