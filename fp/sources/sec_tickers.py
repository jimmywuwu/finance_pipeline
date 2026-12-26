"""ODS-00: SEC ticker -> CIK map. Used to resolve the universe, kept so every resolution is traceable."""
import json

from ..universe import ISSUER_TICKERS
from .base import CheckResult, Source, Target, require
from .sec_common import SEC_NEEDS


class SecTickers(Source):
    name = "sec_tickers"
    parser_version = "1"
    needs = SEC_NEEDS
    tables = {"sec_ticker": {"cik": "BIGINT", "ticker": "VARCHAR", "title": "VARCHAR"}}

    def targets(self, ctx):
        return [Target("company_tickers", "https://www.sec.gov/files/company_tickers.json", "json", {"User-Agent": ctx.cfg.sec_user_agent})]

    def parse(self, body, target_key):
        d = json.loads(body)
        require(isinstance(d, dict) and len(d) > 5000, f"expected >5000 tickers, got {len(d) if isinstance(d, dict) else type(d).__name__}")
        rows = []
        for v in d.values():
            require({"cik_str", "ticker", "title"} <= v.keys(), f"ticker entry missing keys: {sorted(v)}")
            rows.append({"cik": int(v["cik_str"]), "ticker": v["ticker"].upper(), "title": v["title"]})
        return {"sec_ticker": rows}

    def check(self, tables, target_key, prev):
        rows = tables["sec_ticker"]
        by = {r["ticker"]: r["cik"] for r in rows}
        res = CheckResult(state={"rows": len(rows), "universe": {t: by.get(t) for t in ISSUER_TICKERS}})
        missing = [t for t in ISSUER_TICKERS if t not in by]
        if missing:
            res.errors.append(f"universe tickers not in SEC map: {missing}")
        if prev:
            for t, cik in prev.get("universe", {}).items():
                if cik and by.get(t) and by[t] != cik:
                    res.warnings.append(f"{t} moved from CIK {cik} to {by[t]} (re-registration?)")
            if len(rows) < 0.9 * prev["rows"]:
                res.errors.append(f"ticker map shrank from {prev['rows']} to {len(rows)}")
        return res
