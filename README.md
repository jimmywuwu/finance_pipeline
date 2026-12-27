# finance_pipeline

以 Marvell（MRVL）為核心的投資數倉，目標是讓 Greenblatt、Graham、O'Neil、Lynch、Buffett、Marks、Dalio、Fisher、Simons 九種投資框架共用同一套事實底座。運算用 DuckDB，排程與執行用 [dataplatform](https://github.com/jimmywuwu/dataplatform) 的 `python-batch` 任務。

目前進度：**第 1 批 ODS**（SEC 代號對照、申報索引、XBRL 財報、Yahoo 價量、FRED 最小集合）、**DWD**（統一科目的財報、修訂紀錄、價格、總經、申報）、**DWS**（共用指標）與 **ADS**（Graham、Lynch、Marks、O'Neil 的規則與公司報告）。

## ODS：原始資料與變動

```
raw/        原始回應，以 sha256 定址，永不覆寫。第一份存完整檔，之後只存和它的差異（差異沒有明顯較小時就存完整檔）；.meta.json 記錄第一次看到的時間
manifest/   fetch/、parse/ JSONL，每次抓取或解析一行，失敗與「內容沒變」也記錄
ods/        <table>/parser=<v>/<run>-<n>.parquet，只存有變動的列：_op 為 '+'（新增）或 '-'（移除），改值就是一減一加
quarantine/ 沒通過契約或連續性檢查的快照與原因（不會進入 ODS）；人工放行時寫 .accepted.json
state/      每個 target 最後一份被接受的快照摘要，供下一次比對
runs/       每次執行的摘要（程式版本、平台 instance id、各來源結果）
```

查詢時不必處理差異，用這三種：

| 查詢 | 內容 |
|---|---|
| `ods.<表>_latest` | 目前的完整資料，平常用這個 |
| `ods.<表>_asof('2027-01-31')` | 我們在那個時間點所知道的完整資料 |
| `ods.<表>` | 變動紀錄本身（`-` 的列只有 `_row_id`，沒有欄位值） |

每列的 `_raw_sha256`、`_first_seen_at` 指向第一次出現這個值的快照，`fp raw <來源> <sha>` 可以取出當時的原始回應。

## DWD：清理過的資料

`fp dwd` 每次都從 ODS 全部重算，檢查通過才換上新版；沒通過時舊版繼續使用，原因寫在 `dwd/_failed.json`。排程在每天抓完資料後自動執行（接著是 `fp dws`）。

| 表 | 一列代表 |
|---|---|
| `dwd.dim_company`、`dim_company_cik` | 一家公司；它用過的每個 SEC 註冊號與申報期間（MRVL、AVGO、GOOGL 換過主體） |
| `dwd.dim_fiscal_period` | 一家公司的一個財季：起訖日、對應的日曆季（跨公司比較用這個） |
| `dwd.fct_financial` | 一家公司、一個科目、一個期間的**一個版本** |
| `dwd.fct_revision` | 一次數字變動：前後值、日期、原因、前後兩份申報 |
| `dwd.fct_price_daily` | 一檔股票的一個交易日（分割調整價、當時的實際價、含息價、日報酬） |
| `dwd.fct_macro` | 一個總經序列的一天，附估計的公布日 |
| `dwd.fct_filing` | 一份申報：受理時間（UTC）、盤前盤中盤後、市場第一個能反應的交易日、是否為財報公告 |
| `dwd.quality` | 一則檢查結果 |

平常用這三種：

```sql
SELECT * FROM dwd.financial_quarterly WHERE company_id = 'MRVL';      -- 每季一列、每個科目一欄，最新版本；financial_annual 是每年一列
SELECT * FROM dwd.fct_financial_asof('2017-01-15') WHERE ...;         -- 當天市場看得到的版本，回測用這個
SELECT * FROM dwd.fct_revision WHERE company_id = 'MRVL';             -- 哪些數字改過、為什麼
```

`fct_financial` 要知道的欄位：

- `period_type`：`Q` 單季、`YTD` 前六或九個月、`FY` 全年、`I` 期末餘額。
- `value` 已換算成目前的股數（只影響每股數字與股數），`value_reported` 是申報原值，`split_factor` 是換算倍數。
- `known_at`（UTC）：這個版本公開的時間。推算值以最後一個輸入公開的時間為準。
- `revised`：和第一次公布的數字差超過 0.5%。寬表的 `revised` 欄列出該期被改過的科目。寬表的 `first_known_at` 是該期營收或淨利第一次公開的時間，`last_changed_at` 是這一列最後一次有數字變動的時間。
- `source`：`reported` 或 `derived`，算法在 `derivation`。第四季公司通常不單獨申報，由全年減前九個月得到；第四季的每股盈餘與加權股數不能這樣算，所以多半留空。
- `quality`：`mixed_basis` 表示推算用的兩個數字可能是不同口徑；`sum_differs_from_year` 表示四季加總和全年不符，通常是公司只重編了全年；`scale_fixed`、`sign_fixed` 表示申報檔把單位或正負號標錯，已修正（原值在 `value_reported`）。前兩種會列在寬表的 `basis_warning`。`sum_differs_from_year` 是用今天的資料判斷的，只標在最新版本上，不要用在回測。

