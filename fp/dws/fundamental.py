"""One company's fundamentals as they looked at every moment something new was published. Pure functions on DWD versions."""
from __future__ import annotations

from datetime import datetime

from ..dwd.model import Version, at

TAX = 0.21  # statutory rate, for core earnings: effective rates of these companies jump around too much to compare

Key = tuple[str, str, int, int]  # metric, period type, fiscal year, fiscal quarter

COLUMNS = {
    "company_id": "VARCHAR", "known_at": "TIMESTAMP", "effective_date": "DATE", "is_latest": "BOOLEAN", "fiscal_year": "INTEGER", "fiscal_quarter": "INTEGER",
    "period_end": "DATE",
    # last four quarters
    "revenue_ttm": "DOUBLE", "gross_profit_ttm": "DOUBLE", "rd_expense_ttm": "DOUBLE", "operating_income_ttm": "DOUBLE", "ebita_ttm": "DOUBLE", "net_income_ttm": "DOUBLE",
    "operating_cash_flow_ttm": "DOUBLE", "capex_ttm": "DOUBLE", "fcf_ttm": "DOUBLE", "share_based_comp_ttm": "DOUBLE",
    "gross_margin_ttm": "DOUBLE", "operating_margin_ttm": "DOUBLE", "net_margin_ttm": "DOUBLE", "roe_ttm": "DOUBLE",
    # per share, in today's shares. core = operating income after 21% tax: without gains on sales, interest and one-off tax items
    "eps_q": "DOUBLE", "eps_core_q": "DOUBLE", "eps_ttm": "DOUBLE", "eps_core_ttm": "DOUBLE", "eps_avg_3y": "DOUBLE", "bvps": "DOUBLE", "ncav_per_share": "DOUBLE",
    # growth, as fractions; NULL when the base is zero or negative
    "revenue_yoy_q": "DOUBLE", "revenue_yoy_prev_q": "DOUBLE", "eps_yoy_q": "DOUBLE", "eps_core_yoy_q": "DOUBLE", "revenue_yoy_ttm": "DOUBLE", "eps_yoy_ttm": "DOUBLE",
    "eps_cagr_3y": "DOUBLE", "eps_cagr_5y": "DOUBLE", "revenue_cagr_3y": "DOUBLE", "eps_min_yoy_3y": "DOUBLE", "eps_growth_10y": "DOUBLE",
    "inventory_yoy": "DOUBLE", "receivables_yoy": "DOUBLE", "inventory_minus_sales_growth": "DOUBLE",
    "years_of_eps": "INTEGER", "profitable_years_10y": "INTEGER", "loss_in_last_3y": "BOOLEAN", "operating_margin_range_5y": "DOUBLE",
    # balance sheet
    "cash_and_investments": "DOUBLE", "total_debt": "DOUBLE", "long_term_debt": "DOUBLE", "net_current_assets": "DOUBLE", "current_ratio": "DOUBLE", "equity": "DOUBLE",
    "tangible_equity": "DOUBLE", "total_liabilities": "DOUBLE", "debt_to_capital": "DOUBLE", "inventory_days": "DOUBLE",
    "weeks_vs_last_year": "INTEGER",  # +1: this quarter is a week longer than the one it is compared with, -1: shorter
    "shares": "DOUBLE", "shares_basis": "VARCHAR",
    "warnings": "VARCHAR[]",
}


def ratio(a, b):
    return a / b if a is not None and b else None


def growth(new, old):
    """None when it has no meaning: a percentage of a loss."""
    return new / old - 1 if new is not None and old is not None and old > 0 else None


def cagr(new, old, years):
    return (new / old) ** (1 / years) - 1 if new is not None and old is not None and old > 0 and new > 0 else None


