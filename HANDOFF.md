# Handoff：finance_pipeline（2026-12-26）

給接手的 session。先讀這份，再讀 `fp/ods.py` 的模組 docstring。

## 已確定的決策（不要重新討論）

- **公司**：Marvell Technology（MRVL），不是 Marvel。
- **範圍**：全期，從 2000 年上市到現在。
- **資料來源**：只用免費資料（SEC EDGAR、Yahoo、FRED、公開資訊觀測站、Shiller）。
- **運算**：DuckDB。不用 Spark。
- **執行**：dataplatform 新增的 `python-batch` 引擎，一個 K8s Job 執行 `python fp.pyz <args>`。見 dataplatform repo 的 `HANDOFF.md`。
- **SEC User-Agent**：要用使用者本人的 email，但**不能寫進程式或 repo**。它由環境變數 `SEC_USER_AGENT` 提供：本機由使用者自己 export；平台上放在 job conf（會變成環境變數），由使用者自己填。agent 的工具會擋下任何含這個 email 的指令。
- **ODS 必須穩定、可追溯**：
  - raw 不可變、以內容定址。
  - 抓取和解析分開，解析是純函式。
  - 每列都帶血緣欄位。
  - 沒通過檢查的快照進隔離區，不會悄悄丟掉。
  - 有失敗時 exit code 為 1。

## 現在的狀態

**已完成，14 個離線測試通過（`make test`）**：
- 引擎：`fp/ods.py`，包含冪等重跑、記錄「內容沒變」、隔離、人工放行、從 raw 重建，以及 SIGTERM 或崩潰時仍會寫出 run 紀錄（狀態為 `failed`）。
- 5 個來源：`fp/sources/*`。
- DuckDB 目錄：`fp/catalog.py`，建立 `ods.*`、`ods.*_latest`、`meta.*` 這幾組 views。
- CLI：`fp/__main__.py`。
- `make artifact` 會產出 `dist/fp.pyz`，並把 code hash 寫進每筆 manifest。

**對真實資料的驗證（本機，有限）**：
- yahoo_prices 的 MRVL 和 ^SOX 都通過。MRVL 有 6661 根日 K，從 2000-06-30 到 2026-12-24；2004 和 2006 年的 2:1 分割都有正確抓到。
- fred（2026-12-26 改用官方 API，`parser_version` 2）：**還沒用真實的 key 跑過**。已確認的部分：
  - Python 從雲端 session 連得到 `api.stlouisfed.org`，假 key 會很快得到 HTTP 400，不會逾時。那裡的連線經過 proxy，所以使用者本機和 kind pod 的 TLS 行為還要各自確認。
  - 用 curl 抓 14 個序列的 CSV，轉成 API 的格式後都能通過 parser，序列代號都有效。
- **SEC 的三個來源還沒對真實資料跑過**，因為需要使用者設定 `SEC_USER_AGENT`。
  - 先前用 curl 確認過：Marvell 新 CIK 是 1835632、舊 CIK 是 1058057。舊 CIK 有一個額外的申報頁 `CIK0001058057-submissions-001.json`（2000 到 2008 年），`expand()` 會自動跟進抓取。
- **已在 dataplatform 的 `feat/python-batch-engine`（138e4ca）上端到端跑過**（2026-12-26，雲端 session 裡的 kind，k8s 1.33.4，全部透過平台 API 操作）：
  - 通過：上傳 `fp.pyz`、init container 下載、`reparse fred`（raw 由真實 CSV 組成，14 個序列、83,733 列，從 S3 讀回和 CSV 完全一致）、重跑不重做、缺 key 時 FAILED 且 log 有原因、停止任務會刪除 Job 且 run 紀錄為 `failed`、逾時、找不到程式檔時拒絕送出。
  - **沒驗證**：pod 連外網（該 session 的 pod 沒有對外網路）；httpfs（擴充下載主機被擋，測試用 image 不含它），所以 `fp sql`／`fp catalog` 讀 S3 還沒測；使用者本機的 kind。
  - 平台待改進：
    1. 任務逾時後 pod 被刪，應用程式 log 就看不到了。
    2. 逾時的收尾期間，狀態會從 RUNNING 退回 SUBMITTED 約 30 秒。
    3. 程式失敗時訊息只有 `BackoffLimitExceeded`，沒有 exit code。
    4. `deploy/infra/storage.yaml` 沒有建立 `finance-lake` bucket。
    5. job conf 是明文，`FRED_API_KEY` 和 `SEC_USER_AGENT` 會出現在平台 API 和 Job spec 裡。

## 已知問題，依優先順序

1. **FRED 需要 `FRED_API_KEY`**（免費申請：https://fred.stlouisfed.org/docs/api/api_key.html ），和 `SEC_USER_AGENT` 一樣由使用者自己放進環境變數或 job conf。
   - API 只接受 query string 裡的 key，所以 key 放在 `Target.secret_query`：會送出，但不會寫進 manifest、raw meta 或錯誤訊息（有測試）。
   - 出現 HTTP 400 多半是 key 錯誤。
   - API 回應帶有當天日期，所以每個序列每天都會多一份 raw 和 ODS 快照，就算數值沒變也一樣。要看目前的值請用 `ods.fred_observation_latest`。
