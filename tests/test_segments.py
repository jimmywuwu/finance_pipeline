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
