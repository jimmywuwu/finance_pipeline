"""Segment numbers from the XBRL instance document of one filing."""
import json

import pytest

from fp.sources.base import ContractError
from fp.sources.sec_segments import SecSegments, instance_name

DOC = b"""<?xml version="1.0"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:us-gaap="http://fasb.org/us-gaap/2025"
      xmlns:mrvl="http://www.marvell.com/20260131" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
<context id="total"><entity><identifier scheme="http://www.sec.gov/CIK">0001835632</identifier></entity><period><startDate>2025-02-02</startDate><endDate>2026-01-31</endDate></period></context>
<context id="dc"><entity><identifier scheme="http://www.sec.gov/CIK">0001835632</identifier><segment><xbrldi:explicitMember dimension="us-gaap:ProductOrServiceAxis">mrvl:DataCenterMember</xbrldi:explicitMember></segment></entity>
  <period><startDate>2025-02-02</startDate><endDate>2026-01-31</endDate></period></context>
<context id="fv"><entity><identifier scheme="http://www.sec.gov/CIK">0001835632</identifier><segment><xbrldi:explicitMember dimension="us-gaap:FairValueByFairValueHierarchyLevelAxis">us-gaap:FairValueInputsLevel1Member</xbrldi:explicitMember></segment></entity>
  <period><instant>2026-01-31</instant></period></context>
<unit id="usd"><measure>iso4217:USD</measure></unit>
<us-gaap:Revenues contextRef="total" unitRef="usd" decimals="-5">8194600000</us-gaap:Revenues>
<us-gaap:Revenues contextRef="dc" unitRef="usd" decimals="-5">6000000000</us-gaap:Revenues>
<us-gaap:Revenues contextRef="dc" unitRef="usd" decimals="-5">6000000000</us-gaap:Revenues>
<mrvl:Other contextRef="dc" unitRef="usd" xsi:nil="true"/>
<us-gaap:Assets contextRef="fv" unitRef="usd" decimals="-5">1</us-gaap:Assets>
</xbrl>"""
KEY = "1835632_0001835632-26-000001"


def test_only_facts_with_business_dimensions_once():
    rows = SecSegments().parse(DOC, KEY)["sec_segment_fact"]
    assert rows == [{"cik": 1835632, "accession_number": "0001835632-26-000001", "taxonomy": "us-gaap", "concept": "Revenues", "unit": "USD", "period_start": "2025-02-02",
                     "period_end": "2026-01-31", "value": 6e9, "decimals": "-5", "dimensions": {"ProductOrServiceAxis": "mrvl:DataCenterMember"}}]


def test_wrong_company_or_not_xbrl_is_rejected():
    with pytest.raises(ContractError):
        SecSegments().parse(DOC, "1_x")
    with pytest.raises(ContractError):
        SecSegments().parse(b"<html/>", KEY)


@pytest.mark.parametrize("names,want", [
    (["FilingSummary.xml", "mrvl-20260131.htm", "mrvl-20260131_htm.xml", "mrvl-20260131_lab.xml"], "mrvl-20260131_htm.xml"),
    (["R2.xml", "nvda-20150125_cal.xml", "nvda-20150125.xml", "nvda-20150125.xsd"], "nvda-20150125.xml"), (["a.htm"], None)])
def test_finds_the_instance_document(names, want):
    assert instance_name([{"name": n} for n in names]) == want


def test_index_leads_to_the_document():
    from fp.sources.base import Target
    t = Target(KEY + "-index", "https://www.sec.gov/Archives/edgar/data/1835632/000183563226000001/index.json")
    got = SecSegments().expand(t, json.dumps({"directory": {"item": [{"name": "a-20260131_htm.xml"}]}}).encode())
    assert [(x.key, x.url.rsplit("/", 1)[1]) for x in got] == [(KEY, "a-20260131_htm.xml")]


# ---------- DWD: revenue by category ----------
from datetime import date, datetime  # noqa: E402

