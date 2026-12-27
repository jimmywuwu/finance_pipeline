"""DWD rules, one by one, and the publish step. Numbers marked (real) are Marvell's or NVIDIA's own filings."""
import json
from datetime import date, datetime

import duckdb
import pytest

from fp import publish
from fp.catalog import dwd_views
from fp.dwd import build as b
from fp.dwd import model as m
from fp.storage import LocalStore

D = date.fromisoformat


def dt(s):
    return datetime.fromisoformat(s if " " in s else s + " 21:00")


MRVL_CAL = m.fiscal_calendar([D("2015-01-31"), D("2016-01-30"), D("2017-01-28"), D("2018-02-03")],
                             [D(x) for x in ("2015-05-02", "2015-08-01", "2015-10-31", "2016-04-30", "2016-07-30", "2016-10-29", "2017-04-29", "2017-07-29", "2017-10-28",
                                             "2018-05-05")])


def fact(concept, start, end, value, known, acc, form="10-Q", unit="USD"):
    return {"concept": concept, "unit": unit, "period_start": start and D(start), "period_end": D(end), "value": value, "accession": acc, "form": form, "known_at": dt(known)}


# ---------- calendar ----------
def test_calendar_labels_and_open_year():
    by = {(p.fiscal_year, p.fiscal_quarter): p for p in MRVL_CAL}
    assert by[2017, 4].start == D("2016-10-30") and by[2017, 4].end == D("2017-01-28")
    assert by[2018, 4].end == D("2018-02-03")  # a 53-week year that ends in February is still fiscal 2018
    assert (by[2018, 3].weeks, by[2018, 4].weeks) == (13, 14)
    assert by[2019, 1].end == D("2018-05-05") and (2019, 2) not in by  # the open year has only what was filed
    assert by[2017, 3].calendar == (2016, 3)  # Aug-Oct is compared with the calendar third quarter


def test_calendar_fills_quarters_without_a_filing_from_facts():
    cal = m.fiscal_calendar([D("2017-12-31"), D("2018-12-31")], [], [D("2018-04-01"), D("2018-04-01"), D("2018-07-01")])
    q = {p.fiscal_quarter: p for p in cal if p.fiscal_year == 2018}
    assert (q[1].end, q[2].end, q[1].inferred, q[4].inferred) == (D("2018-04-01"), D("2018-07-01"), True, False)


def test_a_missing_annual_report_does_not_invent_quarters():
    cal = m.fiscal_calendar([D("2010-12-31"), D("2012-12-31")], [D("2011-03-31")])
    assert not [p for p in cal if p.fiscal_year == 2011]


@pytest.mark.parametrize("start,end,want", [
    ("2016-07-31", "2016-10-29", ("Q", 3)), ("2016-01-31", "2016-10-29", ("YTD", 3)), ("2016-01-31", "2017-01-28", ("FY", 4)),
    ("2015-11-01", "2016-10-29", None),  # trailing twelve months
    ("2016-10-01", "2016-12-31", None)])  # someone else's quarter
def test_locate(start, end, want):
    got = m.locate(MRVL_CAL, D(start), D(end), "flow")
    assert (got and (got[0], got[1].fiscal_quarter)) == want


# ---------- versions, reasons ----------
def test_reclassification_keeps_every_version_and_its_reason():  # (real) fiscal 2016 was recast twice, net income never moved
    y = ("2015-02-01", "2016-01-30")
    facts = [fact("Revenues", *y, v, k, a, "10-K") for v, k, a in ((2725.8e6, "2016-07-21", "A"), (2649.2e6, "2017-03-28", "B"), (2602.5e6, "2018-03-29", "C"))]
    facts += [fact("NetIncomeLoss", *y, -811.4e6, k, a, "10-K") for k, a in (("2016-07-21", "A"), ("2017-03-28", "B"), ("2018-03-29", "C"))]
    vs = m.company_financials("MRVL", facts, MRVL_CAL, {})[0]["revenue", "FY", 2016, 4]
    assert [(v.value / 1e6, v.reason) for v in vs] == [(2725.8, None), (2649.2, "reclassified"), (2602.5, "reclassified")]
    assert m.at(vs, dt("2016-12-31")).value == 2725.8e6 and m.at(vs, dt("2016-01-01")) is None


@pytest.mark.parametrize("old,new,anchor,want", [
    (100.0, 80.0, False, "restated"), (100.0, 80.0, None, "unknown"), (100.0, 100.3, True, "minor"), (100.0, -100.0, True, "sign_flip")])