修訂原因（`fct_revision.reason`）只依數字判斷，判斷不了就寫 `unknown`：`split` 股票分割、`reclassified` 科目重分類（同一份申報裡淨利或總資產沒變）、`restated` 重編（淨利或總資產也變了）、`concept_changed` 公司換了申報科目、`sign_flip` 正負號相反、`minor` 不超過 0.5%、`now_reported` 原本是推算值、後來公司公布、`input_revised` 推算用的數字被改。

科目對照在 `fp/dwd/metrics.py`，規則在 `fp/dwd/model.py`。

## DWS 與 ADS：指標與流派

```
DWD 事實 ──→ DWS 共用指標（每個指標只有一種算法）──→ ADS 各流派的規則
```

看一家公司最快的方法：

```bash
.venv/bin/python -m fp report NVDA                      # 現況、近八季、估值位置、同業、四個流派、最近的修訂
.venv/bin/python -m fp report MRVL --date 2025-06-30    # 站在那一天看
```

也可以在 GitHub Actions 手動執行 Ingest，在 `report` 填代號，結果在 run summary（公開 repo 的執行紀錄是公開的）。

| 表 | 一列代表 |
|---|---|
| `dws.dws_fundamental` | 一家公司每次有新資訊公開後的樣子：近四季、成長、利潤率、資產負債 |
| `dws.dws_valuation_daily` | 一家公司一個交易日的估值，與它在自己近十年的位置 |
| `dws.dws_technical_daily` | 一檔股票一個交易日的均線、距高點、量能、相對強弱 |
| `dws.dws_market_daily` | 一個交易日的大盤、利差、VIX、整體估值 |
| `ads.framework_check`、`framework_summary` | 一家公司一天在每條規則上的結果；各流派通過幾條 |

- 當天只用收盤前已公開的財報；百分位只和過去十年比，至少要三年。
- 成長率的基期是零或負數時留空。規則沒有數值時是 `no_data`，不算未通過。
- `core` 是營業利益扣 21% 稅，不含業外損益；`eps_ttm` 是 GAAP。第四季 EPS 為全年減前三季的估計值。
- 規則與門檻在 `fp/ads/rules.py`，改了立即生效，不必重算。`source` 標明門檻來自原著、依原著調整，或我們自訂。
- 流派之間的前提互相矛盾，所以沒有總分。

### 分部門營收

| 表 | 內容 |
|---|---|
| `dwd.fct_segment_revenue` | 每家公司自己公布的產品與部門營收，每次改動一個版本 |
| `dws.segment_quarterly`、`segment_quarterly_asof(ts)` | 單季營收、年增、佔營收 |
| `ads.segment_compare`、`segment_compare_asof(ts)` | 跨公司對照（目前只有資料中心），用 `calendar_year`、`calendar_quarter` 對齊 |

- 加起來等於總營收的那組類別是 `level = 'top'`，其他是 `detail`（例如 NVDA 的雲端大客戶是資料中心的一部分）。加總時用 `level = 'top' AND NOT superseded`。
- 公司改分類後，被取代的類別標 `superseded`，不和新的硬接。剛改分類時，最近一個第四季可能還缺一部分類別。
- 第四季是全年減前九個月。年報同時換了定義時，這個數字沒有意義，標 `mixed_basis` 並留空。
- 哪個類別可以和哪個比，是判斷，寫在 `fp/ads/segments.py`。AVGO 只公布整個半導體部門，標為 `broader`，不能當成 AI 營收。

加一家公司：在 `fp/universe.py` 加代號，再執行一次 ingest、`fp dwd`、`fp dws`。換過 SEC 註冊號的要另外填 `PREDECESSORS`；漏填時 `dwd.quality` 會有 `history_starts_late`。

## 使用

```bash
make venv && make test
export FP_STORE=./lake                     # 或 s3://finance-lake（需要 S3_ENDPOINT 與 AWS_*）
export SEC_USER_AGENT="finance-pipeline <你的聯絡 email>"   # SEC 要求；自己設定，不要寫進 repo
export FRED_API_KEY=...                    # FRED 官方 API，免費申請；自己設定，不要寫進 repo
.venv/bin/python -m fp ingest              # 全部來源，依相依順序
.venv/bin/python -m fp ingest yahoo_prices --only MRVL,^SOX
.venv/bin/python -m fp status
.venv/bin/python -m fp sql "SELECT _target, count(*) FROM ods.price_bar_latest GROUP BY 1"
.venv/bin/python -m fp dwd                 # 從 ODS 重算 DWD；--dry-run 只檢查不發布
.venv/bin/python -m fp dws                 # 從 DWD 重算 DWS
.venv/bin/python -m fp catalog --db warehouse.duckdb   # 產生 views 檔，可用 duckdb CLI 開
.venv/bin/python -m fp reparse fred        # 只靠 raw/ 重建 ODS：升 parser_version、放行隔離的快照，或從舊格式升級時使用；在 GitHub 上是 Ingest 的 `reparse` 選項
.venv/bin/python -m fp accept yahoo_prices <sha> --by jimmy --reason "..."   # 放行連續性檢查失敗的快照
```

