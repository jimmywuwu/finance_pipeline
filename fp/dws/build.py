"""Builds DWS from the live DWD build; published the same way (see publish.py)."""
from __future__ import annotations

from collections import Counter, defaultdict

from .. import publish
from ..catalog import build as catalog
from ..dwd.model import Version, reaction_day
from ..storage import Store
from . import daily
from . import fundamental as fu

TECHNICAL = {
    "symbol": "VARCHAR", "company_id": "VARCHAR", "trade_date": "DATE", "close": "DOUBLE", "sma_50": "DOUBLE", "sma_150": "DOUBLE", "sma_200": "DOUBLE",
    "sma_200_up": "BOOLEAN", "high_52w": "DOUBLE", "low_52w": "DOUBLE", "from_high_52w": "DOUBLE", "return_1m": "DOUBLE", "return_3m": "DOUBLE", "return_6m": "DOUBLE",
    "return_12m": "DOUBLE", "excess_12m_spx": "DOUBLE", "excess_12m_sox": "DOUBLE", "rs_rating": "DOUBLE", "volume_ratio": "DOUBLE", "up_volume_peak_20d": "DOUBLE",
    "up_down_volume_50d": "DOUBLE", "volatility_60d": "DOUBLE",
}
MARKET = {
    "trade_date": "DATE", "spx": "DOUBLE", "spx_above_200d": "BOOLEAN", "spx_from_high_52w": "DOUBLE", "distribution_days_25": "INTEGER", "sox_from_high_52w": "DOUBLE",
    "sox_return_12m": "DOUBLE", "vix": "DOUBLE", "vix_pct_10y": "DOUBLE", "baa_spread": "DOUBLE", "baa_spread_pct_10y": "DOUBLE", "hy_spread": "DOUBLE",
    "aaa_yield": "DOUBLE", "ust_10y": "DOUBLE", "yield_curve_10y_2y": "DOUBLE", "universe_ev_sales_pct_median": "DOUBLE", "universe_companies": "INTEGER",
}
TABLES = {"dws_fundamental": fu.COLUMNS, "dws_valuation_daily": daily.COLUMNS, "dws_technical_daily": TECHNICAL, "dws_market_daily": MARKET,
          "quality": {"check_name": "VARCHAR", "severity": "VARCHAR", "company_id": "VARCHAR", "metric": "VARCHAR", "period": "VARCHAR", "detail": "VARCHAR"}}

TECHNICAL_SQL = """
WITH p AS (SELECT *, row_number() OVER s AS n, lag(close) OVER s AS prev FROM dwd.fct_price_daily WHERE close > 0 WINDOW s AS (PARTITION BY symbol ORDER BY trade_date)),
a AS (SELECT symbol, company_id, trade_date, close, n,
    avg(close) OVER d50 AS sma_50, avg(close) OVER d150 AS sma_150, avg(close) OVER d200 AS sma_200, max(close) OVER d252 AS high_52w, min(close) OVER d252 AS low_52w,
    close / lag(close, 21) OVER s - 1 AS return_1m, close / lag(close, 63) OVER s - 1 AS return_3m, close / lag(close, 126) OVER s - 1 AS return_6m,
    close / lag(close, 189) OVER s - 1 AS return_9m, close / lag(close, 252) OVER s - 1 AS return_12m,
    volume / nullif(avg(volume) OVER before50, 0) AS volume_ratio, CASE WHEN close > prev THEN volume END AS up_volume, CASE WHEN close < prev THEN volume END AS down_volume,
    stddev_samp(ln(close / prev)) OVER d60 * sqrt(252) AS volatility_60d
  FROM p WINDOW s AS (PARTITION BY symbol ORDER BY trade_date), d50 AS (s ROWS 49 PRECEDING), d60 AS (s ROWS 59 PRECEDING), d150 AS (s ROWS 149 PRECEDING), d200 AS (s ROWS 199 PRECEDING),
    d252 AS (s ROWS 251 PRECEDING), before50 AS (s ROWS BETWEEN 50 PRECEDING AND 1 PRECEDING)),
b AS (SELECT *, 0.4 * return_3m + 0.2 * return_6m + 0.2 * return_9m + 0.2 * return_12m AS strength, lag(sma_200, 21) OVER s AS sma_200_before,
    max(CASE WHEN up_volume IS NOT NULL THEN volume_ratio END) OVER (s ROWS 19 PRECEDING) AS up_volume_peak_20d,
    sum(up_volume) OVER (s ROWS 49 PRECEDING) / nullif(sum(down_volume) OVER (s ROWS 49 PRECEDING), 0) AS up_down_volume_50d
  FROM a WINDOW s AS (PARTITION BY symbol ORDER BY trade_date)),
c AS (SELECT symbol, trade_date, count(*) OVER d AS peers, percent_rank() OVER (d ORDER BY strength) * 98 + 1 AS rs FROM b WHERE company_id IS NOT NULL AND strength IS NOT NULL WINDOW d AS (PARTITION BY trade_date))
SELECT b.symbol, b.company_id, b.trade_date, b.close, CASE WHEN b.n >= 50 THEN b.sma_50 END AS sma_50, CASE WHEN b.n >= 150 THEN b.sma_150 END AS sma_150,
    CASE WHEN b.n >= 200 THEN b.sma_200 END AS sma_200, CASE WHEN b.n >= 221 THEN b.sma_200 > b.sma_200_before END AS sma_200_up,
    CASE WHEN b.n >= 252 THEN b.high_52w END AS high_52w, CASE WHEN b.n >= 252 THEN b.low_52w END AS low_52w, CASE WHEN b.n >= 252 THEN b.close / b.high_52w - 1 END AS from_high_52w,
    b.return_1m, b.return_3m, b.return_6m, b.return_12m, b.return_12m - x.return_12m AS excess_12m_spx, b.return_12m - y.return_12m AS excess_12m_sox,
    CASE WHEN c.peers >= 10 THEN c.rs END AS rs_rating, CASE WHEN b.n > 50 THEN b.volume_ratio END AS volume_ratio, CASE WHEN b.n > 70 THEN b.up_volume_peak_20d END AS up_volume_peak_20d,
    CASE WHEN b.n > 50 THEN b.up_down_volume_50d END AS up_down_volume_50d, CASE WHEN b.n > 60 THEN b.volatility_60d END AS volatility_60d
FROM b LEFT JOIN b x ON x.symbol = '^GSPC' AND x.trade_date = b.trade_date LEFT JOIN b y ON y.symbol = '^SOX' AND y.trade_date = b.trade_date
LEFT JOIN c ON c.symbol = b.symbol AND c.trade_date = b.trade_date ORDER BY 1, 3"""

