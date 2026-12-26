"""ODS-07 (batch 1 subset): FRED series as published today, from the official API (JSON).
Revisions are visible across snapshots. ALFRED vintages (point-in-time macro for Dalio backtests) come in batch 3.

The API stamps every response with today's real-time period, so raw/ gets one new object per series per day even
when no observation changed; `realtime_start` / `realtime_end` keep that as-of date in ODS. The payload does not
name its series: that link exists only in the request, i.e. in the raw object's meta (`target`, `url`).
"""
import json
from datetime import date

from ..universe import FRED_SERIES
from .base import CheckResult, Source, Target, require

KEEP = 60  # recent observations kept in state to count revisions
LIMIT = 100000  # the API's maximum page; the longest daily series has under 20k observations
API = "https://api.stlouisfed.org/fred/series/observations"


class Fred(Source):
    name = "fred"
    parser_version = "2"  # 1 was the fredgraph.csv download
    needs = {"fred_api_key": "FRED_API_KEY is not set (free key: https://fred.stlouisfed.org/docs/api/api_key.html)"}
    tables = {"fred_observation": {"series_id": "VARCHAR", "obs_date": "DATE", "value": "DOUBLE", "raw_value": "VARCHAR",
                                   "realtime_start": "DATE", "realtime_end": "DATE"}}

    def targets(self, ctx):
        secret = {"api_key": ctx.cfg.fred_api_key}
        return [Target(s, f"{API}?series_id={s}&file_type=json&limit={LIMIT}", "json", {"User-Agent": "finance-pipeline"}, secret)
                for s in FRED_SERIES]

    def parse(self, body, target_key):
        try:
            d = json.loads(body)
        except ValueError:
            require(False, f"not JSON: {body[:60]!r}")
        require(isinstance(d, dict) and isinstance(d.get("observations"), list), "not a series/observations document")
        require(d.get("units") == "lin", f"expected untransformed values (units=lin), got {d.get('units')}")
        obs = d["observations"]
        require(obs, "series has no observations")
        require(d.get("offset") == 0 and d.get("count") == len(obs), f"incomplete page: {len(obs)} of {d.get('count')} observations")
        rows = []
        for o in obs:
            require({"date", "value", "realtime_start", "realtime_end"} <= o.keys(), f"observation missing keys: {sorted(o)}")
            d_, v = o["date"], o["value"]
            date.fromisoformat(d_)  # raises on a malformed date
            rows.append({"series_id": target_key, "obs_date": d_, "value": None if v in ("", ".") else float(v), "raw_value": v,
                         "realtime_start": o["realtime_start"], "realtime_end": o["realtime_end"]})
        dates = [r["obs_date"] for r in rows]
        require(all(a < b for a, b in zip(dates, dates[1:])), "observation dates are not strictly increasing")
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