def test_reasons(old, new, anchor, want):
    v = lambda x, k: m.Version(dt(k), x, x)  # noqa: E731
    assert m.why(v(old, "2020-01-01"), v(new, "2021-01-01"), anchor) == want


def test_split_is_a_revision_but_not_a_change():  # (real) NVIDIA fiscal 2023: 1.74 before the 10:1 split, 0.17 after
    cal = m.fiscal_calendar([D("2022-01-30"), D("2023-01-29")], [])
    y = ("2022-01-31", "2023-01-29")
    facts = [fact("EarningsPerShareDiluted", *y, v, k, a, "10-K", "USD/shares") for v, k, a in ((1.74, "2023-02-24", "A"), (1.74, "2024-02-21", "B"), (0.17, "2025-02-26", "C"))]
    facts += [fact("WeightedAverageNumberOfDilutedSharesOutstanding", *y, v, k, a, "10-K", "shares") for v, k, a in ((2507e6, "2023-02-24", "A"), (25070e6, "2025-02-26", "C"))]
    fin, _ = m.company_financials("NVDA", facts, cal, {"NVDA": [(D("2024-06-10"), 10.0)]})
    eps = fin["eps_diluted", "FY", 2023, 4]
    assert [(v.reported, v.factor, round(v.value, 4), v.reason) for v in eps] == [(1.74, 10.0, 0.174, None), (0.17, 1.0, 0.174, "split")]
    assert [round(v.value) for v in fin["shares_diluted", "FY", 2023, 4]] == [25070e6] * len(fin["shares_diluted", "FY", 2023, 4])


# ---------- computed values ----------
def quarters(full, nine, known_full="2017-03-28"):
    return [fact("Revenues", "2016-01-31", "2017-01-28", full, known_full, "K", "10-K"),
            fact("Revenues", "2016-01-31", "2016-10-29", nine, "2016-12-06", "Q3")]


def test_fourth_quarter_is_known_only_with_the_annual_report():
    vs = m.company_financials("X", quarters(2000.0, 1500.0), MRVL_CAL, {})[0]["revenue", "Q", 2017, 4]
    assert [(v.value, v.known_at, v.source, v.rule, v.quality) for v in vs] == [(500.0, dt("2017-03-28"), "derived", "FY-9M", "ok")]


def test_fourth_quarter_from_two_bases_is_marked():
    """(real) the fiscal 2017 annual report was on a new basis, the nine months before it still on the old one."""
    facts = quarters(2317.7, 1821.6) + [
        fact("Revenues", "2015-02-01", "2016-01-30", 2725.8, "2016-07-21", "K16", "10-K"), fact("Revenues", "2015-02-01", "2016-01-30", 2649.2, "2017-03-28", "K", "10-K"),
        fact("Revenues", "2016-01-31", "2016-10-29", 1734.6, "2017-12-04", "Q3b"), fact("Revenues", "2016-01-31", "2017-01-28", 2301.0, "2018-03-29", "K18", "10-K")]
    vs = m.company_financials("X", facts, MRVL_CAL, {})[0]["revenue", "Q", 2017, 4]
    assert (round(vs[0].value, 1), vs[0].quality) == (496.1, "mixed_basis")
    assert (round(vs[-1].value, 1), vs[-1].quality) == (566.4, "ok")


def test_reported_quarter_wins_over_the_computed_one():
    vs = m.company_financials("X", quarters(2000.0, 1500.0) + [fact("Revenues", "2016-10-30", "2017-01-28", 501.0, "2018-03-29", "K18", "10-K")], MRVL_CAL, {})[0]["revenue", "Q", 2017, 4]
    assert [(v.value, v.source, v.reason) for v in vs] == [(500.0, "derived", None), (501.0, "reported", "now_reported")]


def test_formula_only_where_not_reported():
    f = [fact("Revenues", "2016-01-31", "2016-04-30", 100.0, "2016-06-01", "A"), fact("CostOfRevenue", "2016-01-31", "2016-04-30", 40.0, "2016-06-01", "A")]
    g = lambda extra: m.company_financials("X", f + extra, MRVL_CAL, {})[0]["gross_profit", "Q", 2017, 1][-1]  # noqa: E731
    assert (g([]).value, g([]).rule) == (60.0, "revenue -cost_of_revenue")
    assert g([fact("GrossProfit", "2016-01-31", "2016-04-30", 59.0, "2016-06-01", "A")]).source == "reported"