from fp.dwd import segments as sg  # noqa: E402
from fp.dwd.model import fiscal_calendar  # noqa: E402

CAL = fiscal_calendar([date(2025, 1, 31), date(2026, 1, 31)], [date(2025, 4, 30), date(2025, 7, 31), date(2025, 10, 31), date(2026, 4, 30)])


def f(member, start, end, value, acc, known, axis="ProductOrServiceAxis", **more):
    return {"accession_number": acc, "concept": "Revenues", "period_start": date.fromisoformat(start), "period_end": date.fromisoformat(end), "value": value * 1e6, "decimals": "-6",
            "dimensions": {axis: member, **more}, "known_at": datetime.fromisoformat(known)}


def test_names_survive_spelling():
    assert sg.name("nvda:DatacenterMember")[0] == sg.name("nvda:DataCenterMember")[0] and sg.name("nvda:OEMandIPMember")[0] == sg.name("nvda:OEMIPMember")[0]
    assert sg.name("mrvl:CommunicationsAndOtherMember")[1] == "Communications And Other"


def test_only_one_business_dimension():
    assert sg.axis_of({"ConsolidationItemsAxis": "us-gaap:OperatingSegmentsMember", "StatementBusinessSegmentsAxis": "a:XMember"}) == ("segment", "a:XMember")
    assert sg.axis_of({"ConsolidationItemsAxis": "us-gaap:MaterialReconcilingItemsMember", "StatementBusinessSegmentsAxis": "a:XMember"}) is None
    assert sg.axis_of({"StatementBusinessSegmentsAxis": "country:TW"}) is None and sg.axis_of({"ProductOrServiceAxis": "a:X", "StatementGeographicalAxis": "country:US"}) is None


def test_parts_are_not_counted_twice():  # (real) NVIDIA, quarter of October 2026
    v = {"datacenter": 107610e6, "edgecomputing": 8234e6, "hyperscale": 60136e6, "aiclouds": 47474e6}
    got = sg.levels([115844e6], v, 1e6)
    assert got == {"datacenter": ("top", None), "edgecomputing": ("top", None), "hyperscale": ("detail", "datacenter"), "aiclouds": ("detail", "datacenter")}
    assert sg.levels([200000e6], v, 1e6) == {} and sg.levels([100.0], {"all": 100.0}, 1) == {}


def test_fourth_quarter_and_categories_changed_later():
    fs = []
    for i, (s, e, k) in enumerate([("2025-02-01", "2025-04-30", "2025-05-30"), ("2025-05-01", "2025-07-31", "2025-08-30"), ("2025-08-01", "2025-10-31", "2025-11-30")]):
        fs += [f("x:AMember", s, e, 60, f"q{i}", k), f("x:BMember", s, e, 40, f"q{i}", k)]
    fs += [f("x:AMember", "2025-02-01", "2026-01-31", 260, "k", "2026-03-15"), f("x:BMember", "2025-02-01", "2026-01-31", 170, "k", "2026-03-15")]
    totals = {("Q", 2025, 1): [100e6], ("Q", 2025, 2): [100e6], ("Q", 2025, 3): [100e6], ("FY", 2025, 4): [430e6]}
    # calendar years here are named by the year that holds most of the closing week
    totals = {(p, y + 1, q): v for (p, y, q), v in totals.items()}
    rows, odd = sg.segment_revenue(fs, CAL, totals)
    q4 = [r for r in rows if r["period_type"] == "Q" and r["fiscal_quarter"] == 4]
    assert not odd and [(r["category"], r["value"] / 1e6, r["level"], r["source"], r["quality"]) for r in q4] == [("a", 80, "top", "derived", "ok"), ("b", 50, "top", "derived", "ok")]
    # next year's first report moves something from B to A: a new version of the quarter; the fourth quarter keeps the old split and says so
    fs += [f("x:AMember", "2025-02-01", "2025-04-30", 70, "n", "2026-05-30"), f("x:BMember", "2025-02-01", "2025-04-30", 30, "n", "2026-05-30")]
    rows, _ = sg.segment_revenue(fs, CAL, totals)
    a = {(r["fiscal_quarter"], r["version"]): (r["value"] / 1e6, r["quality"]) for r in rows if r["category"] == "a" and r["period_type"] == "Q"}
    assert a[1, 1] == (60, "ok") and a[1, 2] == (70, "ok") and a[4, 1] == (80, "older_basis")


