"""DuckDB catalog over the lake: ods.<table>_latest (each target's newest snapshot),
ods.<table>_asof(ts) (the snapshots as we knew them at ts), ods.<table> (the stored changes, _op '+' / '-') and meta.* (fetch/parse manifests, runs, quarantine). Views only: the lake stays the source of truth."""
from __future__ import annotations

import os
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
    return con, made
