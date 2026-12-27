"""DWS and ADS: point in time, the meaning of missing values, and the whole path from DWD to a report."""
from datetime import date, datetime, timedelta

import duckdb
import pytest

from fp import publish
from fp.ads.report import report, segments
from fp.ads.rules import RULES
from fp.catalog import dwd_views, dws_views
from fp.dwd import build as dwd
from fp.dwd.model import Version, locate_cover, Period
from fp.dws import build as dws
from fp.dws import daily
from fp.dws import fundamental as fu
from fp.storage import LocalStore


def company(growth=1.0, start=2012, years=12, loss=()):
    """Quarterly results of a made-up company: revenue 100 growing, 20% margin, 10 shares."""
    fin = {}
    put = lambda m, p, fy, q, t, v: fin.setdefault((m, p, fy, q), []).append(Version(t, v))  # noqa: E731
    for y in range(start, start + years):
        tot = {"revenue": 0.0, "net_income": 0.0, "operating_income": 0.0}
        for q in (1, 2, 3, 4):
            t = datetime(y, 3 * q, 28) + timedelta(days=30)
            rev = 100.0 * growth ** (y - start)
            ni = -5.0 if y in loss else rev * 0.2
            for m, v in (("revenue", rev), ("net_income", ni), ("operating_income", rev * 0.25), ("cost_of_revenue", rev * 0.5)):
                put(m, "Q", y, q, t, v)
                if m in tot:
                    tot[m] += v
            if q < 4:
                put("eps_diluted", "Q", y, q, t, ni / 10)
                put("shares_diluted", "Q", y, q, t, 10.0)
            for m, v in (("current_assets", 300.0), ("current_liabilities", 100.0), ("equity", 400.0), ("total_liabilities", 150.0), ("debt_long_term", 50.0), ("cash", 80.0),
                         ("inventory", 40.0), ("shares_outstanding", 10.0), ("total_assets", 550.0)):
                put(m, "I", y, q, t, v)
        for m, v in tot.items():
            put(m, "FY", y, 4, t, v)
        put("eps_diluted", "FY", y, 4, t, tot["net_income"] / 10)
        put("shares_diluted", "FY", y, 4, t, 10.0)
    return fin


def test_ttm_and_fourth_quarter_eps():
    r = fu.snapshot(company(1.2), datetime(2024, 6, 1))
    rev = 100 * 1.2 ** 11
    assert (r["fiscal_year"], r["fiscal_quarter"]) == (2023, 4)
    assert r["revenue_ttm"] == pytest.approx(4 * rev) and r["eps_ttm"] == pytest.approx(4 * rev * 0.02)
    assert r["eps_yoy_q"] == pytest.approx(0.2) and r["eps_cagr_3y"] == pytest.approx(0.2) and r["profitable_years_10y"] == 10
    assert r["eps_growth_10y"] == pytest.approx(1.2 ** 7 - 1) and (r["current_ratio"], r["shares_basis"]) == (3, "outstanding")


def test_a_snapshot_knows_only_what_was_published():
    fin = company()
    assert fu.snapshot(fin, datetime(2011, 1, 1)) is None
    r = fu.snapshot(fin, datetime(2015, 5, 1))
    assert (r["fiscal_year"], r["fiscal_quarter"]) == (2015, 1)
    fin["revenue", "Q", 2015, 1].append(Version(datetime(2016, 5, 1), 90.0))  # restated a year later
    assert fu.snapshot(fin, datetime(2015, 5, 1))["revenue_ttm"] == 400 and fu.snapshot(fin, datetime(2016, 1, 1))["revenue_ttm"] == 400


def test_growth_over_a_loss_has_no_value():
    r = fu.snapshot(company(loss=(2020, 2022)), datetime(2024, 6, 1))
    assert r["eps_yoy_q"] is None and r["eps_cagr_3y"] is None and r["eps_min_yoy_3y"] is None
    assert r["loss_in_last_3y"] is True and r["profitable_years_10y"] == 8


def test_cover_shares_of_one_class_only_are_not_used():
    fin = company()
    for k in fin:
        if k[0] == "shares_outstanding":
            fin[k] = [Version(v.known_at, 4.0) for v in fin[k]]
    r = fu.snapshot(fin, datetime(2024, 6, 1))
    assert (r["shares"], r["shares_basis"]) == (10.0, "diluted")


def test_cover_date_belongs_to_the_period_before_it():
    cal = [Period(2026, 1, date(2025, 2, 2), date(2025, 5, 3)), Period(2026, 2, date(2025, 5, 4), date(2025, 8, 2))]
    assert locate_cover(cal, date(2025, 5, 23))[1].fiscal_quarter == 1 and locate_cover(cal, date(2026, 5, 23)) is None


def test_percentile_looks_back_only():
    p = daily.Percentile(window=4, min_obs=3)
    assert [p.add(x) for x in (1, 2, 3, 0, 5)] == [None, None, pytest.approx(2.5 / 3), 0.125, 0.875]


def test_valuation_switches_on_the_effective_date():
    f = dict.fromkeys(fu.COLUMNS) | {"known_at": datetime(2024, 1, 2), "effective_date": date(2024, 1, 3), "shares": 10.0, "total_debt": 0.0, "cash_and_investments": 20.0, "eps_ttm": 2.0,
                                    "fiscal_year": 2023, "fiscal_quarter": 4, "revenue_ttm": 100.0}
    px = [{"trade_date": date(2024, 1, d), "close": 10.0, "dividend": None} for d in (2, 3)]
    v = daily.valuation("X", px, [f], {})
    assert [(r["trade_date"].day, r["market_cap"], r["ev_sales"], r["pe_ttm"], r["pe_core_ttm"]) for r in v] == [(3, 100.0, 0.8, 5.0, None)]