def test_old_and_new_categories_of_one_period():  # (real) Marvell, fiscal 2027: four markets became one
    old = [f(f"x:{k}Member", "2025-02-01", "2025-04-30", v, "a", "2025-05-30") for k, v in (("DataCenter", 60), ("Consumer", 25), ("Carrier", 15))]
    new = [f(f"x:{k}Member", "2025-02-01", "2025-04-30", v, "b", "2026-05-30") for k, v in (("DataCenter", 60), ("Other", 40))]
    rows, _ = sg.segment_revenue(old + new, CAL, {("Q", 2026, 1): [100e6]})
    assert {r["category"]: r["superseded_at"] and r["superseded_at"].year for r in rows} == {"datacenter": None, "other": None, "consumer": 2026, "carrier": 2026}


def test_a_fourth_quarter_that_cannot_be_is_marked():  # (real) Broadcom, fiscal 2025: subscriptions came out at minus 0.9 billion
    fs = [f(f"x:{k}Member", "2025-02-01", "2025-10-31", v, "q", "2025-11-30") for k, v in (("Product", 150), ("Service", 150))]
    fs += [f(f"x:{k}Member", "2025-02-01", "2026-01-31", v, "k", "2026-03-15") for k, v in (("Product", 260), ("Service", 140))]
    rows, _ = sg.segment_revenue(fs, CAL, {("YTD", 2026, 3): [300e6], ("FY", 2026, 4): [400e6]})
    assert {(r["category"], r["quality"]) for r in rows if r["period_type"] == "Q"} == {("product", "mixed_basis"), ("service", "mixed_basis")}
    assert sg.name("nvda:GraphicsSegmentMember") == sg.name("nvda:GraphicsMember")


def test_fourth_quarter_of_a_category_whose_quarters_came_later():  # (real) Marvell, fiscal 2026, communications and other
    ends = [("2025-02-01", "2025-04-30", "2026-05-30"), ("2025-05-01", "2025-07-31", "2026-08-30"), ("2025-08-01", "2025-10-31", "2026-11-30")]
    fs = [f(f"x:{k}Member", "2025-02-01", "2026-01-31", v, "k", "2026-03-15") for k, v in (("A", 300), ("B", 130))]
    fs += [f(f"x:{k}Member", s, e, v, f"n{i}", known) for i, (s, e, known) in enumerate(ends) for k, v in (("A", 70), ("B", 30))]
    rows, _ = sg.segment_revenue(fs, CAL, {("FY", 2026, 4): [430e6], ("Q", 2026, 4): [130e6]})
    assert [(r["value"] / 1e6, r["quality"], r["known_at"].month) for r in rows if r["fiscal_quarter"] == 4 and r["period_type"] == "Q"] == [(90, "ok", 11), (40, "ok", 11)]


def test_fourth_quarters_that_do_not_make_the_total():
    fs = [f(f"x:{k}Member", "2025-02-01", "2025-10-31", v, "q", "2025-11-30") for k, v in (("A", 100), ("B", 150))]
    fs += [f(f"x:{k}Member", "2025-02-01", "2026-01-31", v, "k", "2026-03-15") for k, v in (("A", 200), ("B", 200))]
    rows, _ = sg.segment_revenue(fs, CAL, {("FY", 2026, 4): [400e6], ("Q", 2026, 4): [100e6]})
    assert {r["quality"] for r in rows if r["period_type"] == "Q"} == {"mixed_basis"}
