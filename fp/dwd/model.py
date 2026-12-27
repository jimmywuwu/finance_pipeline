"""The DWD rules as plain functions on rows (no storage, no SQL), so each one can be tested alone."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from .metrics import COVER, FORMULAS, METRICS, SPLIT_OVERRIDES

NY = ZoneInfo("America/New_York")
ANNUAL_FORMS = ("10-K", "10-K405", "10-KT", "20-F")
QUARTER_FORMS = ("10-Q",)
MATERIAL = 0.005  # a change of at most 0.5% is "minor": rounding, small corrections
DAY = timedelta(days=1)


# ---------- fiscal calendar ----------
@dataclass
class Period:
    fiscal_year: int
    fiscal_quarter: int
    start: date
    end: date
    inferred: bool = False  # no 10-Q was filed for it (e.g. NXP before 2019)

    @property
    def weeks(self) -> int:
        """13, or 14 in the long quarter of a 53-week year: about 7% more of everything that adds up over time."""
        return round(((self.end - self.start).days + 1) / 7)

    @property
    def calendar(self) -> tuple[int, int]:
        """Calendar quarter that holds the middle of the period, so quarters of different companies can be compared."""
        mid = self.start + (self.end - self.start) / 2
        return mid.year, (mid.month - 1) // 3 + 1


def _distinct(dates, gap=10) -> list[date]:
    out = []
    for d in sorted(set(dates)):
        if not out or (d - out[-1]).days > gap:
            out.append(d)
    return out


def fiscal_calendar(annual_ends, quarter_ends, fact_quarter_ends=()) -> list[Period]:
    """Quarters of one company from the report dates of its annual and quarterly filings.

    `fact_quarter_ends` (ends of reported three-month periods) give the exact date where no 10-Q exists.
    """
    years = _distinct(annual_ends)
    quarters = _distinct(quarter_ends)
    if not years:
        return []
    # the year before the first annual report, and the open year after the last one
    bounds = [years[0] - timedelta(days=364)] + years + [years[-1] + timedelta(days=364)]
    out = []
    for i, (prev, end) in enumerate(zip(bounds, bounds[1:])):
        is_open = i == len(bounds) - 2
        if not 300 < (end - prev).days < 430:
            continue  # a gap in the annual reports, or a transition period: no quarters are guessed
        ends: dict[int, tuple[date, bool]] = {} if is_open else {4: (end, False)}
        for n in (1, 2, 3):
            want = prev + (end - prev) * n / 4
            near = [q for q in quarters if prev < q < end and abs((q - want).days) <= 20]
            if near:
                ends[n] = (min(near, key=lambda q: abs((q - want).days)), False)
            elif not is_open:
                near = [q for q in fact_quarter_ends if abs((q - want).days) <= 10]
                ends[n] = (max(set(near), key=near.count) if near else want, True)
        start = prev + DAY
        fy = (end - timedelta(days=7)).year
        for n in sorted(ends):
            if n > 1 and n - 1 not in ends:
                break  # an open year with a missing quarter: later ones would get a wrong start
            e, inferred = ends[n]
            out.append(Period(fy, n, start, e, inferred))
            start = e + DAY
    return out


def locate(cal: list[Period], start: date | None, end: date, kind: str) -> tuple[str, Period, date | None] | None:
    """(period type, fiscal quarter it ends in, period start) of a fact, or None when it is not a fiscal period.

    Types: I = balance at quarter end, Q = three months, YTD = six or nine months, FY = full year. Trailing twelve months
    and other odd spans (Amazon reports them) are None.
    """
    p = min(cal, key=lambda p: abs((p.end - end).days), default=None)
    if p is None or abs((p.end - end).days) > 4:
        return None
    if kind == "stock":
        return ("I", p, None) if start is None else None
    if start is None:
        return None
    days = (end - start).days + 1
    if 70 <= days <= 105:
        return "Q", p, p.start
    first = next(c.start for c in cal if c.fiscal_year == p.fiscal_year)
    if abs((start - first).days) > 10:
        return None
    if p.fiscal_quarter == 4 and 340 <= days <= 385:
        return "FY", p, first
    if (p.fiscal_quarter == 2 and 160 <= days <= 200) or (p.fiscal_quarter == 3 and 250 <= days <= 290):
        return "YTD", p, first
    return None


def locate_cover(cal: list[Period], day: date) -> tuple[str, Period, None] | None:
    p = max((p for p in cal if p.end <= day), key=lambda p: p.end, default=None)
    return ("I", p, None) if p and (day - p.end).days <= 110 else None


# ---------- splits ----------
def split_events(actions) -> dict[str, list[tuple[date, float]]]:
    out = defaultdict(list)
    for a in actions:
        if a["kind"] == "split":
            out[a["symbol"]].append((a["action_date"], a["numerator"] / a["denominator"]))
    return {s: sorted(v) for s, v in out.items()}


def share_factor(symbol: str, splits, known: datetime) -> float:
    """Today's shares per share at the time of a filing."""
    f, day = 1.0, known.replace(tzinfo=timezone.utc).astimezone(NY).date()
    for d, ratio in splits.get(symbol, ()):
        if d > day:
            f *= SPLIT_OVERRIDES.get((symbol, d.isoformat()), ratio)
    return f


