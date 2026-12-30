"""fp: finance_pipeline CLI.

  fp ingest [SOURCE ...] [--only KEY,...]   fetch + parse (default: all sources, in dependency order)
  fp reparse [SOURCE ...]                   rebuild ODS from raw/ for the current parser versions
  fp dwd [--dry-run]                        rebuild the cleaned model (dwd.*) from ODS and publish it if its checks pass
  fp dws [--dry-run]                        rebuild the shared metrics (dws.*, and through them ads.*) from DWD
  fp accept SOURCE SHA --by NAME --reason   release a reviewed snapshot from quarantine
  fp raw SOURCE SHA                         print a stored payload exactly as it was received
  fp status [-n N]                          recent runs, quarantine
  fp catalog [--db FILE]                    write a DuckDB file with views over the lake
  fp report TICKER [--date D]               one page on a company: trend, valuation, peers, each school's checks
  fp sql "SELECT ...; ..."                     query the lake through the catalog

Configuration comes from the environment: FP_STORE, S3_ENDPOINT, SEC_USER_AGENT, FRED_API_KEY, AWS_* (see README).
"""
from __future__ import annotations

import argparse
import json
import signal
import sys

from .config import Config
from .ods import run, utcnow
from .sources import registry
from .storage import open_store


def pick(names: list[str]):
    reg = registry()
    unknown = [n for n in names if n not in reg]
    if unknown:
        sys.exit(f"unknown source(s) {unknown}; available: {list(reg)}")
    return [reg[n] for n in reg if not names or n in names]  # keep dependency order


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest"); p.add_argument("sources", nargs="*"); p.add_argument("--only", default="")
    p = sub.add_parser("reparse"); p.add_argument("sources", nargs="*")
    p = sub.add_parser("dwd"); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("dws"); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("accept"); p.add_argument("source"); p.add_argument("sha"); p.add_argument("--by", required=True); p.add_argument("--reason", required=True)
    p = sub.add_parser("raw"); p.add_argument("source"); p.add_argument("sha")
    p = sub.add_parser("status"); p.add_argument("-n", type=int, default=5)
    p = sub.add_parser("catalog"); p.add_argument("--db", default="warehouse.duckdb")
    p = sub.add_parser("report"); p.add_argument("tickers", nargs="+"); p.add_argument("--date")
    p = sub.add_parser("sql"); p.add_argument("query")
    a = ap.parse_args(argv)
    # Kubernetes stops a job with SIGTERM (timeout, user stop): unwind so manifests and the run record are still written
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    cfg = Config.from_env()
    store = open_store(cfg.store, cfg.s3_endpoint)

    if a.cmd in ("ingest", "reparse"):
        only = {x for x in a.only.split(",") if x} if a.cmd == "ingest" else None
        summary = run(cfg, store, pick(a.sources), only=only or None, replay=a.cmd == "reparse")
        print(json.dumps(summary, indent=1))
        return 0 if summary["status"] == "succeeded" else 1

    if a.cmd in ("dwd", "dws"):
        from importlib import import_module
        out = import_module(f".{a.cmd}.build", __package__).run(store, dry_run=a.dry_run)
        for q in out.pop("tables", {}).get("quality", []):
            if q["severity"] != "info":
                print("  ".join(str(q[k]) for k in ("severity", "check_name", "company_id", "metric", "period", "detail") if q.get(k)))
        print(json.dumps(out, indent=1))
        return 0 if out["status"] == "succeeded" else 1

    if a.cmd == "accept":
        qk = f"quarantine/{a.source}/{a.sha}.json"
        if not store.exists(qk):
            sys.exit(f"no quarantined snapshot {qk}")
        q = json.loads(store.get(qk))
        if any(e.startswith(("contract:", "parser crashed")) for e in q["errors"]):
            sys.exit("contract / parser failures cannot be released: fix the parser and reparse")
        store.put(f"quarantine/{a.source}/{a.sha}.accepted.json", json.dumps({"by": a.by, "reason": a.reason, "at": utcnow(), "errors": q["errors"]}).encode())
        print(f"released; run `fp reparse {a.source}` to load {a.sha[:12]} (the next ingest does it too if the source still serves it)")
        return 0

    if a.cmd == "raw":
        from .raw import RawStore
        sys.stdout.buffer.write(RawStore(store).get(a.source, a.sha))
        return 0

    if a.cmd == "status":
        runs = sorted(k for k in store.list("runs/") if k.endswith(".json"))[-a.n:]
        for k in runs:
            r = json.loads(store.get(k))
            print(f"{r['run_id']}  {r['status']:9}  {r.get('mode', 'ingest'):7}  " + "  ".join(
                f"{n}:{'ERR' if 'error' in s else 'ok' if s.get('ok') else 'FAIL'}" for n, s in r["sources"].items()))
        q = [k for k in store.list("quarantine/") if k.endswith(".json") and not k.endswith(".accepted.json")]
        released = {k.replace(".accepted.json", ".json") for k in store.list("quarantine/") if k.endswith(".accepted.json")}
        # a snapshot that a later run accepted (the check was corrected) is not open any more
        done = {k.rsplit("/", 1)[-1] for s in {k.split("/")[1] for k in q} for k in store.list(f"ods/_done/{s}/")}
        open_q = [k for k in q if k not in released and k.rsplit("/", 1)[-1] not in done]
        print(f"\nquarantine: {len(open_q)} open, {len(released)} released")
        for k in open_q:
            e = json.loads(store.get(k))
            print(f"  {k}  target={e['target']}  {e['errors'][0][:120]}")
        return 0

    from .catalog import build
    if a.cmd == "catalog":
        con, made = build(store, a.db)
        con.close()
        print(f"{a.db}: " + ", ".join(made))
        return 0
    if a.cmd == "report":
        from .ads.report import report
        con, _ = build(store)
        print("\n\n---\n\n".join(report(con, t, a.date) for t in a.tickers))
        return 0
    if a.cmd == "sql":
        con, _ = build(store)
        failed = 0
        for q in filter(str.strip, a.query.split(";")):  # one connection for all of them: opening the lake is the slow part
            try:
                r = con.sql(q)
                if r is not None and len(r.columns) == 1 and str(r.types[0]) == "VARCHAR":  # text is for reading: whole, not cut to the width of a table
                    print("\n".join(x or "" for x, in r.fetchall()))
                elif r is not None:
                    r.show(max_rows=60, max_width=220)
            except Exception as e:
                failed += 1
                print(f"{type(e).__name__}: {e}")
        return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
