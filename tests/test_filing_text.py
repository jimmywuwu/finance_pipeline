"""The words of filings: HTML to text, and text to numbered items."""
import pytest

from fp.sources.base import ContractError
from fp.sources.sec_filing_text import SecFilingText, document_url, sections, to_text

TENK = """<html><head><title>x</title></head><body><div style="display: none"><p>hidden <b>facts</p></div>
<table><tr><td>Item 1.</td><td>Business</td><td>3</td></tr><tr><td>Item 1A.</td><td>Risk Factors</td><td>9</td></tr></table>
<p><b>Item&nbsp;1.</b> Business</p><p>We design chips &amp; sell them.</p><p>""" + "Our strategy is focus. " * 30 + """</p><p>Item 7 of this report has more.</p><p>Item 1. Business (continued)</p><p>Last words.</p>
<p>PART I &mdash; Item 1A. Risk Factors</p><p>""" + "We depend on few customers. " * 20 + "</p></body></html>"


def test_annual_report_is_cut_at_headings_not_at_the_contents_or_references():
    rows = sections(to_text(TENK.encode()))
    assert [(r["item"], r["title"]) for r in rows] == [("1", "Business"), ("1A", "Risk Factors")]
    assert "design chips & sell" in rows[0]["text"] and "Last words." in rows[0]["text"] and "Item 7 of this" in rows[0]["text"] and "hidden" not in rows[0]["text"]


def test_event_items_and_signature():
    doc = b"<html><p>Item 2.01 Completion of Acquisition</p><p>On July 6, 2018 the company completed its acquisition of Cavium, Inc.</p><p>Item 9.01. Exhibits</p><p>" + b"x " * 100 + b"</p><p>SIGNATURE</p><p>Jane</p></html>"
    rows = SecFilingText().parse(doc, "1058057_0001-18-1_event")["sec_filing_item"]
    assert [r["item"] for r in rows] == ["2.01", "9.01"] and "Cavium" in rows[0]["text"] and "Jane" not in rows[1]["text"]


def test_plain_text_and_what_cannot_be_cut():
    old = "<PAGE>\nITEM 5. OTHER EVENTS\n" + "Marvell acquired Galileo. " * 20
    assert sections(to_text(old.encode()))[0]["item"] == "5"
    s = SecFilingText()
    t = s.parse(b"<p>" + b"no items here " * 30 + b"</p>", "1_a_annual")
    assert t["sec_filing_item"][0]["item"] == "all" and s.check(t, "1_a_annual", None).warnings
    with pytest.raises(ContractError):
        s.parse(b"<html></html>", "1_a_event")


def test_events_with_the_reaction_of_the_share():
    import duckdb

    from fp.catalog import text_views
    con = duckdb.connect()
    con.execute("""CREATE SCHEMA ods; CREATE SCHEMA dwd;
        CREATE TABLE ods.sec_filing_item_latest AS SELECT 1::BIGINT AS cik, 'a-1' AS accession_number, 'event' AS kind, '2.01' AS item, 'Completion' AS title, 1 AS position, 3 AS chars, 'abc' AS text;
        CREATE TABLE dwd.fct_filing AS SELECT 'MRVL' AS company_id, 1::BIGINT AS cik, 'a-1' AS accession_number, '8-K' AS form, DATE '2018-07-06' AS filing_date, NULL::DATE AS report_date,
            DATE '2018-07-06' AS reaction_date, 'd.htm' AS primary_document;
        CREATE TABLE dwd.fct_price_daily AS SELECT 'MRVL' AS symbol, DATE '2018-07-06' AS trade_date, 0.02::DOUBLE AS return_1d""")
    text_views(con)
    assert con.sql("SELECT company_id, item, reaction, url FROM dwd.company_event").fetchall() == [("MRVL", "2.01", 0.02, "https://www.sec.gov/Archives/edgar/data/1/a1/d.htm")]


def test_a_report_with_only_an_index_of_items_is_kept_whole():
    doc = b"<p>" + b"</p><p>".join([b"Our transformation. " * 40] * 5) + b"</p><p>Item 1. Business pages 4-9</p><p>Item 1A. Risk Factors page 50</p>"
    rows = SecFilingText().parse(doc, "1_a_annual")["sec_filing_item"]
    assert [r["item"] for r in rows] == ["all"] and "transformation" in rows[0]["text"]


def test_a_complete_submission_of_before_2001_gives_its_first_document():
    assert document_url(5, "0001-00-7", "0001.txt").endswith("/5/0001007/0001-00-7.txt") and document_url(5, "0001-00-7", "a10-k.txt").endswith("/a10-k.txt")
    doc = "<SEC-DOCUMENT>x\n<SEC-HEADER>h</SEC-HEADER>\n<DOCUMENT>\n<TYPE>10-K\nITEM 1. BUSINESS\nWe make chips.\n</DOCUMENT>\n<DOCUMENT>\n<TYPE>EX-27\nITEM 9. exhibit\n</DOCUMENT>"
    assert [r["item"] for r in sections(to_text(doc.encode()))] == ["1"]