# ---------- versions ----------
@dataclass
class Version:
    known_at: datetime
    value: float  # in today's shares
    reported: float | None = None
    factor: float = 1.0
    source: str = "reported"  # reported | derived
    rule: str | None = None  # how a derived value was made
    quality: str = "ok"  # ok | mixed_basis | scale_fixed | sign_fixed
    concept: str | None = None
    accession: str | None = None
    form: str | None = None
    reason: str | None = None  # why it differs from the version before; None for the first
    recast: bool = False  # the value is on a basis that differs from the one first used for this history


def differs(a: float, b: float, tol: float) -> bool:
    return abs(a - b) > tol * max(abs(a), abs(b))


def why(old: Version, new: Version, anchor_same: bool | None) -> str:
    """Reason of a revision. Only what the numbers show; everything else is `unknown`.

    anchor_same: in the same filing, did net income (or total assets, for balances) stay what it was? None = not reported.
    """
    if old.source != new.source:
        return "now_reported" if new.source == "reported" else "input_revised"
    if new.source == "derived":
        return "input_revised"
    if old.factor != new.factor and not differs(old.value, new.value, 0.02 if abs(new.reported) > 0.5 else 0.06):
        return "split"
    if old.value == -new.value:
        return "sign_flip"
    if not differs(old.value, new.value, MATERIAL):
        return "minor"
    if old.concept != new.concept:
        return "concept_changed"
    if anchor_same is None:
        return "unknown"
    return "reclassified" if anchor_same else "restated"


MATERIAL_REASONS = ("reclassified", "restated", "concept_changed", "sign_flip", "unknown", "input_revised", "now_reported")


def versions(obs: list[Version], anchor=None) -> list[Version]:
    """Observations of one number over time -> one version per change. `anchor(accession)` feeds why()."""
    out: list[Version] = []
    for o in sorted(obs, key=lambda o: (o.known_at, o.accession or "")):
        if out and out[-1].source == o.source:
            if out[-1].value == o.value or (o.reported is not None and (out[-1].reported, out[-1].factor) == (o.reported, o.factor)):
                continue
        if out:
            r = why(out[-1], o, anchor(o.accession) if anchor else None)
            # after a split the number is only restated in new shares, with fewer digits: keep the precise one
            o = replace(o, reason=r, value=out[-1].value if r == "split" else o.value,
                        recast=out[-1].recast or (r in MATERIAL_REASONS and differs(out[-1].value, o.value, MATERIAL)))
        out.append(o)
    return out