# ---------- time ----------
def test_reaction_day_uses_new_york_time():
    days = [D("2026-12-01"), D("2026-12-02"), D("2026-12-04"), D("2026-07-01"), D("2026-07-02")]
    days.sort()
    assert m.reaction_day(datetime(2026, 12, 1, 20, 59), days) == D("2026-12-01")  # 15:59 in winter
    assert m.reaction_day(datetime(2026, 12, 1, 21, 0), days) == D("2026-12-02")
    assert m.reaction_day(datetime(2026, 7, 1, 20, 0), days) == D("2026-07-02")  # 16:00 in summer
    assert m.reaction_day(datetime(2026, 12, 3, 15, 0), days) == D("2026-12-04")  # not a session
    assert m.reaction_day(datetime(2026, 12, 4, 23, 0), days) is None  # the next session has not happened yet


def test_macro_dates():
    assert m.macro_available("CPIAUCSL", D("2026-11-01")) == ("monthly", D("2026-12-16"))
    assert m.macro_available("DGS10", D("2026-12-25")) == ("daily", D("2026-12-28"))


# ---------- publish ----------
@pytest.fixture
def lake(tmp_path):
    return LocalStore(str(tmp_path / "lake"))


def fake_build(monkeypatch, n=10, error=False):
    def go(self):
        self.t["fct_macro"] = [{"series_id": "X", "obs_date": D("2020-01-01") + i * m.DAY, "value": 1.0, "frequency": "daily", "available_date_est": D("2020-01-02")} for i in range(n)]
        if error:
            self.note("made_up", "error", detail="bad")
        return self.t
    monkeypatch.setattr(b.Builder, "build", go)


def count(lake):
    con = duckdb.connect()
    dwd_views(con, lake)
    return con.sql("SELECT count(*) FROM dwd.fct_macro").fetchone()[0]


def test_a_failed_check_keeps_the_previous_build(lake, monkeypatch):
    fake_build(monkeypatch)
    assert b.run(lake, run_id="b1")["status"] == "succeeded" and count(lake) == 10
    fake_build(monkeypatch, 11, error=True)
    assert b.run(lake, run_id="b2")["status"] == "failed" and count(lake) == 10
    fake_build(monkeypatch, 5)
    out = b.run(lake, run_id="b3")
    assert out["status"] == "failed" and "fct_macro: 10 -> 5" in out["sources"]["dwd"]["errors"][0] and count(lake) == 10
    assert json.loads(lake.get("dwd/_failed.json"))["run_id"] == "b3"
    for i, n in ((4, 12), (5, 13), (6, 14)):
        fake_build(monkeypatch, n)
        b.run(lake, run_id=f"b{i}")
    assert count(lake) == 14 and {k.split("/")[1] for k in lake.list("dwd/") if "build=" in k} == {"build=b5", "build=b6"}


def test_dry_run_writes_nothing(lake, monkeypatch):
    fake_build(monkeypatch)
    b.run(lake, dry_run=True)
    assert lake.list("") == []


# ---------- errors in the filed data ----------
def test_a_year_of_quarters_filed_under_the_wrong_year_is_dropped():  # (real) Amazon's annual report for 2012
    cal = m.fiscal_calendar([D("2011-12-31"), D("2012-12-31")], [D("2011-03-31"), D("2012-03-31")])
    fin, stats = m.company_financials("AMZN", [
        fact("Revenues", "2011-01-01", "2011-03-31", 9857.0, "2011-04-27", "a"), fact("Revenues", "2012-01-01", "2012-03-31", 13185.0, "2012-04-27", "b"),
        fact("Revenues", "2011-01-01", "2011-03-31", 13185.0, "2013-01-30", "c", "10-K"), fact("Revenues", "2011-10-01", "2011-12-31", 17431.0, "2012-02-01", "k", "10-K"),
        fact("Revenues", "2011-10-01", "2011-12-31", 21268.0, "2013-01-30", "c", "10-K")], cal, {})
    assert [v.value for v in fin["revenue", "Q", 2011, 1]] == [9857.0] and [v.value for v in fin["revenue", "Q", 2011, 4]] == [17431.0]
    assert stats["wrong_tag_dropped"] == 2


def test_share_counts_filed_in_thousands():
    q = [("2016-01-31", "2016-04-30", 500e3, "a"), ("2016-05-01", "2016-07-30", 501e6, "b"), ("2016-07-31", "2016-10-29", 502e6, "c")]
    fin, _ = m.company_financials("X", [fact("WeightedAverageNumberOfDilutedSharesOutstanding", s, e, v, e, a, unit="shares") for s, e, v, a in q], MRVL_CAL, {})
    v = fin["shares_diluted", "Q", 2017, 1][0]
    assert (v.value, v.reported, v.quality) == (500e6, 500e3, "scale_fixed")


