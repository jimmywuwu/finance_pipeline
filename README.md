# finance_pipeline

以 Marvell（MRVL）為核心的投資數倉，目標是讓 Greenblatt、Graham、O'Neil、Lynch、Buffett、Marks、Dalio、Fisher、Simons 九種投資框架共用同一套事實底座。運算用 DuckDB，排程與執行用 [dataplatform](https://github.com/jimmywuwu/dataplatform) 的 `python-batch` 任務。

目前進度：**第 1 批 ODS**（SEC 代號對照、申報索引、XBRL 財報、Yahoo 價量、FRED 最小集合）。DWD、DWS 還沒設計。

## 分層（目前只有 ODS）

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
.venv/bin/python -m fp catalog --db warehouse.duckdb   # 產生 views 檔，可用 duckdb CLI 開
.venv/bin/python -m fp reparse fred        # 只靠 raw/ 重建 ODS：升 parser_version、放行隔離的快照，或從舊格式升級時使用
.venv/bin/python -m fp accept yahoo_prices <sha> --by jimmy --reason "..."   # 放行連續性檢查失敗的快照
```

任何來源抓取失敗或有快照被隔離時，exit code 為 1，平台上的 instance 會顯示 FAILED。

## 來源（第 1 批）

| 來源 | 表 | 檢查 |
|---|---|---|
| `sec_tickers` | `sec_ticker` | 超過 5000 筆、universe 代號都能解析成 CIK、表不能縮水超過 10% |
| `sec_submissions` | `sec_company`、`sec_filing` | 陣列長度一致、CIK 相符、申報數不能減少、accession 不重複 |
| `sec_companyfacts` | `sec_fact` | CIK 相符、fact 必要欄位齊全、筆數下降超過 5% 就隔離、最新申報日不能倒退 |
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
- XBRL 從 2009 年開始，更早的財報不在 `sec_fact`。
- 同業只抓目前的 CIK。AVGO 在 2018 年換過註冊主體，之前的申報沒有涵蓋；MRVL 的新舊兩個 CIK 都有。