def at(vs: list[Version], t: datetime) -> Version | None:
    cur = None
    for v in vs:
        if v.known_at > t:
            break
        cur = v
    return cur


def combine(parts: list[tuple[int, list[Version]]], rule: str, check_basis: bool) -> list[Version]:
    """A value computed from others, re-computed whenever one of them changes: what one could have calculated on that day."""
    if not all(vs for _, vs in parts):
        return []
    begin = max(vs[0].known_at for _, vs in parts)
    out = []
    for t in sorted({v.known_at for _, vs in parts for v in vs if v.known_at >= begin} | {begin}):
        now = [(s, at(vs, t)) for s, vs in parts]
        val = sum(s * v.value for s, v in now)
        newest = max((v for _, v in now), key=lambda v: v.known_at)
        # subtracting nine months on the old basis from a year on the new one gives a wrong quarter: say so
        mixed = any(v.quality == "mixed_basis" for _, v in now) or (check_basis and len({v.recast for _, v in now}) > 1)
        out.append(Version(t, val, source="derived", rule=rule, quality="mixed_basis" if mixed else "ok",
                           accession=newest.accession, form=newest.form, recast=any(v.recast for _, v in now)))
    return versions(out)


def merge(reported: list[Version], derived: list[Version]) -> list[Version]:
    """A computed value stands in until the company reports the number itself."""
    if not reported:
        return derived
    early = [v for v in derived if v.known_at < reported[0].known_at]
    if not early:
        return reported
    head = reported[0]
    if head.value == early[-1].value:
        return early + reported[1:]
    return early + [replace(head, reason=why(early[-1], head, None))] + reported[1:]


Key = tuple[str, str, int, int]  # metric, period type, fiscal year, fiscal quarter


def same_concept_as_the_year(best: dict, stats: dict):
    """One filing, one metric, one fiscal year: use a single concept. E.g. share-based compensation is often reported for
    three months as the expense in the income statement, but for nine months as the add-back in the cash flow statement."""
    top: dict[tuple, int] = {}
    for (key, acc), (rank, _) in best.items():
        if METRICS[key[0]].kind == "flow" and key[1] != "Q":
            k = (key[0], key[2], acc)
            top[k] = min(rank, top.get(k, 99))
    for (key, acc), (rank, _) in list(best.items()):
        if key[1] == "Q" and rank > top.get((key[0], key[2], acc), 99):
            del best[key, acc]
            stats["quarter_on_another_concept"] += 1


def fix_filer_errors(obs: dict[Key, list[Version]], stats: dict):
    """Mistakes in the structured data itself (the printed reports are right). Only those that prove themselves are touched."""
    # share counts filed in thousands or millions without saying so
    for metric in ("shares_basic", "shares_diluted", "shares_outstanding"):
        vs = [o for k, seq in obs.items() if k[0] == metric for o in seq]
        typical = median(o.value for o in vs) if vs else 0
        for o in vs:
            for scale in (1e3, 1e6):
                if o.value > 0 and 0.1 < o.value * scale / typical < 10:
                    o.value *= scale
                    o.quality = "scale_fixed"
                    stats["shares_scale_fixed"] += 1
                    break
    first = {k: min(seq, key=lambda o: o.known_at) for k, seq in obs.items()}
    drop: set[tuple[Key, str]] = set()
    for (metric, t, fy, q), seq in obs.items():
        if METRICS[metric].kind != "flow":
            continue
        own, nxt = first[metric, t, fy, q], first.get((metric, t, fy + 1, q))
        ytd, q1 = first.get((metric, "YTD", fy, q)), first.get((metric, "Q", fy, 1))
        for o in seq:
            # numbers of one year filed under the dates of the year before (Amazon's quarters in its 2012 annual report)
            if nxt and o.value == nxt.value and differs(o.value, own.value, 0.02) and nxt.known_at < o.known_at:
                also = METRICS if metric in ("revenue", "net_income") else [metric]
                drop.update(((x, t, fy, n), o.accession) for n in ((1, 2, 3, 4) if t == "Q" else (q,)) for x in also)
            # six or nine months filed as three
            if t == "Q" and ytd and q1 and q > 1 and o.value == ytd.value and abs(q1.value) > 0.01 * abs(o.value):
                drop.add(((metric, t, fy, q), o.accession))
    # a loss per share filed without its minus sign: net income of the same period decides
    for key, seq in obs.items():
        if key[0] in ("eps_basic", "eps_diluted"):
            ni = {o.value > 0 for o in obs.get(("net_income", *key[1:]), ())}
            if len(ni) == 1:
                drop.update((key, o.accession) for o in seq if (o.value > 0) not in ni and any(x.value * o.value < 0 for x in seq))
    for key, seq in list(obs.items()):
        keep = [o for o in seq if (key, o.accession) not in drop]
        stats["wrong_tag_dropped"] += len(seq) - len(keep)
        if keep:
            obs[key] = keep
        else:
            del obs[key]