# a day of distribution: the index falls at least 0.2% on more volume than the day before
MARKET_SQL = """
WITH i AS (SELECT trade_date, close, volume, lag(close) OVER s AS prev, lag(volume) OVER s AS prev_volume, avg(close) OVER (s ROWS 199 PRECEDING) AS sma_200,
    max(close) OVER (s ROWS 251 PRECEDING) AS high, row_number() OVER s AS n FROM dwd.fct_price_daily WHERE symbol = '^GSPC' WINDOW s AS (ORDER BY trade_date)),
sox AS (SELECT trade_date, close / max(close) OVER (s ROWS 251 PRECEDING) - 1 AS from_high, close / lag(close, 252) OVER s - 1 AS r FROM dwd.fct_price_daily WHERE symbol = '^SOX'
    WINDOW s AS (ORDER BY trade_date))
SELECT i.trade_date, i.close AS spx, CASE WHEN n >= 200 THEN close > sma_200 END AS spx_above_200d, CASE WHEN n >= 252 THEN close / high - 1 END AS spx_from_high_52w,
    CASE WHEN n > 25 THEN count(*) FILTER (close / prev - 1 <= -0.002 AND volume > prev_volume) OVER (ORDER BY i.trade_date ROWS 24 PRECEDING) END AS distribution_days_25,
    sox.from_high AS sox_from_high_52w, sox.r AS sox_return_12m, {macro}
FROM i LEFT JOIN sox USING (trade_date) {joins} ORDER BY 1"""
MACRO = {"vix": "VIXCLS", "baa_spread": "BAA10Y", "hy_spread": "BAMLH0A0HYM2", "aaa_yield": "AAA", "ust_10y": "DGS10", "yield_curve_10y_2y": "T10Y2Y"}


