"""ODS-05: daily bars, splits and dividends from Yahoo's chart endpoint (full history every snapshot).

Yahoo's `close` is split-adjusted and its adjustments change retroactively, so every snapshot is kept
and the continuity check compares overlapping history with the previous accepted snapshot.
"""
import json
import time
from datetime import datetime, timezone
from urllib.parse import quote

from ..universe import PRICE_SYMBOLS
from .base import CheckResult, Source, Target, require

TOLERANCE = 0.01  # overlapping split-adjusted closes may differ by at most 1% between snapshots
KEEP = 260  # closes kept in state for the next comparison (~1 trading year)


class YahooPrices(Source):
    name = "yahoo_prices"
    parser_version = "2"
    noisy = {"adj_close": 1e-5}  # the same history comes back up to 2.4e-6 off from one request to the next
    tables = {
        "price_bar": {
            "symbol": "VARCHAR", "trade_date": "DATE", "ts_utc": "TIMESTAMP", "open": "DOUBLE", "high": "DOUBLE", "low": "DOUBLE",
            "close_split_adj": "DOUBLE", "adj_close": "DOUBLE", "volume": "BIGINT", "currency": "VARCHAR", "exchange_tz": "VARCHAR",
        },
        "corporate_action": {
            "symbol": "VARCHAR", "action_date": "DATE", "kind": "VARCHAR", "numerator": "DOUBLE", "denominator": "DOUBLE", "amount": "DOUBLE",
        },
    }

    def targets(self, ctx):
        end = int(time.time()) + 86400
        h = {"User-Agent": "Mozilla/5.0 (compatible; finance-pipeline)"}
        return [Target(s, f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(s)}?period1=0&period2={end}"
                          f"&interval=1d&events=div%2Csplit&includeAdjustedClose=true", "json", h) for s in PRICE_SYMBOLS]

    def parse(self, body, target_key):
        d = json.loads(body)
        ch = d.get("chart", {})
        require(ch.get("error") is None, f"yahoo error: {ch.get('error')}")
        require(ch.get("result"), "yahoo returned no result")
        r = ch["result"][0]
        meta = r["meta"]
        require(meta.get("symbol", "").upper() == target_key.upper(), f"asked for {target_key}, got {meta.get('symbol')}")
        ts = r.get("timestamp") or []
        q = r["indicators"]["quote"][0]
        adj = (r["indicators"].get("adjclose") or [{}])[0].get("adjclose") or [None] * len(ts)
        for k in ("open", "high", "low", "close", "volume"):
            require(len(q.get(k, [])) == len(ts), f"{k} has {len(q.get(k, []))} values for {len(ts)} timestamps")
        require(len(adj) == len(ts), "adjclose length mismatch")
        # bars are stamped at the session open in UTC; the trading date is in the exchange's zone
        off = meta.get("gmtoffset", 0)
        bars = []
        for i, t in enumerate(ts):
            if q["close"][i] is None:  # placeholder rows (halts, today's unfinished bar on some symbols)
                continue
            bars.append({
                "symbol": target_key, "trade_date": datetime.fromtimestamp(t + off, timezone.utc).date().isoformat(),
                "ts_utc": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "open": q["open"][i], "high": q["high"][i], "low": q["low"][i], "close_split_adj": q["close"][i], "adj_close": adj[i],
                "volume": q["volume"][i], "currency": meta.get("currency"), "exchange_tz": meta.get("exchangeTimezoneName"),
            })
        require(len(bars) >= 20, f"only {len(bars)} bars")
        dates = [b["trade_date"] for b in bars]
        require(len(set(dates)) == len(dates), "duplicate trading dates")
        for b in bars:
            require(b["close_split_adj"] > 0, f"non-positive close on {b['trade_date']}")
            if b["high"] is not None and b["low"] is not None:
                require(b["high"] >= b["low"], f"high < low on {b['trade_date']}")
        ev = r.get("events", {})
        acts = []
        for s in ev.get("splits", {}).values():
            acts.append({"symbol": target_key, "action_date": datetime.fromtimestamp(s["date"] + off, timezone.utc).date().isoformat(),
                         "kind": "split", "numerator": s["numerator"], "denominator": s["denominator"], "amount": None})
        for v in ev.get("dividends", {}).values():
            acts.append({"symbol": target_key, "action_date": datetime.fromtimestamp(v["date"] + off, timezone.utc).date().isoformat(),
                         "kind": "dividend", "numerator": None, "denominator": None, "amount": v["amount"]})
        return {"price_bar": bars, "corporate_action": sorted(acts, key=lambda a: (a["action_date"], a["kind"]))}

    def check(self, tables, target_key, prev):
        bars = tables["price_bar"]
        splits = sorted(f"{a['action_date']}:{a['numerator']}/{a['denominator']}" for a in tables["corporate_action"] if a["kind"] == "split")
        closes = {b["trade_date"]: b["close_split_adj"] for b in bars[-KEEP:]}
        res = CheckResult(state={"rows": len(bars), "first": bars[0]["trade_date"], "last": bars[-1]["trade_date"], "splits": splits, "closes": closes})
        if not prev:
            return res
        if len(bars) < prev["rows"]:
            res.errors.append(f"history shrank from {prev['rows']} to {len(bars)} bars")
        if bars[0]["trade_date"] > prev["first"]:
            res.errors.append(f"history now starts {bars[0]['trade_date']}, was {prev['first']}")
        if bars[-1]["trade_date"] < prev["last"]:
            res.errors.append(f"latest bar went back from {prev['last']} to {bars[-1]['trade_date']}")
        new_splits = [s for s in splits if s not in prev["splits"]]
        factor = 1.0
        for s in new_splits:  # a new split rescales all earlier split-adjusted closes
            num, den = s.split(":")[1].split("/")
            factor *= float(den) / float(num)
        if new_splits:
            res.warnings.append(f"new split(s) since last snapshot: {new_splits}")
        cur = {b["trade_date"]: b["close_split_adj"] for b in bars}
        drift = []
        for day, old in prev["closes"].items():
            new = cur.get(day)
            if new is None:
                drift.append(f"{day} missing")
                continue
            expect = old * factor if any(day < s.split(":")[0] for s in new_splits) else old
            if abs(new / expect - 1) > TOLERANCE:
                drift.append(f"{day} {expect:.4f}->{new:.4f}")
        if drift:
            res.errors.append(f"{len(drift)} overlapping closes changed vs previous snapshot (e.g. {drift[:3]})")
        return res
