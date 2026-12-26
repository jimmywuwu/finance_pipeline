"""Offline tests of the ODS guarantees, with a fake HTTP layer."""
import json

import duckdb
import pytest

from fp.catalog import build
from fp.config import Config
from fp.http import HttpError, Response
from fp.ods import Context, Engine, run
from fp.sources.fred import Fred
from fp.sources.yahoo_prices import YahooPrices
from fp.storage import LocalStore


def yahoo_payload(sym, closes, start=1_700_000_000, splits=None):
    ts = [start + i * 86400 for i in range(len(closes))]
    return json.dumps({"chart": {"error": None, "result": [{
        "meta": {"symbol": sym, "currency": "USD", "gmtoffset": -18000, "exchangeTimezoneName": "America/New_York"},
        "timestamp": ts, "events": {"splits": splits or {}},
        "indicators": {"quote": [{"open": closes, "high": [c * 1.01 for c in closes], "low": [c * 0.99 for c in closes],
                                  "close": closes, "volume": [1000] * len(closes)}], "adjclose": [{"adjclose": closes}]}}]}}).encode()


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes  # url substring -> bytes | Exception

    def get(self, url, headers):
        for k, v in self.routes.items():
            if k in url:
                if isinstance(v, Exception):
                    raise v
                return Response(url, 200, v, "application/json", 1, 1)
        raise HttpError(f"HTTP 404 for {url}", 404, 1)


class OneSymbol(YahooPrices):
    def targets(self, ctx):
        return [t for t in super().targets(ctx) if t.key == "MRVL"]


class OneSeries(Fred):
    def targets(self, ctx):
        return [t for t in super().targets(ctx) if t.key == "DGS10"]


@pytest.fixture
def lake(tmp_path):
    return LocalStore(str(tmp_path / "lake"))


def ingest(lake, routes, src, run_id):
    import fp.ods as ods
    ctx = Context(Config(store="", s3_endpoint=None, sec_user_agent=None), lake, run_id, http=FakeHttp(routes))
    eng = Engine(ctx)
    out = eng.ingest(src)
    eng.close()
    return out


def files(lake, prefix):
    return [k for k in lake.list(prefix)]


def test_rerun_is_idempotent_and_unchanged_is_logged(lake):
    body = yahoo_payload("MRVL", [10.0 + i for i in range(30)])
    o1 = ingest(lake, {"MRVL": body}, OneSymbol(), "r1")
    o2 = ingest(lake, {"MRVL": body}, OneSymbol(), "r2")
    assert (o1.new, o1.parsed, o2.new, o2.unchanged, o2.parsed) == (1, 1, 0, 1, 0)
    assert len(files(lake, "raw/yahoo_prices/")) == 2  # payload + meta, once
    assert len(files(lake, "ods/price_bar/")) == 1
    log = [json.loads(l) for k in files(lake, "manifest/fetch/") for l in lake.get(k).decode().splitlines()]
    assert [r["outcome"] for r in sorted(log, key=lambda r: r["run_id"])] == ["new", "unchanged"]
    assert log[0]["first_seen_at"] == log[1]["first_seen_at"]  # knowledge time is the first fetch, not the latest


def test_lineage_columns(lake):
    ingest(lake, {"MRVL": yahoo_payload("MRVL", [10.0] * 25)}, OneSymbol(), "r1")
    con, _ = build(lake)
    row = con.sql("SELECT count(*), count(DISTINCT _raw_sha256), any_value(_parser_version), any_value(_run_id) FROM ods.price_bar").fetchone()
    assert row == (25, 1, "1", "r1")
    sha = con.sql("SELECT any_value(_raw_sha256) FROM ods.price_bar").fetchone()[0]
    assert lake.exists(f"raw/yahoo_prices/{sha[:2]}/{sha}.json.gz")


def test_contract_violation_is_quarantined(lake):
    o = ingest(lake, {"MRVL": yahoo_payload("AMD", [10.0] * 25)}, OneSymbol(), "r1")
    assert o.quarantined == 1 and o.failed()
    assert not files(lake, "ods/price_bar/")
    q = json.loads(lake.get(files(lake, "quarantine/yahoo_prices/")[0]))
    assert "asked for MRVL" in q["errors"][0]


def test_history_drift_quarantines_and_can_be_released(lake):
    ingest(lake, {"MRVL": yahoo_payload("MRVL", [10.0] * 30)}, OneSymbol(), "r1")
    drifted = yahoo_payload("MRVL", [10.0] * 10 + [12.0] * 20 + [12.5])  # past closes rewritten without a split
    o = ingest(lake, {"MRVL": drifted}, OneSymbol(), "r2")
    assert o.quarantined == 1
    qk = [k for k in files(lake, "quarantine/") if k.endswith(".json")][0]
    sha = qk.rsplit("/", 1)[1].removesuffix(".json")
    lake.put(f"quarantine/yahoo_prices/{sha}.accepted.json", json.dumps({"by": "test", "reason": "checked vs filings"}).encode())
    o = ingest(lake, {"MRVL": drifted}, OneSymbol(), "r3")
    assert o.parsed == 1 and o.quarantined == 0


def test_new_split_rescales_history_without_alarm(lake):
    ingest(lake, {"MRVL": yahoo_payload("MRVL", [20.0] * 30)}, OneSymbol(), "r1")
    split_ts = 1_700_000_000 + 30 * 86400
    after = yahoo_payload("MRVL", [10.0] * 31, splits={str(split_ts): {"date": split_ts, "numerator": 2, "denominator": 1}})
    o = ingest(lake, {"MRVL": after}, OneSymbol(), "r2")
    assert o.parsed == 1 and o.quarantined == 0 and o.warnings == 1


def test_fetch_error_is_logged_and_fails_run(lake):
    o = ingest(lake, {"MRVL": HttpError("HTTP 503", 503, 5)}, OneSymbol(), "r1")
    assert o.fetch_errors == 1 and o.failed()
    log = [json.loads(l) for k in files(lake, "manifest/fetch/") for l in lake.get(k).decode().splitlines()]
    assert log[0]["outcome"] == "error" and log[0]["attempts"] == 5


def test_reparse_rebuilds_from_raw_only(lake):
    csv1 = b"observation_date,DGS10\n2024-01-02,3.95\n2024-01-03,.\n"
    csv2 = csv1 + b"2024-01-04,3.99\n"
    ingest(lake, {"DGS10": csv1}, OneSeries(), "r1")
    ingest(lake, {"DGS10": csv2}, OneSeries(), "r2")
    con, _ = build(lake)
    before = con.sql("SELECT * EXCLUDE (_run_id) FROM ods.fred_observation ORDER BY ALL").fetchall()
    for k in files(lake, "ods/") + files(lake, "state/"):
        (lake.root / k).unlink()

    class V2(OneSeries):
        pass

    cfg = Config(store=str(lake.root), s3_endpoint=None, sec_user_agent=None)
    s = run(cfg, lake, [V2()], replay=True)
    assert s["status"] == "succeeded"
    con, _ = build(lake)
    after = con.sql("SELECT * EXCLUDE (_run_id) FROM ods.fred_observation ORDER BY ALL").fetchall()
    assert before == after
    latest = con.sql("SELECT count(*) FROM ods.fred_observation_latest").fetchone()[0]
    assert latest == 3


def test_fred_rejects_html(lake):
    o = ingest(lake, {"DGS10": b"<!DOCTYPE html><html>blocked</html>"}, OneSeries(), "r1")
    assert o.quarantined == 1