def test_loss_per_share_without_its_minus_sign():
    s, e = "2016-01-31", "2016-04-30"
    fin, _ = m.company_financials("X", [fact("NetIncomeLoss", s, e, -43e6, "2016-06-01", "a"), fact("EarningsPerShareDiluted", s, e, -0.06, "2016-06-01", "a", unit="USD/shares"),
                                        fact("EarningsPerShareDiluted", s, e, 0.06, "2017-03-01", "b", unit="USD/shares")], MRVL_CAL, {})
    assert [v.value for v in fin["eps_diluted", "Q", 2017, 1]] == [-0.06]


def test_quarter_uses_the_concept_of_the_year_to_date():
    fin, _ = m.company_financials("X", [
        fact("ShareBasedCompensation", "2016-01-31", "2016-04-30", 10.0, "2016-06-01", "a"), fact("ShareBasedCompensation", "2016-01-31", "2016-07-30", 22.0, "2016-09-01", "b"),
        fact("AllocatedShareBasedCompensationExpense", "2016-05-01", "2016-07-30", 11.0, "2016-09-01", "b")], MRVL_CAL, {})
    v = fin["share_based_comp", "Q", 2017, 2][-1]
    assert (v.value, v.rule) == (12.0, "6M-Q1")


def test_near_equivalents_never_replace_the_real_concept_and_payments_are_positive():
    e = "2016-04-30"
    fin, _ = m.company_financials("X", [
        fact("CashAndCashEquivalentsAtCarryingValue", None, e, 100.0, "2016-06-01", "a"),
        fact("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", None, e, 120.0, "2017-06-01", "b"),
        fact("PaymentsToAcquirePropertyPlantAndEquipment", "2016-01-31", e, -11.9, "2016-06-01", "a")], MRVL_CAL, {})
    assert [v.value for v in fin["cash", "I", 2017, 1]] == [100.0]
    assert [(v.value, v.reported, v.quality) for v in fin["capex", "Q", 2017, 1]] == [(11.9, -11.9, "sign_fixed")]


def test_views_wide_and_point_in_time(lake):
    """Real Builder output shape, published and read back through the catalog."""
    y = ("2015-02-01", "2016-01-30")
    facts = [fact("Revenues", *y, v, k, a, "10-K") for v, k, a in ((2725.8, "2016-07-21", "A"), (2602.5, "2018-03-29", "C"))]
    fin, _ = m.company_financials("MRVL", facts, MRVL_CAL, {})
    rows = [{"company_id": "MRVL", "metric": k[0], "period_type": k[1], "fiscal_year": k[2], "fiscal_quarter": k[3], "period_end": D(y[1]), "version": i, "is_latest": i == len(vs),
             "known_at": v.known_at, "value": v.value, "revised": True, "source": v.source, "quality": v.quality} for k, vs in fin.items() for i, v in enumerate(vs, 1)]
    publish.publish(lake, "dwd", b.TABLES, "r1", {**{t: [] for t in b.TABLES}, "fct_financial": rows}, {"build": "r1", "previous": None, "rows": {t: 0 for t in b.TABLES}})
    con = duckdb.connect()
    dwd_views(con, lake)
    assert con.sql("SELECT revenue, first_known_at, last_changed_at, revised FROM dwd.financial_annual").fetchall() == [(2602.5, dt("2016-07-21"), dt("2018-03-29"), ["revenue"])]
    assert con.sql("SELECT value FROM dwd.fct_financial_asof('2017-01-15')").fetchall() == [(2725.8,)]
    assert con.sql("SELECT count(*) FROM dwd.fct_financial_asof('2016-01-15')").fetchone() == (0,)


def test_half_year_filed_under_the_wrong_year_is_dropped():  # (real) Intel, 10-Q of August 2024
    cal = m.fiscal_calendar([D("2021-12-25"), D("2022-12-31"), D("2023-12-30")], [D("2022-07-02"), D("2023-07-01")])
    fin, _ = m.company_financials("INTC", [
        fact("Revenues", "2021-12-26", "2022-07-02", 33674.0, "2022-07-28", "a"), fact("Revenues", "2023-01-01", "2023-07-01", 24664.0, "2023-07-27", "b"),
        fact("Revenues", "2021-12-26", "2022-07-02", 24664.0, "2024-08-01", "c")], cal, {})
    assert [v.value for v in fin["revenue", "YTD", 2022, 2]] == [33674.0]
