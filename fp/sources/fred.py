"""ODS-07 (batch 1 subset): FRED series as published today. Revisions are visible across snapshots.
ALFRED vintages (point-in-time macro for Dalio backtests) need an API key and come in batch 3."""
import csv
import io
from datetime import date

from ..universe import FRED_SERIES
from .base import CheckResult, Source, Target, require

KEEP = 60  # recent observations kept in state to count revisions


class Fred(Source):
    name = "fred"
    parser_version = "1"
    tables = {"fred_observation": {"series_id": "VARCHAR", "obs_date": "DATE", "value": "DOUBLE", "raw_value": "VARCHAR"}}

    def targets(self, ctx):
        return [Target(s, f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={s}", "csv", {"User-Agent": "finance-pipeline"}) for s in FRED_SERIES]

    def parse(self, body, target_key):
        text = body.decode("utf-8-sig")
        require(not text.lstrip().startswith("<"), "got HTML instead of CSV")
        rd = csv.reader(io.StringIO(text))
        header = next(rd, None)
        require(header is not None and len(header) == 2 and header[1] == target_key and header[0] in ("observation_date", "DATE"),
                f"unexpected header {header}")
        rows = []
        for line in rd:
            if not line:
                continue
            require(len(line) == 2, f"bad line {line}")
            d, v = line
            date.fromisoformat(d)  # raises on a malformed date
            num = None
            if v not in ("", "."):
                num = float(v)
            rows.append({"series_id": target_key, "obs_date": d, "value": num, "raw_value": v})
        require(rows, "series has no observations")
        return {"fred_observation": rows}

    def check(self, tables, target_key, prev):
        rows = tables["fred_observation"]
        recent = {r["obs_date"]: r["raw_value"] for r in rows[-KEEP:]}
        res = CheckResult(state={"rows": len(rows), "first": rows[0]["obs_date"], "last": rows[-1]["obs_date"], "recent": recent})
        if prev:
            if rows[-1]["obs_date"] < prev["last"]:
                res.errors.append(f"latest observation went back from {prev['last']} to {rows[-1]['obs_date']}")
            if rows[0]["obs_date"] > prev["first"]:
                # FRED trims some licensed series (ICE) to a rolling window: expected, but say so
                res.warnings.append(f"history now starts {rows[0]['obs_date']}, was {prev['first']}")
            cur = {r["obs_date"]: r["raw_value"] for r in rows}
            revised = [d for d, v in prev["recent"].items() if d in cur and cur[d] != v]
            if revised:
                res.warnings.append(f"{len(revised)} recent observations revised (e.g. {revised[:3]})")
        return res
