"""DuckDB catalog over the lake: ods.<table>_latest (each target's newest snapshot),
ods.<table>_asof(ts) (the snapshots as we knew them at ts), ods.<table> (the stored changes, _op '+' / '-') and meta.* (fetch/parse manifests, runs, quarantine). Views only: the lake stays the source of truth."""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import urlparse

import duckdb

from .sources import registry
from .storage import S3Store, Store


def connect(store: Store, db: str = ":memory:") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(db)
    if isinstance(store, S3Store):
        con.execute("INSTALL httpfs; LOAD httpfs")  # INSTALL does nothing when it is already there
        ep = urlparse(store.endpoint or "https://s3.amazonaws.com")
        con.execute(f"""CREATE OR REPLACE SECRET lake (TYPE s3, KEY_ID '{os.environ.get("AWS_ACCESS_KEY_ID", "")}',
            SECRET '{os.environ.get("AWS_SECRET_ACCESS_KEY", "")}', ENDPOINT '{ep.netloc}', URL_STYLE 'path',
            USE_SSL {str(ep.scheme == "https").lower()}, REGION '{os.environ.get("AWS_DEFAULT_REGION", "us-east-1")}')""")
    con.execute("CREATE SCHEMA IF NOT EXISTS ods; CREATE SCHEMA IF NOT EXISTS meta")
    return con


def build(store: Store, db: str = ":memory:") -> tuple[duckdb.DuckDBPyConnection, list[str]]:
    con, made = connect(store, db), []
    for src in registry().values():
        for table in src.tables:
            prefix = f"ods/{table}/parser={src.parser_version}/"
            if not store.list(prefix):
                continue
            glob = store.uri(prefix) + "*.parquet" if isinstance(store, S3Store) else os.path.join(store.uri(prefix), "*.parquet")
            con.execute(f"CREATE OR REPLACE VIEW ods.{table} AS SELECT * FROM read_parquet('{glob}', union_by_name=true)")
            # a row belongs to a snapshot when the last thing that happened to it was '+'
            pick = """SELECT * EXCLUDE (_seq, _op, _row_id, rn) FROM (SELECT *, row_number() OVER (PARTITION BY _target, _row_id ORDER BY _seq DESC) AS rn
                FROM ods.{t} {where}) WHERE rn = 1 AND _op = '+'"""
            con.execute(f"CREATE OR REPLACE VIEW ods.{table}_latest AS " + pick.format(t=table, where=""))
            con.execute(f"CREATE OR REPLACE MACRO ods.{table}_asof(ts) AS TABLE " + pick.format(t=table, where="WHERE _first_seen_at <= ts::TIMESTAMP"))
            made += [f"ods.{table}", f"ods.{table}_latest", f"ods.{table}_asof(ts)"]
    for name, prefix, pattern, reader in [
        ("fetch_log", "manifest/fetch/", "**/*.jsonl", "read_json_auto"),
        ("parse_log", "manifest/parse/", "**/*.jsonl", "read_json_auto"),
        ("runs", "runs/", "*.json", "read_json_auto"),
    ]:
        if not store.list(prefix):
            continue
        root = store.uri(prefix)
        glob = root + pattern if isinstance(store, S3Store) else os.path.join(root, pattern)
        con.execute(f"CREATE OR REPLACE VIEW meta.{name} AS SELECT * FROM {reader}('{glob}', union_by_name=true)")
        made.append(f"meta.{name}")
    made += dwd_views(con, store) + dws_views(con, store)
    return con, made


def _computed(con, views) -> list[str]:
    """Views written for the newest columns. The live build may be older than the code: then they are missing until the next build, which must still be able to start."""
    try:
        return views(con)
    except (duckdb.BinderException, duckdb.CatalogException) as e:
        print(f"computed views skipped, the live build is older than the code: {str(e).splitlines()[0]}", file=sys.stderr)
        return []


