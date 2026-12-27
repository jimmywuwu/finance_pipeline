"""Daily valuation: each day's close against the newest fundamentals public before that close."""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from math import sqrt

WINDOW, MIN_OBS = 2520, 750  # percentiles: ten years of sessions, at least three

COLUMNS = {
    "company_id": "VARCHAR", "trade_date": "DATE", "known_at": "TIMESTAMP", "fiscal_year": "INTEGER", "fiscal_quarter": "INTEGER", "close": "DOUBLE",
    "market_cap": "DOUBLE", "enterprise_value": "DOUBLE", "pe_ttm": "DOUBLE", "pe_core_ttm": "DOUBLE", "pe_avg_3y": "DOUBLE", "pb": "DOUBLE", "pe_x_pb": "DOUBLE",
    "ps_ttm": "DOUBLE", "ev_sales": "DOUBLE", "ev_ebita": "DOUBLE", "fcf_yield": "DOUBLE", "dividend_yield": "DOUBLE", "dividend_years": "INTEGER",
    "peg": "DOUBLE", "graham_number": "DOUBLE", "graham_value": "DOUBLE",
    "ev_sales_pct_10y": "DOUBLE", "pe_core_pct_10y": "DOUBLE", "pb_pct_10y": "DOUBLE", "fcf_yield_pct_10y": "DOUBLE",
}


class Percentile:
    """Share of the last WINDOW values (today included) that are below today's; ties count half. Never sees the future."""

    def __init__(self, window=WINDOW, min_obs=MIN_OBS):
        self.window, self.min_obs, self.order, self.sorted = window, min_obs, [], []

    def add(self, x: float | None) -> float | None:
        if x is None:
            return None
        self.order.append(x)
        insort(self.sorted, x)
        if len(self.order) > self.window:
            self.sorted.pop(bisect_left(self.sorted, self.order.pop(0)))
        n = len(self.sorted)
        return (bisect_left(self.sorted, x) + bisect_right(self.sorted, x)) / 2 / n if n >= self.min_obs else None


def positive(a, b):
    """A multiple; None when earnings, book value ... are not positive."""
    return a / b if a is not None and b is not None and b > 0 else None


def valuation(company: str, prices: list[dict], fundamentals: list[dict], aaa: dict) -> list[dict]:
    """prices: trade_date, close, dividend (ascending). fundamentals: rows of history() with effective_date. aaa: date -> yield in %."""
    fundamentals = sorted((f for f in fundamentals if f["effective_date"]), key=lambda f: f["known_at"])
    pct = {k: Percentile() for k in ("ev_sales", "pe_core_ttm", "pb", "fcf_yield")}
    paid = {p["trade_date"].year for p in prices if p["dividend"]}
    last_year, out, j, f, recent = {}, [], 0, None, []
    for p in prices:
        d, c = p["trade_date"], p["close"]
        if p["dividend"]:
            recent.append((d, p["dividend"]))
        while j < len(fundamentals) and fundamentals[j]["effective_date"] <= d:
            f = fundamentals[j]
            j += 1
        if f is None or c is None:
            continue
        if d.year not in last_year:  # full years with a dividend, up to last year
            y = d.year - 1
            while y in paid:
                y -= 1
            last_year[d.year] = d.year - 1 - y
        r = {"company_id": company, "trade_date": d, "known_at": f["known_at"], "fiscal_year": f["fiscal_year"], "fiscal_quarter": f["fiscal_quarter"], "close": c,
             "dividend_years": last_year[d.year], "dividend_yield": sum(x for day, x in recent if (d - day).days < 365) / c}
        cap = r["market_cap"] = c * f["shares"] if f["shares"] else None
        ev = r["enterprise_value"] = cap + f["total_debt"] - f["cash_and_investments"] if cap and f["cash_and_investments"] is not None else None
        r["pe_ttm"], r["pe_core_ttm"], r["pe_avg_3y"] = positive(c, f["eps_ttm"]), positive(c, f["eps_core_ttm"]), positive(c, f["eps_avg_3y"])
        r["pb"] = positive(c, f["bvps"])
        r["pe_x_pb"] = r["pe_avg_3y"] * r["pb"] if r["pe_avg_3y"] and r["pb"] else None
        r["ps_ttm"], r["ev_sales"], r["ev_ebita"] = positive(cap, f["revenue_ttm"]), positive(ev, f["revenue_ttm"]), positive(ev, f["ebita_ttm"])
        r["fcf_yield"] = f["fcf_ttm"] / cap if cap and f["fcf_ttm"] is not None else None
        g = f["eps_cagr_3y"]
        r["peg"] = r["pe_ttm"] / (g * 100) if r["pe_ttm"] and g and g > 0 else None
        e, bv = f["eps_avg_3y"], f["bvps"]
        r["graham_number"] = sqrt(22.5 * e * bv) if e and bv and e > 0 and bv > 0 else None
        y = aaa.get(d)
        # EPS x (8.5 + 2g) x 4.4 / Aaa yield; g is the past growth, held between 0 and 15% because nobody grows faster for ten years
        g10 = f["eps_cagr_5y"]
        r["graham_value"] = e * (8.5 + 2 * min(max(g10 * 100, 0), 15)) * 4.4 / y if e and e > 0 and g10 is not None and y else None
        for k, name in (("ev_sales", "ev_sales_pct_10y"), ("pe_core_ttm", "pe_core_pct_10y"), ("pb", "pb_pct_10y"), ("fcf_yield", "fcf_yield_pct_10y")):
            r[name] = pct[k].add(r[k])
        out.append(r)
    return out