2. **Stooq 被 JS 驗證頁擋住**，所以原計畫的「Yahoo 失敗時切 Stooq 並交叉比對」不成立；api.nasdaq.com 也不通。目前 Yahoo 是單一來源，靠快照之間的連續性檢查來保護。第 2 批的 ODS-06（全市場價量）需要另找免費的批次來源。
3. Yahoo 的 `close` 已經做過分割調整，所以 ODS 欄位命名為 `close_split_adj`。真正未調整的價格要在 DWD 用 `corporate_action` 反推。
4. Peers 只抓目前的 CIK。AVGO 在 2018 年也換過註冊主體，第 2 批要像 MRVL 那樣在 `universe.py` 明確列出。
5. 2009 年以前沒有 XBRL，`sec_fact` 只涵蓋 2009 年以後。舊年度的財報要靠第 2 批的 ODS-03（解析 10-K 和 10-Q 的 HTML）。
6. `BAMLH0A0HYM2`（ICE 高收益債利差）在 FRED 上只有有限的歷史，長期的信用利差用 `BAA10Y`。

## 下一步

1. 使用者設定 `FRED_API_KEY` 後跑 `fp ingest fred`，確認 14 個序列都通過。
2. 使用者設定 `SEC_USER_AGENT` 後跑 `fp ingest sec_tickers sec_submissions sec_companyfacts`。對 MRVL 的 `sec_fact` 做抽查：營收、`AmortizationOfIntangibleAssets`、存貨，以及 52/53 週會計年度的期間是否合理。
3. 在 dataplatform 上跑起來：
   - 開 SeaweedFS 的 bucket `finance-lake`。
   - 把 `dist/fp.pyz` 上傳到 `s3://spark-artifacts/finance/fp.pyz`（透過 Files 頁或 API）。
   - 建一個 `python-batch` 任務，參數為 `ingest`，conf 設 `FP_STORE=s3://finance-lake`、`SEC_USER_AGENT=...` 和 `FRED_API_KEY=...`（後兩個使用者自己填）。
   - 確認 kind 的 pod 能連外網。
4. 排程：平台目前沒有 cron，只有資料欄位。短期可以寫 runner 呼叫 API，長期在平台上補 cron。
5. 第 2 批：
   - ODS-03：申報原文，涵蓋 2009 年以前的歷史、8-K 新聞稿裡的非 GAAP 數字、終端市場拆分。
   - ODS-04：SEC Financial Statement Data Sets，給 Greenblatt 全市場排名用。
   - ODS-06：全市場價量。
6. 第 3 批：
   - FRED 全部序列和 ALFRED 歷史版本。
   - ODS-08：台灣供應鏈月營收（公開資訊觀測站、TWSE OpenAPI）。
   - ODS-09：Shiller CAPE。
   - ODS-10：Form 4 內部人交易。
7. ODS 穩定之後再設計 DWD 和 DWS。使用者之前說過「先不設計欄位」，DWD 開工前要先拿設計和使用者對過。

## 各流派問題與資料的對應

這是和使用者對過的版本，濃縮如下：

- **Greenblatt**：EBIT/EV、EBIT/(淨營運資金 + 淨固定資產)。EBIT 要有 GAAP 和攤銷前兩版。排名需要全市場資料。
- **Graham**：每股淨流動資產、有形淨值、10 年平均 EPS、連續獲利與配息紀錄、AAA 殖利率。預期 Marvell 不及格，要能說明是哪幾項沒過。
- **O'Neil**：季 EPS 年增率和加速度（GAAP 和非 GAAP）、3 年 EPS 成長、RS 百分位（需要全市場價量）、52 週高點、量能、SPY 和 SOX 的趨勢。
- **Lynch**：終端市場營收、台灣供應鏈月營收、雲端大廠資本支出、PEG、存貨成長對營收成長、負債、扣除併購和處分的有機成長。
- **Buffett**：10 年以上 ROIC（含和不含商譽）、業主盈餘（扣 SBC）、股數變化、併購報酬（Cavium、Inphi）、毛利率穩定度。
- **Marks**：HY OAS 和 BAA10Y 的歷史分位數、逾放和沖銷率（違約代理指標）、CAPE、EV/Sales 在自身歷史的分位數、VIX、半導體週期（IPG3344S、同業庫存、台灣月營收年增率）。
- **Dalio**：成長和通膨的四象限（ALFRED 歷史版本）、殖利率曲線、跨資產 ETF、MRVL 對成長和利率的 beta。
- **Fisher**：研發佔營收比、10-K 揭露的客戶集中度、設計案、Form 4、DEF 14A 薪酬結構。只整理證據，最後由人打分數。
- **Simons**：乾淨的未調整價量加公司行動、SEC 受理時間（事件研究用）、沒有倖存者偏差。
