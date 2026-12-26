# finance_pipeline

以 Marvell（MRVL）為核心的投資數倉，目標是讓 Greenblatt、Graham、O'Neil、Lynch、Buffett、Marks、Dalio、Fisher、Simons 九種投資框架共用同一套事實底座。運算用 DuckDB，排程與執行用 [dataplatform](https://github.com/jimmywuwu/dataplatform) 的 `python-batch` 任務。

目前進度：**第 1 批 ODS**（SEC 代號對照、申報索引、XBRL 財報、Yahoo 價量、FRED 最小集合）。設計脈絡與下一步見 [HANDOFF.md](HANDOFF.md)。

## 分層（目前只有 ODS）

```
raw/        原始回應，以 sha256 定址，gzip，永不覆寫；旁邊的 .meta.json 記錄第一次看到的時間
manifest/   fetch/、parse/ JSONL，每次抓取或解析一行，失敗與「內容沒變」也記錄
ods/        <table>/parser=<v>/<sha>.parquet，每列帶血緣欄位 _raw_sha256 _target _parser_version _first_seen_at _run_id
quarantine/ 沒通過契約或連續性檢查的快照與原因（不會進入 ODS）；人工放行時寫 .accepted.json
state/      每個 target 最後一份被接受的快照摘要，供下一次比對
runs/       每次執行的摘要（程式版本、平台 instance id、各來源結果）
```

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
.venv/bin/python -m fp reparse fred        # 只靠 raw/ 重建 ODS（升 parser_version 時使用）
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