def company_financials(symbol: str, facts: list[dict], cal: list[Period], splits) -> tuple[dict[Key, list[Version]], dict[str, int]]:
    """All versions of all metrics of one company. facts: concept, unit, period_start, period_end, value, accession, form, known_at."""
    shared = defaultdict(list)  # a concept can serve two metrics (EPS basic and diluted)
    for m, d in METRICS.items():
        for i, c in enumerate(d.concepts):
            shared[c].append((m, i))
    stats = defaultdict(int)
    best: dict[tuple[Key, str], tuple[int, dict]] = {}
    for f in facts:
        for m, rank in shared.get(f["concept"], ()):
            d = METRICS[m]
            if f["unit"] != d.unit:
                continue
            loc = locate_cover(cal, f["period_end"]) if f["concept"] == COVER else locate(cal, f["period_start"], f["period_end"], d.kind)
            if loc is None:
                stats["not_a_fiscal_period"] += 1
                continue
            key = (m, loc[0], loc[1].fiscal_year, loc[1].fiscal_quarter)
            cur = best.get((key, f["accession"]))
            if cur is None or rank < cur[0]:
                best[key, f["accession"]] = (rank, f)
            elif rank == cur[0] and f["value"] != cur[1]["value"]:
                stats["two_values_in_one_filing"] += 1
                if abs((f["period_end"] - loc[1].end).days) < abs((cur[1]["period_end"] - loc[1].end).days):
                    best[key, f["accession"]] = (rank, f)
    same_concept_as_the_year(best, stats)
    obs: dict[Key, list[Version]] = defaultdict(list)
    for (key, acc), (_, f) in best.items():
        unit, factor = METRICS[key[0]].unit, 1.0
        if unit != "USD":
            factor = share_factor(symbol, splits, f["known_at"])
        v = f["value"] / factor if unit == "USD/shares" else f["value"] * factor
        obs[key].append(Version(f["known_at"], v, f["value"], factor, concept=f["concept"], accession=acc, form=f["form"]))
    for key, seq in obs.items():
        d = METRICS[key[0]]
        good = [o for o in seq if o.concept not in d.weak]
        if good:
            obs[key] = good
        if d.positive:
            for o in obs[key]:
                if o.value < 0:
                    o.value, o.quality = -o.value, "sign_fixed"
                    stats["sign_fixed"] += 1
    fix_filer_errors(obs, stats)
    # net income and total assets first: they tell a reclassification from a restatement
    base: dict[Key, list[Version]] = {}
    moved: dict[tuple, bool] = {}
    for key in sorted(obs, key=lambda k: k[0] not in ("net_income", "total_assets")):
        ref = "total_assets" if METRICS[key[0]].kind == "stock" else "net_income"
        if key[0] == ref:
            seq = sorted(obs[key], key=lambda o: (o.known_at, o.accession))
            for i, o in enumerate(seq):
                moved[key, o.accession] = i > 0 and differs(seq[i - 1].value, o.value, MATERIAL)
            base[key] = versions(obs[key], lambda a: False)
        else:
            base[key] = versions(obs[key], lambda a, k=(ref, *key[1:]): None if (k, a) not in moved else not moved[k, a])
    # a filing that recasts last year's number has this year's on the new basis from the start
    recast_by = {(k[0], v.accession) for k, vs in base.items() for v in vs[1:]
                 if v.reason in ("reclassified", "restated", "unknown", "concept_changed") and differs(v.value, vs[0].value, MATERIAL)}
    for k, vs in base.items():
        if (k[0], vs[0].accession) in recast_by:
            base[k] = [replace(v, recast=True) for v in vs]
    out = dict(base)
    for m, d in METRICS.items():
        if d.kind != "flow":
            continue
        for fy in {k[2] for k in base if k[0] == m}:
            g = lambda t, q: base.get((m, t, fy, q), [])  # noqa: E731
            q1, y2, y3, full = g("Q", 1), g("YTD", 2), g("YTD", 3), g("FY", 4)
            for q, parts, rule in ((2, [(1, y2), (-1, q1)], "6M-Q1"), (3, [(1, y3), (-1, y2)], "9M-6M"), (4, [(1, full), (-1, y3)], "FY-9M")):
                got = merge(g("Q", q), combine(parts, rule, True))
                if got:
                    out[m, "Q", fy, q] = got
            if not out.get((m, "Q", fy, 4)):
                three = [out.get((m, "Q", fy, q), []) for q in (1, 2, 3)]
                got = combine([(1, full), *[(-1, x) for x in three]], "FY-Q1-Q2-Q3", True)
                if got:
                    out[m, "Q", fy, 4] = got
    plain = dict(out)
    for m, alts in FORMULAS.items():
        periods = {k[1:] for k in plain if k[0] in {x for alt in alts for _, x in alt}}
        for p in periods:
            for alt in alts:
                rule = " ".join(("+" if s > 0 else "-") + x for s, x in alt).removeprefix("+")
                got = combine([(s, plain.get((x, *p), [])) for s, x in alt], rule, False)
                if got:
                    out[(m, *p)] = merge(plain.get((m, *p), []), got)
                    break
    return out, dict(stats)


