"""Revenue by product line and by business segment, one row per version, for any company that tags it.

Companies choose their own categories, change them, and list parts next to the total they belong to. No company-specific rules here:
the categories that add up to the company's revenue are the `top` level, everything else listed with them is `detail`.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from itertools import combinations

from . import model as m

AXIS = {"ProductOrServiceAxis": "product", "ProductsAndServicesAxis": "product", "StatementBusinessSegmentsAxis": "segment", "SegmentsAxis": "segment", "SubsegmentsAxis": "segment"}
WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+")
MAX_MEMBERS = 14  # 2^14 combinations at most

COLUMNS = {"company_id": "VARCHAR", "axis": "VARCHAR", "category": "VARCHAR", "label": "VARCHAR", "period_type": "VARCHAR", "fiscal_year": "INTEGER", "fiscal_quarter": "INTEGER",
           "period_end": "DATE", "calendar_year": "INTEGER", "calendar_quarter": "INTEGER", "version": "INTEGER", "is_latest": "BOOLEAN", "known_at": "TIMESTAMP", "value": "DOUBLE",
           "level": "VARCHAR", "parent": "VARCHAR", "superseded_at": "TIMESTAMP", "source": "VARCHAR", "derivation": "VARCHAR", "quality": "VARCHAR", "member": "VARCHAR", "concept": "VARCHAR", "accession_number": "VARCHAR"}


def name(member: str) -> tuple[str, str]:
    """(key, label). The key survives small changes of spelling: nvda:DatacenterMember = nvda:DataCenterMember, OEMandIP = OEMIP."""
    words = WORDS.findall(re.sub("(?<=[A-Zs])and(?=[A-Z])", "And", member.split(":")[-1].removesuffix("Member")))
    if len(words) > 1 and words[-1] == "Segment":
        words.pop()
    return "".join(w for w in words if w.lower() != "and").lower(), " ".join(words)


def axis_of(dimensions: dict) -> tuple[str, str] | None:
    """(axis, member) when the fact is split by exactly one business dimension."""
    d = dict(dimensions)
    if d.get("ConsolidationItemsAxis", "").endswith(":OperatingSegmentsMember"):
        del d["ConsolidationItemsAxis"]
    if len(d) != 1:
        return None
    (axis, member), = d.items()
    # some filers put regions on the segment axis
    return (AXIS[axis], member) if axis in AXIS and not member.startswith("country:") else None


def parts_of(total: float, values: dict[str, float], unit: float) -> tuple[str, ...] | None:
    """The categories that add up to `total`: all of them if they do, else the fewest. Two at least."""
    live = sorted((k for k, v in values.items() if v and abs(v) < abs(total)), key=lambda k: -abs(values[k]))
    if len(live) < 2 or len(live) > MAX_MEMBERS:
        return None
    for n in (len(live), *range(2, len(live))):
        for c in combinations(live, n):
            if abs(sum(values[k] for k in c) - total) <= unit * (n + 1) / 2 + 1:  # each number is rounded on its own
                return c
    return None


def levels(totals, values: dict[str, float], unit: float) -> dict[str, tuple[str, str | None]]:
    """{category: (level, parent)}; empty when nothing adds up."""
    top = next((p for p in (parts_of(t, values, unit) for t in totals) if p), None)
    if not top:
        return {}
    out = {k: ("top", None) for k in top}
    rest = {k: v for k, v in values.items() if k not in top}
    for k in top:
        for x in parts_of(values[k], rest, unit) or ():
            out[x] = ("detail", k)
    return out | {k: ("detail", None) for k in rest if k not in out}


def segment_revenue(facts: list[dict], cal: list[m.Period], totals: dict) -> tuple[list[dict], list[tuple]]:
    """facts: rows of ods.sec_segment_fact with known_at. totals: {(period type, fiscal year, quarter): revenue values ever reported}.

    Returns the rows, and the (axis, period) groups whose categories do not add up to revenue.
    """
    groups = defaultdict(dict)
    for f in facts:
        a, where = axis_of(f["dimensions"]), m.locate(cal, f["period_start"], f["period_end"], "flow")
        if a and where:
            groups[f["accession_number"], a[0], where[0], where[1].fiscal_year, where[1].fiscal_quarter].setdefault(name(a[1])[0], f | {"member": a[1]})
    obs, info, odd, sets = defaultdict(list), {}, [], defaultdict(list)
    for (acc, axis, ptype, fy, q), g in groups.items():
        values = {k: f["value"] for k, f in g.items()}
        unit = max(10.0 ** -int(f["decimals"]) if (f["decimals"] or "INF") != "INF" else 1.0 for f in g.values())
        lv = levels(totals.get((ptype, fy, q), ()), values, unit)
        if not lv and len(g) > 1:
            odd.append((axis, ptype, fy, q))
        if lv:
            sets[axis, ptype, fy, q].append((next(iter(g.values()))["known_at"], set(g)))
        for k, f in g.items():
            obs[axis, k, ptype, fy, q].append(m.Version(f["known_at"], f["value"], reported=f["value"], concept=f["concept"], accession=acc))
            info[axis, k, ptype, fy, q, acc] = (*lv.get(k, (None, None)), f["member"])
    series = {k: m.versions(v) for k, v in obs.items()}
    for (axis, k, ptype, fy, q), year in list(series.items()):
        if ptype != "FY":
            continue
        got = []
        for v in year:  # only when the year itself changes: quarters recast later belong to another set of categories
            nine = m.at(series.get((axis, k, "YTD", fy, 3), []), v.known_at)
            three = [m.at(series.get((axis, k, "Q", fy, i), []), v.known_at) for i in (1, 2, 3)]
            if nine or all(three):
                got.append(m.Version(v.known_at, v.value - (nine.value if nine else sum(x.value for x in three)), source="derived",
                                     rule="FY - 9M" if nine else "FY - Q1 - Q2 - Q3", concept=v.concept, accession=v.accession))
                info[axis, k, "Q", fy, 4, v.accession] = info[axis, k, "FY", fy, 4, v.accession]
            before = series.get((axis, k, "FY", fy - 1, 4), [])
            recast = next((x for x in before if got and x.accession == v.accession and x.reason), None)
            if recast and m.differs(recast.value, m.at(before, recast.known_at - m.timedelta(seconds=1)).value, m.MATERIAL):
                got[-1].quality = "mixed_basis"  # this annual report also moved the year before to new definitions, its nine months are on the old ones
        if got:
            later = any(x[-1].known_at > got[-1].known_at and m.differs(x[-1].value, m.at(x, got[-1].known_at).value, m.MATERIAL)
                        for i in (1, 2, 3) if (x := series.get((axis, k, "Q", fy, i))) and m.at(x, got[-1].known_at))
            got = m.versions(got)
            if later and got[-1].quality == "ok":
                got[-1] = replace(got[-1], quality="older_basis")
            series[axis, k, "Q", fy, 4] = m.merge(series.get((axis, k, "Q", fy, 4), []), got)
    # what one category wins by a change of definition another one loses, so the whole set is marked
    for (axis, ptype, fy, q), found in sets.items():
        if ptype == "FY":
            for _, keys in found:
                vs = [x for k in keys for x in series.get((axis, k, "Q", fy, 4), []) if x.source == "derived"]
                if any(x.quality == "mixed_basis" or x.value < 0 for x in vs):
                    for x in vs:
                        x.quality = "mixed_basis"

    def superseded_at(axis, k, ptype, fy, q):
        """When a later filing split the same period into a complete set without this category."""
        found = sorted(sets.get((axis, ptype, fy, q)) or (sets.get((axis, "FY", fy, 4), []) if (ptype, q) == ("Q", 4) else []), key=lambda x: x[0])
        last = max((i for i, (_, keys) in enumerate(found) if k in keys), default=None)
        return found[last + 1][0] if last is not None and last + 1 < len(found) else None

    at = {(p.fiscal_year, p.fiscal_quarter): p for p in cal}
    rows = []
    for (axis, k, ptype, fy, q), vs in sorted(series.items()):
        p = at[fy, q]
        for i, v in enumerate(vs, 1):
            level, parent, member = info[axis, k, ptype, fy, q, v.accession]
            rows.append({"axis": axis, "category": k, "label": name(member)[1], "period_type": ptype, "fiscal_year": fy, "fiscal_quarter": q, "period_end": p.end,
                         "calendar_year": p.calendar[0], "calendar_quarter": p.calendar[1] if ptype == "Q" else None, "version": i, "is_latest": i == len(vs), "known_at": v.known_at,
                         "value": v.value, "level": level, "parent": parent, "superseded_at": superseded_at(axis, k, ptype, fy, q), "source": v.source, "derivation": v.rule, "quality": v.quality, "member": member,
                         "concept": v.concept, "accession_number": v.accession})
    return rows, odd
