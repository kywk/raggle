# 成果驗收

[主規範](../AGENTS.md)

## 準備

從專案根目錄執行。使用 Python 3.12+、uv、Node.js 20+ 與 PostgreSQL 16+。測試叢集須提供 `pg_trgm` 及 `pgvector`。由本機或 CI 設定 `RAGGLE_TEST_DSN`，連線至有權建立拋棄式資料庫、角色及切換 session authorization 的測試管理角色。fixture 會依版本套用 `db/migrations/` 的 Flyway SQL，並清理測試資料庫與角色。

```sh
uv sync --locked
npm ci --prefix extractors/nuxt
: "${RAGGLE_TEST_DSN:?請設定 PostgreSQL 測試管理連線}"
uv run --locked pytest tests extractors
```

平行作業可設定 `RAGGLE_TEST_DB_PREFIX`，讓拋棄式資料庫與角色使用各自的前綴。pytest 的預設收集範圍也涵蓋 `tests/` 與 `extractors/`。將重播產物和私有測試設定放在 `local/` 或 `.local/`。

## 依情境重播

完成上述準備後，在專案根目錄執行 `uv run --locked pytest`，加上下表的參數。比對[規格的驗收情境](../docs/requirements/spec.md#驗收情境)，記錄實際結果與缺口。檢查 pytest 摘要中的失敗、略過與收集數。

| 情境 | pytest 參數 | 檢查重點 |
|---|---|---|
| DR-A1 | `tests/test_graph.py::test_dr_a1_find_features_and_operations_using_an_operation` | 功能使用、操作呼叫與證據 |
| DR-A2 | `tests/test_store.py -k 'retry_keeps_identity or aborted_import'` | 重送冪等、內容衝突與中斷隔離 |
| DR-A3 | `tests/test_store.py::test_preview_requires_explicit_selection_and_release_order_survives_retry` | 正式版本預設選擇與預覽明確選擇。目錄包驗證見 DR-A7 |
| DR-A4 | `tests/test_deployment.py` | 分批上線、回滾、多版本與快照尚未就緒 |
| DR-A5 | `tests/test_access.py::test_audience_and_dataset_limits_apply_in_library_and_direct_sql` | 應用層與直接 SQL 均隱藏受限資料。目錄包輸出見 DR-A7 |
| DR-A6 | `tests/test_access.py::test_rechecks_cached_commit_binding_purpose_expiry_and_audits` | 快取參照在撤權後失效，並有稽核紀錄 |
| DR-A7 | `tests -k 'catalog or export'` | 整合 DR-10 後重播，確認只收錄可見的正式快照與讀取操作，同輸入得到相同 digest |
| DR-A8 | `tests/test_search.py::test_chinese_top_one_for_two_character_terms_synonyms_and_trigrams` | 合成中文題組 Top-1 ≥ 90%，涵蓋兩字詞與同義詞 |
| DR-A9 | `tests/test_graph.py::test_dr_a9_locate_exact_error_and_stack_symbol` | 錯誤碼、符號、檔案行號與操作 |
| DR-A10 | `tests/test_graph.py::test_dr_a10_field_paths_stop_on_cycles_and_report_coverage` | 欄位多跳、循環、深度上限與覆蓋缺口 |
| DR-A11 | `tests -k mcp` | 整合 DR-09 後重播，確認過期或偽造的 Corgi 授權被拒並記錄稽核 |
| DR-A12 | `tests/test_access.py::test_ci_own_writes_succeed_and_direct_sql_cannot_write_elsewhere` | CI 身分只能寫入自己的資料集 |

另可執行 `uv run --locked pytest tests/test_cli.py`，重播 CLI 匯入、正式化與受控查詢的主接縫。[CLI 使用方式](../docs/guides/cli.md)

## DR-A13 真實模型離線評估

設定 `RAGGLE_TEST_DSN` 與指向本機 Ollama 的 `RAGGLE_EMBED_BASE_URL`，確認模型已載入後執行：

```sh
RAGGLE_EMBED_MODEL=bge-m3 RAGGLE_EMBED_DIMENSIONS=1024 RAGGLE_EVAL_REAL=1 \
  uv run --locked pytest -vs tests/test_search.py -k dr_a13
```

2026-12-16 使用合成題組（版本 `00b2777`）評估，符合 DR-A13 的兩項門檻，且 DR-A8 的 Top-1 與字面檢索相同。

| 題組 | 模式 | Top-1 | Top-5 |
|---|---|---:|---:|
| DR-A13 換句話說 | hybrid | 7/8（87.5%，門檻 85%） | 8/8（100%，門檻 95%） |
| DR-A8 中文查詢 | hybrid | 13/13（100%） | 13/13（100%） |
| DR-A8 中文查詢 | lexical | 13/13（100%） | 13/13（100%） |

唯一未命中首位的是「我還有話想附上」。第一名為「變更通訊地址」，正解「新增案件備註」排第二。問句缺少案件情境，可能讓模型難以辨識備註意圖。每題僅有四個候選功能，Top-5 涵蓋全部候選，無法據此推估較大候選集的命中率。

## 參數供給與分析

在相同測試資料庫環境使用 `uv run --locked pytest -v -k 'dr_a18 or dr_a19 or dr_a20'`。符號層級另以 `uv run --locked pytest -v tests/test_symbols.py` 驗證 DR-A22 與 DR-A23，PATH 須有 CodeGraph 1.6.7，否則相關的兩項會略過。DR-A18 核對宣告與推斷、消費系統確認及目錄包。DR-A19 比較兩種框架重跑輸出與宣告優先序。DR-A20 以合成提案重播審核前後的直接 SQL、get 與目錄包。

## DR-A21 GitLab 合成服務

完成上方測試環境準備後執行：

```sh
uv run --frozen pytest -vs tests/test_gitlab_ci.py
```

測試在 `fixtures/spring` 執行[範本](../ci/gitlab/raggle.gitlab-ci.yml)的 shell 區塊，使用拋棄式服務 CI 角色，直接核對正式化與向量表。MR 應印出 `released=False vectors=0`，合併產生新 SHA 與快轉沿用原 SHA 兩種 push 都應為 `released=True`，向量筆數等於快照實體數。這是本機 job 重播，未執行 GitLab 排程器。

服務端以固定版本 include 範本，在有 `test` 階段、已準備好 Raggle 原始碼、CLI、Python 與擷取器依賴的 runner 執行。只將該服務的 `RAGGLE_DSN` 提供給受信任的 pipeline，設定 `RAGGLE_SERVICE`，Nuxt 設定的服務 ID 須一致。限定同專案 MR，預設分支禁止直接推送。合併後以實際 SHA 再匯入，確認供應方設定後執行 `promote`、`embed`。一般 CI 不執行 `analyze --enrich` 或產生 LLM 提案。

預設使用 [OpenAI-compatible 供應方](../docs/guides/cli.md#匯入後補算向量)。在 CI 設定 `RAGGLE_EMBED_BASE_URL`、`RAGGLE_EMBED_MODEL`、`RAGGLE_EMBED_DIMENSIONS`，需要授權時再提供 `RAGGLE_EMBED_API_KEY`。前三項任一缺漏或為空時，push job 在正式化前明確失敗，匯入的新快照保留為預覽。若正式化後補算失敗，job 失敗，修正後可重跑同一 SHA。

合成測試先確認缺少設定的 push 回傳非零且 `released=False vectors=0`，再以本機 HTTP 模擬端點重送，預期 `model=demo-vector`。快轉案例才明確設定 `RAGGLE_EMBED_FAKE=1` 啟用 `--fake`，預期 `model=fake`。正式部署請勿啟用此測試選項。

## 部署讀者與版本切換重播

完成上方準備後，以安裝 CLI 的虛擬環境執行。第一輪使用合成快照，不需模型。
第二輪需確認端點指向本機 Ollama 且已載入 bge-m3。缺少測試資料庫時 pytest
會略過，驗收必須確認第二輪兩項皆通過，且服務紀錄有實際請求。

```sh
: "${RAGGLE_TEST_DSN:?請指定隔離測試庫}"
uv run --locked pytest -q tests/test_cli.py -k installed_reader
: "${RAGGLE_EMBED_BASE_URL:?請指定本機向量服務的 /v1 端點}"
RAGGLE_EVAL_REAL=1 RAGGLE_EMBED_MODEL=bge-m3 RAGGLE_EMBED_DIMENSIONS=1024 \
  RAGGLE_EMBED_BATCH_TIMEOUT=240 uv run --locked pytest -vs \
  tests/test_cli.py tests/test_search.py -k 'installed_reader or dr_a13'
```

測試從 checkout 以外的目錄啟動，PATH 限於 Python 所在的 bin 目錄。
CI 登入角色補算後，以獨立讀者確認同筆命中含 lexical 與 semantic。
移除向量設定時須回報 lexical_only。換版後最新結果須帶新 commit 與內容摘要，
固定舊版 lexical 仍能重播。錯讀者、專案、工作區、用途及撤權後皆不得命中。

部署端另以實際宿主身分驗證，測試用 PATH 無法證明服務管理器的設定。

1. 在啟動環境執行 `command -v raggle`，核對入口使用的 Python 與
   `python -c 'import raggle; print(raggle.__file__)'`。只記錄路徑，勿輸出 DSN。
2. 比對核准目錄 digest 與每個來源的服務、commit、內容摘要。擷取時 repo 亦在
   摘要內，換遠端別名時應確認實際 URL。大量匯入後先由管理者更新資料表統計。
3. 以查詢用途重播 hybrid、固定 lexical、find response_path 與 graph supplies。
   推斷關聯不代表可執行。實際停止隔離向量服務，核對降級與命中來源。
4. 保留舊目錄，切換其中一個服務的正式快照。消費端對混合新舊命中、缺來源或
   摘要不符應整批拒收。撤銷查詢用途後再測，目錄用途不得替代查詢授權。
