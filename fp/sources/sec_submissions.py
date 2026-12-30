"""ODS-01: SEC filing index per registrant (all forms, with acceptance time = when the market could know)."""
import json

from .base import CheckResult, Source, Target, require
from .sec_common import SEC_NEEDS, universe_ciks

FILING_COLS = {
    "accessionNumber": ("accession_number", "VARCHAR"), "form": ("form", "VARCHAR"), "filingDate": ("filing_date", "DATE"),
    "acceptanceDateTime": ("acceptance_datetime", "TIMESTAMP"), "reportDate": ("report_date", "DATE"), "act": ("act", "VARCHAR"),
    "fileNumber": ("file_number", "VARCHAR"), "filmNumber": ("film_number", "VARCHAR"), "items": ("items", "VARCHAR"),
    "size": ("size_bytes", "BIGINT"), "isXBRL": ("is_xbrl", "BOOLEAN"), "isInlineXBRL": ("is_inline_xbrl", "BOOLEAN"),
    "primaryDocument": ("primary_document", "VARCHAR"), "primaryDocDescription": ("primary_doc_description", "VARCHAR"),
}


def _blank(v):
    return None if v in ("", None) else v


class SecSubmissions(Source):
    name = "sec_submissions"
    parser_version = "1"
    needs = SEC_NEEDS
    tables = {
        "sec_company": {
            "cik": "BIGINT", "name": "VARCHAR", "entity_type": "VARCHAR", "sic": "VARCHAR", "sic_description": "VARCHAR",
            "fiscal_year_end": "VARCHAR", "state_of_incorporation": "VARCHAR", "tickers": "VARCHAR[]", "exchanges": "VARCHAR[]",
            "former_names": "JSON", "total_filings": "BIGINT",
        },
        "sec_filing": {"cik": "BIGINT", "page": "VARCHAR", **{c: t for c, t in FILING_COLS.values()}},
    }

    def targets(self, ctx):
        h = {"User-Agent": ctx.cfg.sec_user_agent}
        return [Target(f"CIK{cik:010d}", f"https://data.sec.gov/submissions/CIK{cik:010d}.json", "json", h) for cik in universe_ciks(ctx)]

    def expand(self, target, body):
        if "-submissions-" in target.key:
            return []
        files = json.loads(body).get("filings", {}).get("files", [])
        return [Target(f["name"].removesuffix(".json"), f"https://data.sec.gov/submissions/{f['name']}", "json", target.headers) for f in files]

    def _filings(self, arrs, cik, page):
        require("accessionNumber" in arrs, "filings block has no accessionNumber")
        n = len(arrs["accessionNumber"])
        for k in FILING_COLS:
            require(len(arrs.get(k, [None] * n)) == n, f"filings array {k} has {len(arrs.get(k, []))} entries, expected {n}")
        out = []
        for i in range(n):
            r = {"cik": cik, "page": page}
            for src, (col, _) in FILING_COLS.items():
                v = arrs.get(src, [None] * n)[i]
                r[col] = bool(v) if col.startswith("is_") and v is not None else _blank(v)
            if r["acceptance_datetime"]:
                r["acceptance_datetime"] = r["acceptance_datetime"].replace("Z", "").replace("T", " ")[:19]
            out.append(r)
        return out

    def parse(self, body, target_key):
        d = json.loads(body)
        if "-submissions-" in target_key:  # an older page: bare filing arrays
            cik = int(target_key[3:13])
            return {"sec_company": [], "sec_filing": self._filings(d, cik, target_key)}
        require(isinstance(d, dict) and "cik" in d and "filings" in d, "not a submissions document")
        cik = int(d["cik"])
        require(f"CIK{cik:010d}" == target_key, f"asked for {target_key}, got CIK {cik}")
        recent = d["filings"].get("recent", {})
        total = len(recent.get("accessionNumber", [])) + sum(f.get("filingCount", 0) for f in d["filings"].get("files", []))
        company = {
            "cik": cik, "name": d.get("name"), "entity_type": d.get("entityType"), "sic": _blank(d.get("sic")),
            "sic_description": _blank(d.get("sicDescription")), "fiscal_year_end": _blank(d.get("fiscalYearEnd")),
            "state_of_incorporation": _blank(d.get("stateOfIncorporation")), "tickers": d.get("tickers", []),
            "exchanges": d.get("exchanges", []), "former_names": json.dumps(d.get("formerNames", [])), "total_filings": total,
        }
        return {"sec_company": [company], "sec_filing": self._filings(recent, cik, "recent")}

    def check(self, tables, target_key, prev):
        res = CheckResult()
        rows = tables["sec_filing"]
        if len({r["accession_number"] for r in rows}) != len(rows):
            res.errors.append("duplicate accession numbers in one snapshot")
        if not tables["sec_company"]:
            res.state = {"rows": len(rows)}
            if prev and len(rows) < prev["rows"]:
                # EDGAR moves a few filings to the neighbouring page now and then; a real loss shows in the total on the main page
                moved = prev["rows"] - len(rows) <= 0.05 * prev["rows"]
                (res.warnings if moved else res.errors).append(f"filing page shrank from {prev['rows']} to {len(rows)}")
            return res
        total = tables["sec_company"][0]["total_filings"]
        res.state = {"total_filings": total, "name": tables["sec_company"][0]["name"]}
        if prev:
            if total < prev["total_filings"]:
                res.errors.append(f"filing count went down from {prev['total_filings']} to {total}")
            if prev.get("name") != res.state["name"]:
                res.warnings.append(f"registrant renamed: {prev.get('name')} -> {res.state['name']}")
        return res