任何來源抓取失敗或有快照被隔離時，exit code 為 1，平台上的 instance 會顯示 FAILED。

## 來源（第 1 批）

| 來源 | 表 | 檢查 |
|---|---|---|
| `sec_tickers` | `sec_ticker` | 超過 5000 筆、universe 代號都能解析成 CIK、表不能縮水超過 10% |
| `sec_submissions` | `sec_company`、`sec_filing` | 陣列長度一致、CIK 相符、申報數不能減少、accession 不重複 |
| `sec_companyfacts` | `sec_fact` | CIK 相符、fact 必要欄位齊全、筆數下降超過 5% 就隔離、最新申報日不能倒退 |
| `sec_segments` | `sec_segment_fact` | 逐份 10-K、10-Q 的 XBRL 檔：部門、產品、地區、主要客戶。申報人必須相符；每份只抓一次。範圍是 `SEGMENT_TICKERS` |
| `sec_filing_text` | `sec_filing_item` | 年報與 8-K 主文件的文字，依項目（業務、風險因素、完成併購…）切段，不含附件（財報新聞稿）。年報抓全部公司，8-K 只抓 `EVENT_TICKERS`。每份只抓一次，標題切不開的整份保留（`item = 'all'`）。一次最多 300 份，沒抓完的下次接著抓。查詢用 `dwd.filing_text`；事件加當天股價反應用 `dwd.company_event` |
| `yahoo_prices` | `price_bar`、`corporate_action` | 代號相符、OHLC 合理、歷史不能縮短、和上一份快照重疊期間的收盤價差距要在 1% 內（新的分割會自動換算） |
| `fred` | `fred_observation` | 必須是官方 API 的 JSON、未經轉換（units=lin）、觀測值沒有分頁缺漏、日期遞增、最新日期不能倒退；修訂值會記警告 |

範圍定義在 `fp/universe.py`。

## 每天自動更新（GitHub Actions + Cloudflare R2）

`.github/workflows/ingest.yml` 在週一到週五 23:17 UTC（台北隔天 07:17）抓取全部來源，寫進 R2。也可以到 Actions 頁手動執行。有來源失敗或快照被隔離時，該次執行會失敗，GitHub 會寄信通知。

設定一次即可：

1. 在 Cloudflare R2 建一個私有 bucket，例如 `finance-lake`，並建立只能存取它的 API token（Object Read & Write）。
2. 在 GitHub repo 的 Settings → Environments 建立名為 `env` 的 environment（不要勾 Required reviewers），新增 6 個 Environment secrets：

| Secret | 值 |
|---|---|
| `FP_STORE` | `s3://finance-lake` |
| `S3_ENDPOINT` | `https://<帳號 ID>.r2.cloudflarestorage.com` |
| `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY` | R2 API token 的兩個值 |
| `FRED_API_KEY` | FRED 的 key |
| `SEC_USER_AGENT` | `finance-pipeline <你的聯絡 email>` |

在自己的電腦查資料：export 上表前四項，加上 `AWS_DEFAULT_REGION=auto`，再執行 `fp sql` 或 `fp catalog`。

公開 repo 連續 60 天沒有活動時，GitHub 會停用排程，要到 Actions 頁重新啟用。

## 在 dataplatform 上執行

`make artifact` 產出 `dist/fp.pyz`，上傳後建立 `python-batch` 任務：參數 `ingest`，`conf` 設 `FP_STORE=s3://finance-lake`，記憶體設 `2g`，`secrets` 填 `job-finance`（一個 Kubernetes Secret，內含 `FRED_API_KEY` 和 `SEC_USER_AGENT`）。

## 已知限制

- FRED 的回應每列都帶當天日期，差異檔不會比較小，所以 raw 每天都存完整檔（14 個序列合計約幾百 KB）；ODS 不受影響。
- Yahoo 在配息後會重算整段歷史的 `adj_close`，那一天該檔股票的列會全部更新一次。
- `BAMLH0A0HYM2` 在 FRED 上只有近三年，長期信用利差用 `BAA10Y`。
- Yahoo 是唯一的價格來源，沒有第二來源可交叉比對；它的收盤價已做分割調整，所以欄位叫 `close_split_adj`。
- 相對強度只在名單內的公司之間排名，不是全市場；機構持股、分析師預估沒有資料。
- XBRL 從 2009 年開始，更早的財報不在 `sec_fact`。
- 公司用自訂科目申報的數字不在 SEC 的 companyfacts 裡，例如 NVDA 部分年度的全年資本支出、GOOGL 多數年度的加權股數（分股別申報）。缺的年份列在 `dwd.quality` 的 `missing_years`。
- NXPI 在 2019 年以前申報 20-F，沒有 10-Q，早年只有部分單季數字，財季起訖日有些是推定的（`inferred`）。
- 總經的公布日是固定天數的估計，數值是今天的修訂後版本，不是當時公布的初值；FRED 開始抓之後的修訂才留有紀錄。