@pytest.fixture
def lake(tmp_path):
    """Two companies and an index, published as DWD."""
    store, t = LocalStore(str(tmp_path / "lake")), {k: [] for k in dwd.TABLES}
    for c, fin in (("AAA", company(1.3)), ("BBB", company(1.0, loss=(2021,)))):
        t["dim_company"].append({"company_id": c, "name": c + " Inc", "sic": "3674", "industry": "Semiconductors"})
        for (m, p, fy, q), vs in fin.items():
            t["fct_financial"] += [{"company_id": c, "metric": m, "period_type": p, "fiscal_year": fy, "fiscal_quarter": q, "period_end": date(fy, 3 * q, 28), "version": i, "is_latest": i == len(vs),
                                    "known_at": v.known_at, "value": v.value, "quality": "ok", "revised": False} for i, v in enumerate(vs, 1)]
    days = [d for d in (date(2015, 1, 1) + timedelta(days=i) for i in range(3400)) if d.weekday() < 5]
    for s in ("AAA", "BBB", "^GSPC", "^SOX"):
        t["fct_price_daily"] += [{"symbol": s, "company_id": s if s[0] != "^" else None, "trade_date": d, "close": 50 + i * 0.05, "volume": 1000 + i % 7 * 100} for i, d in enumerate(days)]
    t["fct_macro"] = [{"series_id": s, "obs_date": d, "available_date_est": d, "value": 5.0 + i % 50 / 50} for s in dws.MACRO.values() for i, d in enumerate(days[::20])]
    for y in (2022, 2023):
        for k, v, lv, up in (("datacenter", 60.0 * (y - 2021), "top", None), ("other", 40.0, "top", None), ("hyperscale", 30.0, "detail", "datacenter")):
            t["fct_segment_revenue"].append({"company_id": "MRVL", "axis": "product", "category": k, "label": k.title(), "period_type": "Q", "fiscal_year": y, "fiscal_quarter": 1, "period_end": date(y, 3, 28),
                                             "calendar_year": y, "calendar_quarter": 1, "version": 1, "is_latest": True, "known_at": datetime(y, 5, 1), "value": v, "level": lv, "parent": up,
                                             "source": "reported", "quality": "ok"})
    publish.publish(store, "dwd", dwd.TABLES, "r1", t, {"build": "r1", "previous": None, "rows": {k: len(v) for k, v in t.items()}})
    return store


def test_from_dwd_to_report(lake):
    out = dws.run(lake)
    assert out["status"] == "succeeded", out["sources"]
    con = duckdb.connect()
    dwd_views(con, lake), dws_views(con, lake)
    n, = con.sql("SELECT count(*) FROM ads.framework_check WHERE company_id = 'AAA' AND trade_date = (SELECT max(trade_date) FROM dws.dws_valuation_daily)").fetchone()
    assert n == len(RULES)
    got = dict(con.sql("SELECT rule_id, status FROM ads.framework_check WHERE company_id = 'BBB' AND trade_date = DATE '2024-04-02'").fetchall())
    assert got["current_ratio"] == "pass" and got["earnings_stability"] == "fail" and got["peg"] in ("no_data", "fail") and got["credit"] in ("pass", "fail")
    text = report(con, "bbb")
    assert "BBB Inc" in text and "Graham" in text and "同業" in text and "AAA" in text
    assert "2016-" in report(con, "AAA", "2016-06-01").splitlines()[2]
    with pytest.raises(SystemExit):
        report(con, "ZZZ")


def test_segments_growth_comparison_and_point_in_time(lake):
    con = duckdb.connect()
    dwd_views(con, lake)
    get = lambda t: con.sql(f"SELECT category, revenue, yoy FROM {t} WHERE fiscal_year = 2023 ORDER BY 1").fetchall()  # noqa: E731
    assert get("dws.segment_quarterly") == [("datacenter", 120.0, 1.0), ("hyperscale", 30.0, 0.0), ("other", 40.0, 0.0)]
    assert get("dws.segment_quarterly_asof('2023-04-30')") == [] and [r[0] for r in get("ads.segment_compare")] == ["datacenter"]

    def q(sql, *args):
        cur = con.execute(sql, args)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    text = "\n".join(segments(q, "MRVL", datetime(2024, 1, 1)))
    assert "| Datacenter | 0.0 | 0.0 | +100.0% |" in text and "└ Hyperscale" in text and "**MRVL**" in text and segments(q, "BBB", datetime(2024, 1, 1)) == []


def test_a_build_older_than_the_code_does_not_stop_the_next_one(tmp_path):
    store = LocalStore(str(tmp_path / "old"))
    old = {k: {c: t for c, t in cols.items() if c != "superseded_at"} for k, cols in dwd.TABLES.items()}
    publish.publish(store, "dwd", old, "r0", {k: [] for k in old}, {"build": "r0", "previous": None, "rows": dict.fromkeys(old, 0)})
    made = dwd_views(duckdb.connect(), store)
    assert "dwd.fct_segment_revenue" in made and "dws.segment_quarterly" not in made