class Snapshot:
    """What was known at one moment."""

    def __init__(self, fin: dict[Key, list[Version]], t: datetime):
        self.fin, self.t, self.used = fin, t, {}

    def v(self, metric, ptype, fy, q) -> float | None:
        x = at(self.fin.get((metric, ptype, fy, q), ()), self.t)
        if x is None:
            return None
        if x.quality == "mixed_basis":
            self.used[metric] = True
        return x.value

    def quarter(self, metric, i):
        return self.v(metric, "Q", (i - 1) // 4, (i - 1) % 4 + 1)

    def balance(self, metric, i, back=0):
        """Value at the end of quarter i, or, for items some companies only give once a year, up to `back` quarters before."""
        for j in range(back + 1):
            x = self.v(metric, "I", (i - j - 1) // 4, (i - j - 1) % 4 + 1)
            if x is not None:
                return x
        return None

    def ttm(self, metric, i):
        qs = [self.quarter(metric, i - j) for j in range(4)]
        if None not in qs:
            return sum(qs)
        return self.v(metric, "FY", (i - 1) // 4, 4) if i % 4 == 0 else None  # some items only exist for full years

    def shares_diluted(self, i):
        x = self.quarter("shares_diluted", i)
        fy, q = (i - 1) // 4, (i - 1) % 4 + 1
        if x is None and q == 4:  # a fourth quarter has no count of its own: the year's average is the closest
            x = self.v("shares_diluted", "FY", fy, 4)
        if x is None:  # classes of shares reported apart (Alphabet): what net income and EPS imply
            ni, eps = (self.quarter("net_income", i), self.quarter("eps_diluted", i)) if q < 4 else (self.v("net_income", "FY", fy, 4), self.v("eps_diluted", "FY", fy, 4))
            x = ni / eps if ni and eps and ni / eps > 0 else None
        return x

    def eps(self, i):
        x = self.quarter("eps_diluted", i)
        if x is None and i % 4 == 0:  # the year less three quarters, so preferred dividends stay deducted and four quarters make the year
            parts = [self.v("eps_diluted", "FY", (i - 1) // 4, 4), *(self.quarter("eps_diluted", i - k) for k in (1, 2, 3))]
            x = parts[0] - sum(parts[1:]) if None not in parts else None
        return x if x is not None else ratio(self.quarter("net_income", i), self.shares_diluted(i))

    def eps_core(self, i):
        op = self.quarter("operating_income", i)
        return ratio(op * (1 - TAX) if op is not None else None, self.shares_diluted(i))

    def eps_year(self, fy):
        x = self.v("eps_diluted", "FY", fy, 4)
        return x if x is not None else ratio(self.v("net_income", "FY", fy, 4), self.shares_diluted(fy * 4 + 4))


def snapshot(fin: dict[Key, list[Version]], t: datetime) -> dict | None:
    s = Snapshot(fin, t)
    known = [fy * 4 + q for (m, p, fy, q), vs in fin.items() if m == "net_income" and p == "Q" and vs[0].known_at <= t]
    known = [i for i in known if s.quarter("revenue", i) is not None]
    if not known:
        return None
    i = max(known)
    fy, q = (i - 1) // 4, (i - 1) % 4 + 1
    r: dict = {"fiscal_year": fy, "fiscal_quarter": q}
    for m in ("revenue", "gross_profit", "rd_expense", "operating_income", "net_income", "operating_cash_flow", "capex", "share_based_comp"):
        r[m + "_ttm"] = s.ttm(m, i)
    rev, op, ni = r["revenue_ttm"], r["operating_income_ttm"], r["net_income_ttm"]
    amort = s.ttm("amortization_intangibles", i)
    r["ebita_ttm"] = op + (amort or 0) if op is not None else None
    r["fcf_ttm"] = r["operating_cash_flow_ttm"] - r["capex_ttm"] if None not in (r["operating_cash_flow_ttm"], r["capex_ttm"]) else None
    r["gross_margin_ttm"], r["operating_margin_ttm"], r["net_margin_ttm"] = ratio(r["gross_profit_ttm"], rev), ratio(op, rev), ratio(ni, rev)

    # earnings per share
    r["eps_q"], r["eps_core_q"] = s.eps(i), s.eps_core(i)
    for name, f in (("eps_ttm", s.eps), ("eps_core_ttm", s.eps_core)):
        four = [f(i - j) for j in range(4)]
        r[name] = sum(four) if None not in four else None
        before = [f(i - 4 - j) for j in range(4)]
        if name == "eps_ttm":
            r["eps_yoy_ttm"] = growth(r[name], sum(before)) if None not in before else None
    r["eps_yoy_q"], r["eps_core_yoy_q"] = growth(r["eps_q"], s.eps(i - 4)), growth(r["eps_core_q"], s.eps_core(i - 4))
    r["revenue_yoy_q"] = growth(s.quarter("revenue", i), s.quarter("revenue", i - 4))
    r["revenue_yoy_prev_q"] = growth(s.quarter("revenue", i - 1), s.quarter("revenue", i - 5))
    r["revenue_yoy_ttm"] = growth(rev, s.ttm("revenue", i - 4))

    # full years: the newest one published
    y = fy if q == 4 else fy - 1
    eps = {}
    for k in range(y, y - 20, -1):
        e = s.eps_year(k)
        if e is None:
            break
        eps[k] = e
    ten = [eps[k] for k in range(y, y - 10, -1) if k in eps]
    r["years_of_eps"], r["profitable_years_10y"] = len(eps), sum(e > 0 for e in ten)
    r["loss_in_last_3y"] = any(e <= 0 for e in ten[:3]) if ten else None
    r["eps_avg_3y"] = sum(ten[:3]) / 3 if len(ten) >= 3 else None
    r["eps_cagr_3y"], r["eps_cagr_5y"] = cagr(eps.get(y), eps.get(y - 3), 3), cagr(eps.get(y), eps.get(y - 5), 5)
    r["revenue_cagr_3y"] = cagr(s.v("revenue", "FY", y, 4), s.v("revenue", "FY", y - 3, 4), 3)
    steps = [growth(eps.get(y - k), eps.get(y - k - 1)) for k in range(3)]
    r["eps_min_yoy_3y"] = min(steps) if None not in steps else None
    r["eps_growth_10y"] = growth(sum(ten[:3]), sum(ten[7:])) if len(ten) == 10 else None  # three-year averages at both ends
    margins = [ratio(s.v("operating_income", "FY", k, 4), s.v("revenue", "FY", k, 4)) for k in range(y, y - 5, -1)]
    r["operating_margin_range_5y"] = max(margins) - min(margins) if None not in margins else None

    # balance sheet
    b = lambda m, j=0, back=0: s.balance(m, i - j, back)  # noqa: E731
    ca, cl, r["equity"] = b("current_assets"), b("current_liabilities"), b("equity")
    r["net_current_assets"] = ca - cl if None not in (ca, cl) else None
    r["current_ratio"] = ratio(ca, cl)
    r["total_liabilities"] = b("total_liabilities")
    r["long_term_debt"] = b("debt_long_term", back=3)
    # no tag at all usually means no debt, but that is a guess: total_debt counts it as zero, long_term_debt stays empty
    r["total_debt"] = (r["long_term_debt"] or 0) + (b("debt_current") or 0)
    cash = b("cash")
    r["cash_and_investments"] = cash + (b("short_term_investments") or 0) if cash is not None else None
    r["debt_to_capital"] = ratio(r["total_debt"], r["total_debt"] + r["equity"]) if r["equity"] and r["equity"] > 0 else None
    r["tangible_equity"] = r["equity"] - (b("goodwill", back=3) or 0) - (b("intangibles", back=3) or 0) if r["equity"] is not None else None
    r["roe_ttm"] = ratio(ni, r["equity"]) if r["equity"] and r["equity"] > 0 else None
    r["inventory_yoy"], r["receivables_yoy"] = growth(b("inventory"), b("inventory", 4)), growth(b("receivables"), b("receivables", 4))
    r["inventory_minus_sales_growth"] = r["inventory_yoy"] - r["revenue_yoy_q"] if None not in (r["inventory_yoy"], r["revenue_yoy_q"]) else None
    cost = s.quarter("cost_of_revenue", i)
    r["inventory_days"] = ratio((b("inventory") or 0) * 91, cost) if b("inventory") is not None else None

    # share count for market value: the cover page, unless it covers only one of several classes
    out, dil = b("shares_outstanding"), s.shares_diluted(i)
    if out and (dil is None or 0.75 < out / dil < 1.25):
        r["shares"], r["shares_basis"] = out, "outstanding"
    else:
        r["shares"], r["shares_basis"] = dil, "diluted" if dil else None
    r["bvps"] = ratio(r["equity"], r["shares"])
    r["ncav_per_share"] = ratio(ca - r["total_liabilities"], r["shares"]) if None not in (ca, r["total_liabilities"]) else None
    r["warnings"] = sorted(s.used)
    return r


def history(fin: dict[Key, list[Version]]) -> list[dict]:
    """One row per moment of publication, oldest first; moments that change nothing here are left out."""
    out, last = [], None
    for t in sorted({v.known_at for vs in fin.values() for v in vs}):
        r = snapshot(fin, t)
        if r is not None and r != last:
            out.append({"known_at": t, **r})
            last = r
    return out