def dwd_views(con: duckdb.DuckDBPyConnection, store: Store) -> list[str]:
    """dwd.* of the live build, plus one-row-per-period wide views and point-in-time access."""
    if not store.exists("dwd/_current.json"):
        return []
    from .dwd.metrics import METRICS
    cur = json.loads(store.get("dwd/_current.json"))
    con.execute("CREATE SCHEMA IF NOT EXISTS dwd")
    for t in cur["rows"]:
        con.execute(f"CREATE OR REPLACE VIEW dwd.{t} AS SELECT * FROM read_parquet('{store.uri(f'dwd/build={cur["build"]}/{t}.parquet')}', hive_partitioning = false)")
    con.execute("CREATE OR REPLACE VIEW dwd.fct_financial_latest AS SELECT * FROM dwd.fct_financial WHERE is_latest")
    con.execute("""CREATE OR REPLACE MACRO dwd.fct_financial_asof(ts) AS TABLE SELECT * FROM dwd.fct_financial WHERE known_at <= ts::TIMESTAMP
        QUALIFY row_number() OVER (PARTITION BY company_id, metric, period_type, fiscal_year, fiscal_quarter ORDER BY version DESC) = 1""")
    cols = ", ".join(f"max(value) FILTER (metric = '{x}') AS {x}" for x in METRICS)
    # revised / basis_warning name the metrics of the row that were changed later, or computed from inputs that may not match
    marks = ("list_sort(list(DISTINCT metric) FILTER (revised)) AS revised, "
             "list_sort(list(DISTINCT metric) FILTER (quality NOT IN ('ok', 'scale_fixed', 'sign_fixed'))) AS basis_warning")
    for name, flow, extra in (("financial_quarterly", "Q", ", fiscal_quarter, calendar_year, calendar_quarter"), ("financial_annual", "FY", "")):
        only = " AND fiscal_quarter = 4" if flow == "FY" else ""
        con.execute(f"""CREATE OR REPLACE VIEW dwd.{name} AS SELECT company_id, fiscal_year{extra}, max(period_end) AS period_end,
            min(first_known_at) FILTER (metric IN ('net_income', 'revenue')) AS first_known_at, max(known_at) AS last_changed_at, {cols}, {marks}
            FROM (SELECT *, min(known_at) OVER (PARTITION BY company_id, metric, period_type, fiscal_year, fiscal_quarter) AS first_known_at FROM dwd.fct_financial)
            WHERE is_latest AND period_type IN ('{flow}', 'I'){only} GROUP BY company_id, fiscal_year{extra}
            HAVING count(*) FILTER (metric IN ('net_income', 'revenue')) > 0""")
    more = []
    if "fct_segment_revenue" in cur["rows"]:  # not in builds made before this table existed
        from .ads.segments import views
        more = _computed(con, views)
    if con.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = 'ods' AND table_name = 'sec_filing_item_latest'").fetchone():
        more += _computed(con, text_views)
    return more + [f"dwd.{t}" for t in (*cur["rows"], "fct_financial_latest", "fct_financial_asof(ts)", "financial_quarterly", "financial_annual")]


def text_views(con) -> list[str]:
    """The words of the filings with company, dates and, for events, what the share did on the first day it could react."""
    con.execute("""CREATE OR REPLACE VIEW dwd.filing_text AS SELECT f.company_id, f.form, f.filing_date, f.report_date, t.item, t.title, t.chars, t.text, t.position, t.kind, f.accession_number, f.reaction_date,
        'https://www.sec.gov/Archives/edgar/data/' || t.cik || '/' || replace(f.accession_number, '-', '') || '/' ||
            CASE WHEN regexp_full_match(f.primary_document, '[0-9]{4}[.]txt') THEN f.accession_number || '.txt' ELSE f.primary_document END AS url
        FROM ods.sec_filing_item_latest t JOIN dwd.fct_filing f ON f.cik = t.cik AND f.accession_number = t.accession_number""")
    con.execute("""CREATE OR REPLACE VIEW dwd.company_event AS SELECT t.*, p.return_1d AS reaction FROM dwd.filing_text t
        LEFT JOIN dwd.fct_price_daily p ON p.symbol = t.company_id AND p.trade_date = t.reaction_date WHERE t.kind = 'event'""")
    return ["dwd.filing_text", "dwd.company_event"]


def dws_views(con: duckdb.DuckDBPyConnection, store: Store) -> list[str]:
    """dws.* of the live build, and ads.* (the schools' rules, computed on read)."""
    if not store.exists("dws/_current.json"):
        return []
    from .ads.rules import views
    cur = json.loads(store.get("dws/_current.json"))
    con.execute("CREATE SCHEMA IF NOT EXISTS dws")
    for t in cur["rows"]:
        con.execute(f"CREATE OR REPLACE VIEW dws.{t} AS SELECT * FROM read_parquet('{store.uri(f'dws/build={cur["build"]}/{t}.parquet')}', hive_partitioning = false)")
    return [f"dws.{t}" for t in cur["rows"]] + _computed(con, views)