# ---------- filings and macro ----------
def reaction_day(accepted_utc: datetime, trading_days: list[date]) -> date | None:
    """First session whose close can reflect a filing: the same day when accepted before 16:00 in New York."""
    from bisect import bisect_left, bisect_right
    ny = accepted_utc.replace(tzinfo=timezone.utc).astimezone(NY)
    i = bisect_left(trading_days, ny.date()) if ny.time() < time(16) else bisect_right(trading_days, ny.date())
    return trading_days[i] if i < len(trading_days) else None


def session(accepted_utc: datetime) -> str:
    t = accepted_utc.replace(tzinfo=timezone.utc).astimezone(NY).time()
    return "pre_market" if t < time(9, 30) else "regular" if t < time(16) else "after_close"


# series -> (frequency, days from the end of the observation period until it was normally public). Rounded up; an estimate:
# FRED only serves today's revised values, and releases are sometimes late (government shutdowns).
MACRO_LAG = {"CPIAUCSL": ("monthly", 16), "INDPRO": ("monthly", 18), "IPG3344S": ("monthly", 18), "PAYEMS": ("monthly", 10),
             "UMCSENT": ("monthly", 2), "AAA": ("monthly", 5), "BAA": ("monthly", 5)}


def macro_available(series: str, obs: date) -> tuple[str, date]:
    freq, lag = MACRO_LAG.get(series, ("daily", 1))
    if freq == "monthly":
        obs = (obs.replace(day=1) + timedelta(days=32)).replace(day=1) - DAY
    d = obs + timedelta(days=lag)
    while freq == "daily" and d.weekday() > 4:
        d += DAY
    return freq, d