def rows(con, sql: str) -> list[dict]:
    cur = con.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def make(con) -> dict[str, list[dict]]:
    t: dict[str, list[dict]] = {k: [] for k in TABLES}

    def note(check, severity, company=None, metric=None, period=None, detail=""):
        t["quality"].append({"check_name": check, "severity": severity, "company_id": company, "metric": metric, "period": period, "detail": detail})

    con.execute("CREATE TEMP TABLE macro AS SELECT series_id, available_date_est AS day, max_by(value, obs_date) AS value FROM dwd.fct_macro GROUP BY ALL")
    joins = " ".join(f"ASOF LEFT JOIN (SELECT day, value FROM macro WHERE series_id = '{s}') m_{c} ON i.trade_date >= m_{c}.day" for c, s in MACRO.items())
    t["dws_market_daily"] = rows(con, MARKET_SQL.format(macro=", ".join(f"m_{c}.value AS {c}" for c in MACRO), joins=joins))
    vix, baa = daily.Percentile(), daily.Percentile()
    for r in t["dws_market_daily"]:
        r["vix_pct_10y"], r["baa_spread_pct_10y"] = vix.add(r["vix"]), baa.add(r["baa_spread"])
    aaa = {r["trade_date"]: r["aaa_yield"] for r in t["dws_market_daily"]}
    days = list(aaa)

    t["dws_technical_daily"] = rows(con, TECHNICAL_SQL)

    fin: dict[str, dict[fu.Key, list[Version]]] = defaultdict(lambda: defaultdict(list))
    for c, metric, p, fy, q, known, value, quality in con.execute("""SELECT company_id, metric, period_type, fiscal_year, fiscal_quarter, known_at, value, quality
            FROM dwd.fct_financial WHERE period_type <> 'YTD' ORDER BY company_id, metric, period_type, fiscal_year, fiscal_quarter, version""").fetchall():
        fin[c][metric, p, fy, q].append(Version(known, value, quality=quality))
    ends = {(c, fy, q): e for c, fy, q, e in con.execute("SELECT company_id, fiscal_year, fiscal_quarter, period_end FROM dwd.dim_fiscal_period").fetchall()}
    weeks = {(c, fy, q): w for c, fy, q, w in con.execute("SELECT company_id, fiscal_year, fiscal_quarter, weeks FROM dwd.dim_fiscal_period").fetchall()}
    prices = defaultdict(list)
    for r in rows(con, "SELECT company_id, trade_date, close, dividend FROM dwd.fct_price_daily WHERE company_id IS NOT NULL ORDER BY trade_date"):
        prices[r["company_id"]].append(r)
    broken, companies = set(), [c for c, in con.execute("SELECT company_id FROM dwd.dim_company ORDER BY 1").fetchall()]
    for c in companies:
        hist = fu.history(dict(fin[c]))
        if not hist or not prices[c]:
            note("no_fundamentals", "warn", c)
            broken.add(c)
            continue
        for i, r in enumerate(hist):
            r.update(company_id=c, effective_date=reaction_day(r["known_at"], days), is_latest=i == len(hist) - 1, period_end=ends.get((c, r["fiscal_year"], r["fiscal_quarter"])))
            now, then = (weeks.get((c, r["fiscal_year"] - k, r["fiscal_quarter"])) for k in (0, 1))
            r["weeks_vs_last_year"] = now - then if now and then else None
            fy = r["fiscal_quarter"] == 4 and fin[c].get(("eps_diluted", "FY", r["fiscal_year"], 4))
            if r["is_latest"] and fy and r["eps_ttm"] is not None and abs(r["eps_ttm"] - fy[-1].value) > max(0.02, 0.05 * abs(fy[-1].value)):
                note("eps_ttm_differs_from_year", "warn", c, "eps_ttm", f"FY{r['fiscal_year']}", f"four quarters {r['eps_ttm']:.2f}, year {fy[-1].value:.2f}")
        t["dws_fundamental"] += hist
        val = daily.valuation(c, prices[c], hist, aaa)
        t["dws_valuation_daily"] += val
        if not val or val[-1]["trade_date"] < days[-1]:
            note("valuation_is_behind", "warn", c, detail=f"last day {val[-1]['trade_date'] if val else None}, market {days[-1]}")
            broken.add(c)
        new = hist[-1]
        for metric in ("shares", "eps_ttm", "current_ratio", "long_term_debt", "equity"):
            if new[metric] is None:
                note("missing_input", "warn", c, metric, f"FY{new['fiscal_year']}Q{new['fiscal_quarter']}")
        if new["shares_basis"] == "diluted":
            note("shares_from_diluted_average", "info", c, "shares")
        if new["warnings"]:
            note("mixed_basis_inputs", "info", c, detail=", ".join(new["warnings"]))

    # how expensive the whole group is against its own past
    by_day = defaultdict(list)
    for r in t["dws_valuation_daily"]:
        if r["ev_sales_pct_10y"] is not None:
            by_day[r["trade_date"]].append(r["ev_sales_pct_10y"])
    for r in t["dws_market_daily"]:
        xs = sorted(by_day.get(r["trade_date"], ()))
        r["universe_companies"] = len(xs)
        r["universe_ev_sales_pct_median"] = (xs[(len(xs) - 1) // 2] + xs[len(xs) // 2]) / 2 if len(xs) >= 8 else None

    for name, key in (("dws_fundamental", ("company_id", "known_at")), ("dws_valuation_daily", ("company_id", "trade_date")), ("dws_technical_daily", ("symbol", "trade_date")), ("dws_market_daily", ("trade_date",))):
        if not t[name]:
            note("empty_table", "error", detail=name)
        dup = [k for k, n in Counter(tuple(r[x] for x in key) for r in t[name]).items() if n > 1]
        if dup:
            note("duplicate_keys", "error", detail=f"{name}: {len(dup)}, e.g. {dup[0]}")
    # one company in trouble (a merger, a late filer) must not hold back the others; many at once means the data is wrong
    if len(broken) > max(1, 0.1 * len(companies)):
        note("too_many_companies_without_valuation", "error", detail=", ".join(sorted(broken)))
    return t


def run(store: Store, dry_run: bool = False, run_id: str | None = None) -> dict:
    def go():
        con, _ = catalog(store)
        try:
            return make(con)
        finally:
            con.close()
    return publish.run(store, "dws", TABLES, go, dry_run, run_id)
