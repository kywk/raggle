# Spring 參考擷取器

從服務固定版本的 OpenAPI 3 JSON 與 Java 原始碼產生 Dogstack 快照。擷取器用 Python 3.12 以上執行，快照通過 Dogstack 驗證後才寫到標準輸出。

在 Dogstack 專案根目錄重播合成範例。

```sh
mkdir -p local
uv run python -m extractors.spring \
  --root fixtures/spring \
  --openapi openapi.json \
  --config fixtures/spring/config.json \
  --service demo-widgets \
  --repo https://example.invalid/demo-widgets \
  --commit 4444444444444444444444444444444444444444 \
  > local/dr12-spring.snapshot.json
```

在服務 CI，讓 `--root` 指向產生 OpenAPI 文件時使用的服務 checkout，並傳入同一版本的完整 commit SHA。預設掃描 checkout 下的 `src/main/java`，可用 `--java-root` 調整。OpenAPI 與 Java 的證據保留相對於 checkout 的路徑。服務的設定及快照由部署端管理。

## 判定規則

- 擷取器以 HTTP 方法與路由樣板比對操作和 Java 宣告，支援 `@Controller`、`@RestController` 及其字面值 `@RequestMapping`、`@GetMapping` 等標註。路由變數的正規表示式會簡化為 `{name}`。動態路由及找不到唯一宣告的操作會留下覆蓋缺口。[Spring MVC 路由文件](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-controller/ann-requestmapping.html)
- 唯一對應的 `GET`、`HEAD`、`OPTIONS` 預設為 `read`。類別或方法出現任一 `write_annotations` 標註時為 `write`。其餘操作及無法比對的操作預設為 `write`。
- `audience_annotations` 把 Java 標註簡名對應到受眾陣列。類別與方法上的所有已設定標註取交集。缺少標註、交集為空或無法唯一對應時，受眾為空陣列並記錄覆蓋缺口。
- `overrides` 以 `METHOD /route/{name}` 指定操作，可覆寫 `effect`、`audiences` 或 `keywords`，例如將以 POST 實作的查詢標為 `read`。名單內的操作須存在於 OpenAPI。可從[合成設定](../../fixtures/spring/config.json)確認 JSON 格式。

擷取支援路徑、查詢及 JSON 請求內容參數，並將成功回應的 JSON 欄位展開為 `items[].widgetId` 等路徑。根值以 `$` 表示，跨成功回應的同欄位型別以 ` | ` 表示。回應欄位同時建立欄位實體，且 `llm_visible` 為 `false`。參照支援同一份 OpenAPI 文件；非 JSON 內容、外部或循環參照會留下覆蓋缺口。[OpenAPI 3.1 規格](https://spec.openapis.org/oas/v3.1.html)

使用 `uv run pytest tests/test_spring_extractor.py` 比對合成快照並驗證覆寫行為。

## 追蹤出站呼叫

在服務的 `config.json` 加入 `client_wrappers`，再執行 `dogstack analyze`。空物件也能擷取操作的實作與同服務方法。省略兩個設定時維持原有擷取範圍。

```json
{
  "max_call_depth": 8,
  "client_wrappers": {
    "PartsClient.fetch": {"service": "demo-upstream", "method": "GET", "route_arg": 1},
    "Events.publish": {"protocol": "queue"}
  }
}
```

- 鍵為 Java 類別簡名和方法名。HTTP 預設使用 `http`，也接受 `https`。`route_arg` 從 0 起算。範例取第二個引數，字面值 `"/parts/{id}"` 產生指向 `demo-upstream:GET /parts/{id}` 的 `call`。上游尚未匯入時只記端點。
- 從唯一符合的 controller 方法建立 `implements`，依類別簡名、方法名及引數數量追蹤 `invokes`。支援直接呼叫、簡單型別的欄位、參數、區域變數及靜態呼叫。共用方法每個操作走訪一次，保留最短路徑的逐行證據，最後一筆指向出站呼叫。深度從 controller 的 0 起算，預設最多 8 跳。
- 動態網址、未指定目標服務、非 HTTP、方法不唯一及超過深度都會留下操作層級的覆蓋缺口。此靜態掃描不解析反射、介面動態派送、鏈式接收者或未設定的外部 client。

[三層服務合成案例](../../fixtures/call-chain/)可用 `uv run --frozen pytest -v -k dr_a17` 重播，需設定測試資料庫。
