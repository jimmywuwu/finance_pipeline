"""ODS-03: revenue and other numbers by segment, product, region and major customer, from the XBRL file inside each 10-K / 10-Q.

The companyfacts API only carries company totals; the breakdowns exist only in the filing's own instance document. A filing
never changes, so each one is fetched once: first its file list, then the instance document named there.
"""
import json
import re
import xml.etree.ElementTree as ET

from ..universe import SEGMENT_TICKERS
from .base import CheckResult, ContractError, Source, Target, require
from .sec_common import SEC_NEEDS, universe_ciks

FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT")
# rows are kept when every dimension of the fact is one of these (others: fair value levels, equity components, debt issues ...)
AXES = {
    "StatementBusinessSegmentsAxis", "SegmentsAxis", "SubsegmentsAxis", "ProductOrServiceAxis", "ProductsAndServicesAxis", "StatementGeographicalAxis",
    "MajorCustomersAxis", "ConcentrationRiskByTypeAxis", "ConcentrationRiskByBenchmarkAxis", "ConsolidationItemsAxis", "ContractWithCustomerSalesChannelAxis",
}
X, XD, XSI = "{http://www.xbrl.org/2003/instance}", "{http://xbrl.org/2006/xbrldi}", "{http://www.w3.org/2001/XMLSchema-instance}"
NOT_INSTANCE = re.compile(r"_(cal|def|lab|pre|ref)\.xml$|^FilingSummary\.xml$|^R\d+\.xml$|^defnref|^primary_doc", re.I)


def instance_name(items: list[dict]) -> str | None:
    names = [i["name"] for i in items if i["name"].endswith(".xml") and not NOT_INSTANCE.search(i["name"])]
    inline = [n for n in names if n.endswith("_htm.xml")]
    dated = [n for n in names if re.search(r"-\d{8}[^/]*\.xml$", n)]  # mrvl-20150801.xml
    return next(iter(inline or dated), None)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


class SecSegments(Source):
    name = "sec_segments"
    parser_version = "1"
    needs = SEC_NEEDS
    tables = {
        "sec_segment_fact": {
            "cik": "BIGINT", "accession_number": "VARCHAR", "taxonomy": "VARCHAR", "concept": "VARCHAR", "unit": "VARCHAR", "period_start": "DATE",
            "period_end": "DATE", "value": "DOUBLE", "decimals": "VARCHAR", "dimensions": "MAP(VARCHAR, VARCHAR)",
        }
    }

    def targets(self, ctx):
        from ..catalog import build
        ciks = universe_ciks(ctx, SEGMENT_TICKERS)
        done = {k.rsplit("/", 1)[-1].removesuffix(".json") for k in ctx.store.list(f"state/{self.name}/")}
        con, made = build(ctx.store)
        if "ods.sec_filing_latest" not in made:
            raise ContractError("no filing index yet: ingest sec_submissions first")
        filings = con.execute(f"""SELECT cik, accession_number FROM ods.sec_filing_latest WHERE cik IN ({', '.join(map(str, ciks))}) AND form IN {FORMS} AND is_xbrl
            ORDER BY filing_date, accession_number""").fetchall()
        con.close()
        h = {"User-Agent": ctx.cfg.sec_user_agent}
        return [Target(f"{cik}_{acc}-index", f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/index.json", "json", h)
                for cik, acc in dict.fromkeys(filings) if f"{cik}_{acc}" not in done]

    def expand(self, target, body):
        if not target.key.endswith("-index"):
            return []
        name = instance_name(json.loads(body)["directory"]["item"])
        return [Target(target.key.removesuffix("-index"), target.url.rsplit("/", 1)[0] + "/" + name, "xml", target.headers)] if name else []

    def parse(self, body, target_key):
        if target_key.endswith("-index"):
            try:
                items = json.loads(body)["directory"]["item"]
            except (ValueError, KeyError, TypeError):
                raise ContractError("not a filing index")
            require(items, "empty filing index")
            require(instance_name(items) is not None, "no XBRL instance document in the filing index")
            return {"sec_segment_fact": []}
        cik, acc = target_key.split("_")
        try:
            root = ET.fromstring(body)
        except ET.ParseError as e:
            raise ContractError(f"not XML: {e}")
        require(root.tag == X + "xbrl", f"not an XBRL instance document: {root.tag}")
        spaces = {}  # namespace uri -> short name, e.g. us-gaap, srt, dei, or the company's own
        ctxs = {}
        for c in root.iter(X + "context"):
            entity = c.find(f"{X}entity/{X}identifier")
            require(entity is not None and int(entity.text) == int(cik), f"the document belongs to {entity is not None and entity.text}, not {cik}")
            members = [(_local(m.get("dimension")), (m.text or "").strip()) for m in c.iter(XD + "explicitMember")]
            if not members or c.find(f".//{XD}typedMember") is not None or any(a not in AXES for a, _ in members):
                continue
            t = lambda n: (c.findtext(f"{X}period/{X}{n}") or "").strip()[:10] or None  # noqa: E731, B023
            ctxs[c.get("id")] = (t("startDate"), t("endDate") or t("instant"), dict(sorted(members)))
        units = {}
        for u in root.iter(X + "unit"):
            div = u.find(X + "divide")
            ms = [_local(m.text.strip()) for m in u.iter(X + "measure")]
            units[u.get("id")] = "/".join(ms) if div is not None else "*".join(ms)
        rows = {}
        for f in root:
            ref, unit = ctxs.get(f.get("contextRef")), units.get(f.get("unitRef"))
            if ref is None or unit is None or f.get(XSI + "nil") == "true" or not (f.text or "").strip():
                continue
            uri = f.tag[1:].split("}")[0]
            tax = spaces.setdefault(uri, re.sub(r"^\d{4}.*$", "", uri.rstrip("/").split("/")[-1]) or uri.rstrip("/").split("/")[-2])
            r = {"cik": int(cik), "accession_number": acc, "taxonomy": tax, "concept": _local(f.tag), "unit": unit, "period_start": ref[0], "period_end": ref[1],
                 "value": float(f.text), "decimals": f.get("decimals"), "dimensions": ref[2]}
            rows[json.dumps(r, sort_keys=True)] = r  # inline documents repeat facts
        return {"sec_segment_fact": list(rows.values())}

    def check(self, tables, target_key, prev):
        n = len(tables["sec_segment_fact"])
        return CheckResult(state={"rows": n})
