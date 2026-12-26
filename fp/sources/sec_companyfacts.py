"""ODS-02: every XBRL fact a registrant reported (2009+), one row per (concept, unit, period, filing)."""
import json

from .base import CheckResult, Source, Target, require
from .sec_common import SEC_NEEDS, universe_ciks

FACT_KEYS = {"end", "val", "accn", "fy", "fp", "form", "filed"}


class SecCompanyFacts(Source):
    name = "sec_companyfacts"
    parser_version = "1"
    needs = SEC_NEEDS
    tables = {
        "sec_fact": {
            "cik": "BIGINT", "entity_name": "VARCHAR", "taxonomy": "VARCHAR", "concept": "VARCHAR", "label": "VARCHAR",
            "unit": "VARCHAR", "period_start": "DATE", "period_end": "DATE", "value": "DOUBLE", "accession_number": "VARCHAR",
            "fiscal_year": "INTEGER", "fiscal_period": "VARCHAR", "form": "VARCHAR", "filed": "DATE", "frame": "VARCHAR",
        }
    }

    def targets(self, ctx):
        h = {"User-Agent": ctx.cfg.sec_user_agent}
        return [Target(f"CIK{c:010d}", f"https://data.sec.gov/api/xbrl/companyfacts/CIK{c:010d}.json", "json", h) for c in universe_ciks(ctx)]

    def parse(self, body, target_key):
        d = json.loads(body)
        require(isinstance(d, dict) and "facts" in d and "cik" in d, "not a companyfacts document")
        cik = int(d["cik"])
        require(f"CIK{cik:010d}" == target_key, f"asked for {target_key}, got CIK {cik}")
        rows = []
        for tax, concepts in d["facts"].items():
            for concept, c in concepts.items():
                for unit, facts in c.get("units", {}).items():
                    for f in facts:
                        require(FACT_KEYS <= f.keys(), f"{tax}:{concept} fact missing {sorted(FACT_KEYS - f.keys())}")
                        rows.append({
                            "cik": cik, "entity_name": d.get("entityName"), "taxonomy": tax, "concept": concept, "label": c.get("label"),
                            "unit": unit, "period_start": f.get("start"), "period_end": f["end"], "value": f["val"],
                            "accession_number": f["accn"], "fiscal_year": f["fy"], "fiscal_period": f["fp"], "form": f["form"],
                            "filed": f["filed"], "frame": f.get("frame"),
                        })
        require(rows, "companyfacts has no facts")
        return {"sec_fact": rows}

    def check(self, tables, target_key, prev):
        rows = tables["sec_fact"]
        accns = {r["accession_number"] for r in rows}
        res = CheckResult(state={"rows": len(rows), "filings": len(accns), "max_filed": max(str(r["filed"]) for r in rows)})
        if prev:
            if len(rows) < prev["rows"] * 0.95:
                res.errors.append(f"fact count fell from {prev['rows']} to {len(rows)} (>5%)")
            elif len(rows) < prev["rows"]:
                res.warnings.append(f"fact count fell from {prev['rows']} to {len(rows)} (SEC dedup/amendment)")
            if res.state["max_filed"] < prev["max_filed"]:
                res.errors.append(f"latest filing date went back from {prev['max_filed']} to {res.state['max_filed']}")
        return res
