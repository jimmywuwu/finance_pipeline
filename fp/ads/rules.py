"""The rules of each school. Change a threshold here; the views compute on read, so nothing has to be rebuilt.

source: 'book'    the number is the author's own
        'adapted' the author's idea, with a number or a sample that had to be changed
        'ours'    the author gives no number
A rule whose value is NULL is `no_data`, never a failure. `blank` says what a missing value usually means.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    school: str
    id: str
    title: str  # Traditional Chinese: this is what the reader sees
    value: str  # SQL over v (valuation), f (fundamental), t (technical), m (market)
    op: str
    threshold: float
    source: str
    blank: str = "資料不足"
    percent: bool = False  # shown as a percentage


def _b(x: str) -> str:
    return f"CAST({x} AS INTEGER)"


RULES = [
    # Benjamin Graham, The Intelligent Investor, ch. 14: the defensive investor
    Rule("graham", "size", "年營收至少 7 億美元（原著 1 億，按物價調整）", "f.revenue_ttm / 1e6", ">=", 700, "adapted"),
    Rule("graham", "current_ratio", "流動比至少 2", "f.current_ratio", ">=", 2, "book"),
    Rule("graham", "debt_vs_nca", "長期負債不超過淨流動資產（比值）", "CASE WHEN f.net_current_assets > 0 THEN f.long_term_debt / f.net_current_assets WHEN f.long_term_debt > 0 THEN 999 END", "<=", 1, "book"),
    Rule("graham", "earnings_stability", "近十年每年都獲利（獲利年數）", "CASE WHEN f.years_of_eps >= 10 OR f.profitable_years_10y < f.years_of_eps THEN f.profitable_years_10y END", ">=", 10, "book", "財報不到十年"),
    Rule("graham", "dividends", "連續配息至少 20 年", "v.dividend_years", ">=", 20, "book"),
    Rule("graham", "earnings_growth", "十年 EPS 成長至少三分之一（頭尾各取三年平均）", "f.eps_growth_10y", ">=", 1 / 3, "book", "不到十年，或起始三年平均為虧損", percent=True),
    Rule("graham", "pe", "股價不超過三年平均 EPS 的 15 倍", "v.pe_avg_3y", "<=", 15, "book", "三年平均 EPS 為負"),
    Rule("graham", "pe_x_pb", "本益比 × 股價淨值比不超過 22.5", "v.pe_x_pb", "<=", 22.5, "book", "EPS 或淨值為負"),
    Rule("graham", "margin_of_safety", "股價比成長股公式價值低三分之一以上（折價幅度）", "1 - v.close / v.graham_value", ">=", 1 / 3, "adapted", "三年平均或五年前 EPS 為負", percent=True),
    # Peter Lynch, One Up on Wall Street, ch. 13
    Rule("lynch", "peg", "PEG 不超過 1（用過去三年 EPS 成長）", "v.peg", "<=", 1, "adapted", "起點或目前為虧損，成長率無意義"),
    Rule("lynch", "growth_yield_pe", "（成長率＋殖利率）÷ 本益比至少 1.5", "(f.eps_cagr_3y + v.dividend_yield) * 100 / v.pe_ttm", ">=", 1.5, "adapted", "起點或目前為虧損，成長率無意義"),
    Rule("lynch", "inventory", "存貨成長不快於營收成長（差距）", "f.inventory_minus_sales_growth", "<=", 0, "book", "沒有存貨或缺去年同期", percent=True),
    Rule("lynch", "debt", "負債佔資本不超過 25%", "f.debt_to_capital", "<=", 0.25, "book", percent=True),
    Rule("lynch", "fcf", "自由現金流殖利率至少 10%", "v.fcf_yield", ">=", 0.10, "book", percent=True),
    Rule("lynch", "not_too_hot", "EPS 年成長不超過 50%（太快難以持續）", "f.eps_cagr_3y", "<=", 0.50, "book", "起點或目前為虧損，成長率無意義", percent=True),
    # Howard Marks, Mastering the Market Cycle: where the pendulum is. He gives no numbers; "pass" means "not in the hottest fifth"
    Rule("marks", "own_valuation", "EV/營收不在自己十年的最貴 20%", "v.ev_sales_pct_10y", "<=", 0.8, "ours", "歷史不到三年", percent=True),
    Rule("marks", "own_earnings_multiple", "本業本益比不在自己十年的最貴 20%", "v.pe_core_pct_10y", "<=", 0.8, "ours", "本業虧損或歷史不足", percent=True),
    Rule("marks", "group_valuation", "同業估值中位數不在歷史的最貴 20%", "m.universe_ev_sales_pct_median", "<=", 0.8, "ours", percent=True),
    Rule("marks", "credit", "信用利差不在十年最窄的 20%（窄＝大家不怕風險）", "m.baa_spread_pct_10y", ">=", 0.2, "ours", percent=True),
    Rule("marks", "fear", "VIX 不在十年最低的 20%", "m.vix_pct_10y", ">=", 0.2, "ours", percent=True),
    Rule("marks", "price_run", "近一年漲幅不超過 100%", "t.return_12m", "<=", 1.0, "ours", percent=True),
    # William O'Neil, How to Make Money in Stocks: CAN SLIM without I (institutions)
    Rule("oneil", "c_eps", "C：單季 EPS 年增至少 25%", "f.eps_yoy_q", ">=", 0.25, "book", "去年同季為虧損", percent=True),
    Rule("oneil", "c_eps_core", "C：單季本業 EPS 年增至少 25%（排除一次性損益）", "f.eps_core_yoy_q", ">=", 0.25, "book", "去年同季本業為虧損", percent=True),
    Rule("oneil", "c_sales", "C：單季營收年增至少 25%", "f.revenue_yoy_q", ">=", 0.25, "book", percent=True),
    Rule("oneil", "c_acceleration", "C：營收年增率比上一季快（差距）", "f.revenue_yoy_q - f.revenue_yoy_prev_q", ">", 0, "book", percent=True),
    Rule("oneil", "a_growth", "A：近三年每年 EPS 成長至少 25%（最差一年）", "f.eps_min_yoy_3y", ">=", 0.25, "book", "近幾年有虧損", percent=True),
    Rule("oneil", "a_roe", "A：股東權益報酬率至少 17%", "f.roe_ttm", ">=", 0.17, "book", percent=True),
    Rule("oneil", "n_high", "N：距 52 週收盤高點不超過 15%", "t.from_high_52w", ">=", -0.15, "book", percent=True),
    Rule("oneil", "s_volume", "S：近 20 日有上漲日成交量超過均量 1.4 倍", "t.up_volume_peak_20d", ">=", 1.4, "adapted"),
    Rule("oneil", "l_leader", "L：相對強度至少 80（只在本名單內排名）", "t.rs_rating", ">=", 80, "adapted"),
    Rule("oneil", "m_trend", "M：大盤在 200 日均線之上", _b("m.spx_above_200d"), ">=", 1, "adapted"),
    Rule("oneil", "m_distribution", "M：近 25 日大盤出貨日不超過 4 天", "m.distribution_days_25", "<=", 4, "adapted"),
]

# Lynch sorts a stock before judging it: the same number means different things in each group
LYNCH_CATEGORY = """CASE WHEN f.eps_ttm IS NULL THEN NULL
    WHEN f.eps_ttm > 0 AND f.loss_in_last_3y THEN 'turnaround' WHEN f.eps_ttm <= 0 THEN 'losing_money'
    WHEN f.operating_margin_range_5y > 0.20 THEN 'cyclical'
    WHEN f.eps_cagr_5y >= 0.20 THEN 'fast_grower' WHEN f.eps_cagr_5y >= 0.10 THEN 'stalwart' WHEN f.eps_cagr_5y IS NOT NULL THEN 'slow_grower' END"""


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def views(con) -> list[str]:
    con.execute("CREATE SCHEMA IF NOT EXISTS ads")
    con.execute("CREATE OR REPLACE VIEW ads.rule AS SELECT * FROM (VALUES " + ", ".join(
        f"({_q(r.school)}, {n}, {_q(r.id)}, {_q(r.title)}, {_q(r.op)}, {float(r.threshold)}, {_q(r.source)})" for n, r in enumerate(RULES, 1))
        + ") AS x(school, rule_no, rule_id, title, op, threshold, source)")
    structs = ", ".join(f"{{'school': {_q(r.school)}, 'rule_no': {n}, 'rule_id': {_q(r.id)}, 'title': {_q(r.title)}, 'value': CAST({r.value} AS DOUBLE), 'op': {_q(r.op)}, "
                        f"'threshold': CAST({float(r.threshold)} AS DOUBLE), 'source': {_q(r.source)}, 'blank': {_q(r.blank)}}}" for n, r in enumerate(RULES, 1))
    con.execute(f"""CREATE OR REPLACE VIEW ads.framework_check AS
        SELECT company_id, trade_date, r.school, r.rule_no, r.rule_id, r.title, r.value, r.op, r.threshold,
            CASE WHEN r.value IS NULL THEN 'no_data' WHEN CASE r.op WHEN '>=' THEN r.value >= r.threshold WHEN '<=' THEN r.value <= r.threshold ELSE r.value > r.threshold END
                THEN 'pass' ELSE 'fail' END AS status, CASE WHEN r.value IS NULL THEN r.blank END AS why_no_data, r.source
        FROM (SELECT v.company_id, v.trade_date, unnest([{structs}]) AS r
            FROM dws.dws_valuation_daily v JOIN dws.dws_fundamental f USING (company_id, known_at)
            LEFT JOIN dws.dws_technical_daily t ON t.symbol = v.company_id AND t.trade_date = v.trade_date LEFT JOIN dws.dws_market_daily m ON m.trade_date = v.trade_date)""")
    con.execute("""CREATE OR REPLACE VIEW ads.framework_summary AS SELECT company_id, trade_date, school, count(*) FILTER (status = 'pass') AS passed, count(*) FILTER (status = 'fail') AS failed,
        count(*) FILTER (status = 'no_data') AS no_data, list(rule_id ORDER BY rule_no) FILTER (status = 'fail') AS failed_rules FROM ads.framework_check GROUP BY ALL""")
    con.execute(f"""CREATE OR REPLACE VIEW ads.lynch_category AS SELECT v.company_id, v.trade_date, {LYNCH_CATEGORY} AS category
        FROM dws.dws_valuation_daily v JOIN dws.dws_fundamental f USING (company_id, known_at)""")
    return ["ads.rule", "ads.framework_check", "ads.framework_summary", "ads.lynch_category"]
