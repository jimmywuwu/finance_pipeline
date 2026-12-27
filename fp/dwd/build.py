"""Builds DWD from ODS and publishes it as one unit.

  dwd/build=<run>/<table>.parquet   a complete set of tables
  dwd/_current.json                 which build is live; written last, so readers never see half a build

Everything is recomputed from ODS every time (no state to drift). A build whose gate checks fail is not published: the
previous one stays live and dwd/_failed.json says why. The two newest builds are kept.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections import Counter, defaultdict
from datetime import datetime

from ..catalog import build as catalog
from ..ods import code_version, new_run_id, utcnow, write_parquet
from ..storage import Store
from ..universe import CUSTOMERS, FOCUS, ISSUER_TICKERS, PREDECESSORS
from . import model as m
from .metrics import METRICS

FACT_FORMS = ("10-K", "10-Q", "20-F", "8-K")  # and their amendments; prospectuses and proxies only repeat numbers
CURRENT = "dwd/_current.json"
XBRL_START = 2010  # fiscal years from which every company's annual report carries structured data

TABLES = {
    "dim_company": {"company_id": "VARCHAR", "name": "VARCHAR", "role": "VARCHAR", "cik": "BIGINT", "sic": "VARCHAR", "industry": "VARCHAR",
                    "fiscal_year_end_month": "INTEGER"},
    "dim_company_cik": {"company_id": "VARCHAR", "cik": "BIGINT", "name": "VARCHAR", "is_current": "BOOLEAN", "first_filing": "DATE", "last_filing": "DATE"},
    "dim_fiscal_period": {"company_id": "VARCHAR", "fiscal_year": "INTEGER", "fiscal_quarter": "INTEGER", "period_start": "DATE", "period_end": "DATE",
                          "calendar_year": "INTEGER", "calendar_quarter": "INTEGER", "inferred": "BOOLEAN"},
    "fct_financial": {"company_id": "VARCHAR", "metric": "VARCHAR", "period_type": "VARCHAR", "fiscal_year": "INTEGER", "fiscal_quarter": "INTEGER",
                      "period_start": "DATE", "period_end": "DATE", "calendar_year": "INTEGER", "calendar_quarter": "INTEGER",
                      "version": "INTEGER", "is_latest": "BOOLEAN", "known_at": "TIMESTAMP", "value": "DOUBLE", "value_reported": "DOUBLE",
                      "split_factor": "DOUBLE", "unit": "VARCHAR", "revised": "BOOLEAN", "source": "VARCHAR", "derivation": "VARCHAR",
                      "quality": "VARCHAR", "concept": "VARCHAR", "accession_number": "VARCHAR", "form": "VARCHAR"},
    "fct_revision": {"company_id": "VARCHAR", "metric": "VARCHAR", "period_type": "VARCHAR", "fiscal_year": "INTEGER", "fiscal_quarter": "INTEGER",
                     "period_end": "DATE", "version": "INTEGER", "revised_at": "TIMESTAMP", "reason": "VARCHAR", "value_before": "DOUBLE",
                     "value_after": "DOUBLE", "change_pct": "DOUBLE", "reported_before": "DOUBLE", "reported_after": "DOUBLE",
                     "split_ratio": "DOUBLE", "concept_before": "VARCHAR", "concept_after": "VARCHAR", "accession_before": "VARCHAR",
                     "accession_after": "VARCHAR"},
    "fct_price_daily": {"symbol": "VARCHAR", "company_id": "VARCHAR", "trade_date": "DATE", "open": "DOUBLE", "high": "DOUBLE", "low": "DOUBLE",
                        "close": "DOUBLE", "close_raw": "DOUBLE", "close_total_return": "DOUBLE", "volume": "BIGINT", "return_1d": "DOUBLE",
                        "dividend": "DOUBLE", "split_ratio": "DOUBLE", "currency": "VARCHAR"},
    "fct_macro": {"series_id": "VARCHAR", "obs_date": "DATE", "value": "DOUBLE", "frequency": "VARCHAR", "available_date_est": "DATE"},
    "fct_filing": {"company_id": "VARCHAR", "cik": "BIGINT", "accession_number": "VARCHAR", "form": "VARCHAR", "filing_date": "DATE",
                   "accepted_at": "TIMESTAMP", "session": "VARCHAR", "reaction_date": "DATE", "report_date": "DATE", "items": "VARCHAR",
                   "is_earnings_release": "BOOLEAN", "primary_document": "VARCHAR"},
    "quality": {"check_name": "VARCHAR", "severity": "VARCHAR", "company_id": "VARCHAR", "metric": "VARCHAR", "period": "VARCHAR", "detail": "VARCHAR"},
}


def _rows(con, sql: str) -> list[dict]:
    cur = con.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


class Builder:
    def __init__(self, con):
        self.con = con
        self.t: dict[str, list[dict]] = {k: [] for k in TABLES}
        self.fin: dict[str, dict[m.Key, list[m.Version]]] = {}
        self.cal: dict[str, list[m.Period]] = {}

    def note(self, check, severity, company=None, metric=None, period=None, detail=""):
        self.t["quality"].append({"check_name": check, "severity": severity, "company_id": company, "metric": metric, "period": period, "detail": detail})

    def build(self) -> dict[str, list[dict]]:
        self.companies()
        self.filings_and_calendar()
        self.financials()
        self.prices()
        self.macro()
        self.checks()
        return self.t

    def companies(self):
        current = {r["ticker"]: r["cik"] for r in _rows(self.con, "SELECT ticker, cik FROM ods.sec_ticker_latest")}
        names = {r["cik"]: r for r in _rows(self.con, "SELECT * FROM ods.sec_company_latest")}
        self.cik: dict[int, str] = {}
        for t in ISSUER_TICKERS:
            cik = current.get(t)
            if cik is None or cik not in names:
                self.note("company_missing", "error", t, detail="no SEC registrant in ODS")
                continue
            c = names[cik]
            role = "focus" if t == FOCUS["ticker"] else "customer" if t in CUSTOMERS else "peer"
            self.t["dim_company"].append({"company_id": t, "name": c["name"], "role": role, "cik": cik, "sic": c["sic"], "industry": c["sic_description"]})
            for k in [*PREDECESSORS.get(t, {}), cik]:
                if k not in names:
                    self.note("predecessor_missing", "warn", t, detail=f"CIK {k} is not in ODS: history before the change is cut")
                    continue
                self.cik[k] = t
                self.t["dim_company_cik"].append({"company_id": t, "cik": k, "name": names[k]["name"], "is_current": k == cik})

    def filings_and_calendar(self):
        days = [r["trade_date"] for r in _rows(self.con, "SELECT trade_date FROM ods.price_bar_latest WHERE symbol = '^GSPC' ORDER BY 1")]
        self.accepted: dict[str, datetime] = {}
        annual, quarter, span = defaultdict(list), defaultdict(list), {}
        seen = set()
        for f in _rows(self.con, "SELECT * FROM ods.sec_filing_latest ORDER BY cik, accession_number"):
            c, acc = self.cik.get(f["cik"]), f["accession_number"]
            if c is None:
                continue
            span.setdefault(f["cik"], []).append(f["filing_date"])
            if f["form"] in m.ANNUAL_FORMS and f["report_date"]:
                annual[c].append(f["report_date"])
            if f["form"] in m.QUARTER_FORMS and f["report_date"]:
                quarter[c].append(f["report_date"])
            at = f["acceptance_datetime"]
            if at:
                self.accepted[acc] = at
            if (c, acc) in seen:  # filed jointly by the old and the new registrant
                continue
            seen.add((c, acc))
            self.t["fct_filing"].append({
                "company_id": c, "cik": f["cik"], "accession_number": acc, "form": f["form"], "filing_date": f["filing_date"], "accepted_at": at,
                "session": at and m.session(at), "reaction_date": at and m.reaction_day(at, days), "report_date": f["report_date"], "items": f["items"],
                "is_earnings_release": f["form"].startswith("8-K") and "2.02" in (f["items"] or ""), "primary_document": f["primary_document"]})
        for r in self.t["dim_company_cik"]:
            d = span.get(r["cik"], [None])
            r.update(first_filing=min(d), last_filing=max(d))
        ends = defaultdict(list)
        for r in _rows(self.con, """SELECT cik, period_end FROM ods.sec_fact_latest WHERE concept IN ('NetIncomeLoss', 'ProfitLoss')
                AND date_diff('day', period_start, period_end) BETWEEN 75 AND 104"""):
            if r["cik"] in self.cik:
                ends[self.cik[r["cik"]]].append(r["period_end"])
        for r in self.t["dim_company"]:
            c = r["company_id"]
            self.cal[c] = cal = m.fiscal_calendar(annual[c], quarter[c], ends[c])
            r["fiscal_year_end_month"] = Counter((p.end - m.timedelta(days=7)).month for p in cal if p.fiscal_quarter == 4).most_common(1)[0][0] if cal else None
            for p in cal:
                self.t["dim_fiscal_period"].append({"company_id": c, "fiscal_year": p.fiscal_year, "fiscal_quarter": p.fiscal_quarter, "period_start": p.start,
                                                    "period_end": p.end, "calendar_year": p.calendar[0], "calendar_quarter": p.calendar[1], "inferred": p.inferred})

    def financials(self):
        self.actions = _rows(self.con, "SELECT * FROM ods.corporate_action_latest")
        splits = m.split_events(self.actions)
        wanted = ", ".join(f"'{c}'" for c in sorted({c for d in METRICS.values() for c in d.concepts}))
        facts = defaultdict(list)
        for f in _rows(self.con, f"""SELECT cik, concept, unit, period_start, period_end, value, accession_number AS accession, form, filed
                FROM ods.sec_fact_latest WHERE taxonomy = 'us-gaap' AND concept IN ({wanted}) AND value IS NOT NULL"""):
            if f["cik"] in self.cik and f["form"].removesuffix("/A") in FACT_FORMS:
                # without an acceptance time: the end of the filing day
                f["known_at"] = self.accepted.get(f["accession"]) or datetime.combine(f["filed"], m.time(23, 59))
                facts[self.cik[f["cik"]]].append(f)
        for c, cal in self.cal.items():
            fin, stats = m.company_financials(c, facts[c], cal, splits)
            self.fin[c] = fin
            for k, n in stats.items():
                self.note(k, "info", c, detail=str(n))
            where = {(p.fiscal_year, p.fiscal_quarter): p for p in cal}
            for (metric, ptype, fy, q), vs in sorted(fin.items()):
                p = where[fy, q]
                start = None if ptype == "I" else p.start if ptype == "Q" else where[fy, 1].start
                # a full year is compared by the year that holds most of it
                mid = m.Period(fy, q, start, p.end).calendar if start else p.calendar
                base = {"company_id": c, "metric": metric, "period_type": ptype, "fiscal_year": fy, "fiscal_quarter": q, "period_end": p.end}
                for i, v in enumerate(vs, 1):
                    self.t["fct_financial"].append({
                        **base, "period_start": start, "calendar_year": mid[0], "calendar_quarter": None if ptype == "FY" else p.calendar[1],
                        "version": i, "is_latest": i == len(vs), "known_at": v.known_at, "value": v.value, "value_reported": v.reported,
                        "split_factor": v.factor, "unit": METRICS[metric].unit, "revised": m.differs(vs[0].value, v.value, m.MATERIAL),
                        "source": v.source, "derivation": v.rule, "quality": v.quality, "concept": v.concept, "accession_number": v.accession, "form": v.form})
                    if i > 1:
                        o = vs[i - 2]
                        self.t["fct_revision"].append({
                            **base, "version": i, "revised_at": v.known_at, "reason": v.reason, "value_before": o.value, "value_after": v.value,
                            "change_pct": (v.value - o.value) / abs(o.value) if o.value else None, "reported_before": o.reported, "reported_after": v.reported,
                            "split_ratio": o.factor / v.factor if v.reason == "split" else None, "concept_before": o.concept, "concept_after": v.concept,
                            "accession_before": o.accession, "accession_after": v.accession})

    def prices(self):
        splits, div = m.split_events(self.actions), defaultdict(float)
        for a in self.actions:
            if a["kind"] == "dividend":
                div[a["symbol"], a["action_date"]] += a["amount"]
        prev, issuers = {}, {r["company_id"] for r in self.t["dim_company"]}
        for b in _rows(self.con, "SELECT * FROM ods.price_bar_latest ORDER BY symbol, trade_date"):
            s, d = b["symbol"], b["trade_date"]
            f = 1.0
            for day, ratio in splits.get(s, ()):
                f *= ratio if day > d else 1.0
            r = b["adj_close"] / prev[s] - 1 if prev.get(s) and b["adj_close"] else None
            prev[s] = b["adj_close"]
            self.t["fct_price_daily"].append({
                "symbol": s, "company_id": s if s in issuers else None, "trade_date": d, "open": b["open"], "high": b["high"], "low": b["low"],
                "close": b["close_split_adj"], "close_raw": b["close_split_adj"] * f, "close_total_return": b["adj_close"], "volume": b["volume"],
                "return_1d": r, "dividend": div.get((s, d)), "split_ratio": next((x for day, x in splits.get(s, ()) if day == d), None), "currency": b["currency"]})

    def macro(self):
        for o in _rows(self.con, "SELECT series_id, obs_date, value FROM ods.fred_observation_latest WHERE value IS NOT NULL ORDER BY 1, 2"):
            freq, day = m.macro_available(o["series_id"], o["obs_date"])
            self.t["fct_macro"].append({**o, "frequency": freq, "available_date_est": day})

    # ---------- checks ----------
    def checks(self):
        first_price = {}
        for r in self.t["fct_price_daily"]:
            first_price.setdefault(r["symbol"], r["trade_date"])
        self.old_basis = set()
        identity_bad = identity_n = 0
        for c, fin in self.fin.items():
            last = lambda metric, t, fy, q: (fin.get((metric, t, fy, q)) or [None])[-1]  # noqa: E731
            years = sorted({k[2] for k in fin if k[0] == "net_income" and k[1] == "FY"})
            if not years:
                self.note("no_financials", "error", c, detail="no annual net income at all")
                continue
            begin = next(p.start for p in self.cal[c] if p.fiscal_year == years[0])
            if (begin - first_price.get(c, begin)).days > 365:
                expected = years[0] <= XBRL_START
                self.note("history_starts_late", "info" if expected else "warn", c, period=f"FY{years[0]}",
                          detail=f"prices start {first_price[c]}, financials {begin}: " + ("SEC has no structured data before 2009" if expected else "an earlier registrant may be missing"))
            for metric, d in METRICS.items():
                t = "I" if d.kind == "stock" else "FY"
                have = {k[2] for k in fin if k[0] == metric and k[1] == t and k[3] == 4}
                gaps = [y for y in years if y not in have and y >= XBRL_START]
                if gaps and (d.core or have):
                    hard = c == FOCUS["ticker"] and metric in ("revenue", "net_income", "total_assets")
                    self.note("missing_years", "error" if hard else "warn" if d.core else "info", c, metric, detail=", ".join(map(str, gaps)))
            # the newest filed period must be there
            newest = max((p for p in self.cal[c] if not p.inferred), key=lambda p: p.end)
            for metric, t in (("revenue", "Q"), ("net_income", "Q"), ("total_assets", "I")):
                if not last(metric, t, newest.fiscal_year, newest.fiscal_quarter):
                    self.note("newest_period_missing", "warn", c, metric, f"FY{newest.fiscal_year}Q{newest.fiscal_quarter}", f"period ended {newest.end}")
            for (metric, t, fy, q), vs in fin.items():
                v = vs[-1]
                per = f"FY{fy}" + {"FY": "", "YTD": f" {3 * q}M"}.get(t, f"Q{q}")
                if t == "FY" and METRICS[metric].kind == "flow":
                    qs = [last(metric, "Q", fy, i) for i in (1, 2, 3, 4)]
                    if all(qs) and abs(sum(x.value for x in qs) - v.value) > 0.01 * max(abs(v.value), 1e8):
                        # companies often restate a year without restating its quarters
                        known = any(m.differs(x[0].value, x[-1].value, m.MATERIAL) for x in (vs, *(fin[metric, "Q", fy, i] for i in (1, 2, 3, 4))))
                        for i in (1, 2, 3, 4):
                            self.old_basis.add((c, metric, "Q", fy, i))
                        self.note("quarters_on_another_basis" if known else "quarters_do_not_add_up", "info" if known else "warn", c, metric, per, f"sum {sum(x.value for x in qs) / 1e6:.1f}M, year {v.value / 1e6:.1f}M")
                if metric == "total_assets":
                    le = last("liabilities_and_equity", t, fy, q)
                    if le:
                        identity_n += 1
                        if m.differs(le.value, v.value, MATERIAL_BS):
                            identity_bad += 1
                            self.note("balance_sheet_identity", "warn", c, metric, per, f"assets {v.value / 1e6:.1f}M, liabilities and equity {le.value / 1e6:.1f}M")
                if metric == "gross_profit" and v.source == "reported":
                    rev, cost = last("revenue", t, fy, q), last("cost_of_revenue", t, fy, q)
                    if rev and cost and cost.source == "reported" and abs(rev.value - cost.value - v.value) > 0.01 * abs(rev.value):
                        self.note("gross_profit_identity", "warn", c, metric, per, f"reported {v.value / 1e6:.1f}M, revenue - cost {(rev.value - cost.value) / 1e6:.1f}M")
                if metric == "eps_diluted" and t in ("Q", "FY"):
                    ni, sh = last("net_income", t, fy, q), last("shares_diluted", t, fy, q)
                    if ni and sh and sh.value and abs(ni.value / sh.value - v.value) > max(0.06 * abs(v.value), 0.011 / min(v.factor, 1e9)):
                        self.note("eps_identity", "warn", c, metric, per, f"EPS {v.value:.3f}, net income / shares {ni.value / sh.value:.3f}")
                if v.quality == "mixed_basis":
                    self.note("mixed_basis", "info", c, metric, per, f"{v.rule}: the inputs may be on different reporting bases")
        for r in self.t["fct_financial"]:
            if r["is_latest"] and r["quality"] == "ok" and (r["company_id"], r["metric"], r["period_type"], r["fiscal_year"], r["fiscal_quarter"]) in self.old_basis:
                r["quality"] = "sum_differs_from_year"
        if identity_n and identity_bad > 0.02 * identity_n:
            self.note("balance_sheet_identity", "error", detail=f"{identity_bad} of {identity_n} balance sheets do not balance")
        for name, key in (("fct_financial", ("company_id", "metric", "period_type", "fiscal_year", "fiscal_quarter", "version")), ("fct_price_daily", ("symbol", "trade_date")),
                          ("fct_macro", ("series_id", "obs_date")), ("fct_filing", ("company_id", "accession_number")), ("dim_fiscal_period", ("company_id", "fiscal_year", "fiscal_quarter"))):
            rows = self.t[name]
            if not rows:
                self.note("empty_table", "error", detail=name)
            dup = [k for k, n in Counter(tuple(r[x] for x in key) for r in rows).items() if n > 1]
            if dup:
                self.note("duplicate_keys", "error", detail=f"{name}: {len(dup)}, e.g. {dup[0]}")


MATERIAL_BS = 0.001


def run(store: Store, dry_run: bool = False, run_id: str | None = None) -> dict:
    run_id = run_id or new_run_id()
    out = {"run_id": run_id, "started_at": utcnow(), "code_version": code_version(), "mode": "dwd", "status": "failed", "sources": {"dwd": {"error": "aborted"}}}
    try:
        con, _ = catalog(store)
        tables = Builder(con).build()
        con.close()
        prev = json.loads(store.get(CURRENT)) if store.exists(CURRENT) else None
        # the same code on more data must not give fewer rows; new rules may, within reason
        keep = 0.95 if prev and prev.get("code_version") == code_version() else 0.8
        for name, n in (prev or {}).get("rows", {}).items():
            if name != "quality" and len(tables.get(name, ())) < keep * n:
                tables["quality"].append({"check_name": "table_shrank", "severity": "error", "detail": f"{name}: {n} -> {len(tables.get(name, ()))} rows"})
        rows = {k: len(v) for k, v in tables.items()}
        errors = [f"{q['check_name']} {q.get('company_id') or ''} {q.get('metric') or ''} {q['detail']}".replace("  ", " ") for q in tables["quality"] if q["severity"] == "error"]
        out.update(rows=rows, checks={f"{s}:{n}": c for (s, n), c in sorted(Counter((q["severity"], q["check_name"]) for q in tables["quality"]).items())})
        out["sources"] = {"dwd": {"ok": not errors, **({"errors": errors} if errors else {})}}
        out["status"] = "failed" if errors else "succeeded"
        if not dry_run and not errors:
            publish(store, run_id, tables, {"build": run_id, "code_version": code_version(), "built_at": utcnow(), "rows": rows, "previous": prev and prev["build"]})
        elif errors and not dry_run:
            store.put("dwd/_failed.json", json.dumps(out, indent=1).encode(), overwrite=True)
        out["tables"] = tables
    finally:
        out["finished_at"] = utcnow()
        if not dry_run:
            store.put(f"runs/{run_id}.json", json.dumps({k: v for k, v in out.items() if k != "tables"}, indent=1).encode())
    return out


def publish(store: Store, run_id: str, tables: dict[str, list[dict]], pointer: dict):
    for name, rows in tables.items():
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "t.parquet")
            write_parquet(p, TABLES[name], rows)
            with open(p, "rb") as f:
                store.put(f"dwd/build={run_id}/{name}.parquet", f.read(), overwrite=True)
    store.put(CURRENT, json.dumps(pointer, indent=1).encode(), overwrite=True)
    keep = {f"dwd/build={b}/" for b in (run_id, pointer["previous"]) if b}
    for k in store.list("dwd/"):
        if k.startswith("dwd/build=") and k[:k.index("/", 4) + 1] not in keep:
            store.delete(k)


