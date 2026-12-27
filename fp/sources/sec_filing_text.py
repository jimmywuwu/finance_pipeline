"""ODS-04: the words of annual reports and 8-Ks, cut into their numbered items (business, risk factors, "completed an acquisition" ...).

Only the main document, not the exhibits: an earnings 8-K therefore says little more than "see the press release".
A filing never changes, so each one is fetched once, the focus company first and the newest first, at most MAX_PER_RUN a run.
"""
import re
from html.parser import HTMLParser

from ..universe import EVENT_TICKERS, FOCUS, ISSUER_TICKERS
from .base import CheckResult, ContractError, Source, Target, require
from .sec_common import SEC_NEEDS, universe_ciks

MAX_PER_RUN = 300  # about 30 minutes, half of the job's time limit; a backlog is worked off over several runs
ANNUAL, EVENT = ("10-K", "10-K405", "10-KT", "10-K/A", "20-F"), ("8-K", "8-K/A", "8-K12B")
BLOCK = {"p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "hr", "title"}
VOID = {"br", "hr", "img", "input", "meta", "link", "col", "area", "base", "wbr"}
HEADING = re.compile(r"^(?:part\s+[iv]+\s*[.,:|–—-]*\s*)?items?\s*(\d{1,2}(?:\.\d{2})?(?:\s?[abc](?![a-z]))?)(?![\d(])\s*[.:|–—-]*\s*(.*)$", re.I)
REFERENCE = re.compile(r"^(of|in|and|to|or|above|below|is|are|as|which|for|under|has|shall|will|hereof|herein)\b|^[,;)”\"]", re.I)  # "Item 7 of this report", not a heading


def document_url(cik: int, accession: str, doc: str) -> str:
    """Before 2001 the index names a file ("0001.txt") that EDGAR does not serve; the complete submission is there."""
    if re.fullmatch(r"\d{4}\.txt", doc):
        doc = f"{accession}.txt"
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{doc}"


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.hidden = [], []

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            if tag in BLOCK:
                self.out.append("\n")
            return
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        if self.hidden or tag in ("script", "style", "ix:header") or "display:none" in style:
            self.hidden.append(tag)
        elif tag in BLOCK:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" ")

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag in self.hidden:  # also closes tags the author left open inside
                while self.hidden.pop() != tag:
                    pass
        elif tag in BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(re.sub(r"\s+", " ", data))


def to_text(body: bytes) -> str:
    try:
        s = body.decode("utf-8")
    except UnicodeDecodeError:
        s = body.decode("cp1252", "replace")
    if "<SEC-HEADER>" in s[:5000]:  # a complete submission: its first document is the report, the rest are exhibits
        s = s.split("<DOCUMENT>", 2)[1].split("</DOCUMENT>")[0] if "<DOCUMENT>" in s else s
    if re.search(r"<(html|body|div|p|font)\b", s[:200_000], re.I):
        p = _Text()
        p.feed(s)
        p.close()
        s = "".join(p.out)
    else:  # plain text of before 2002, with a few page and table marks
        s = re.sub(r"</?[A-Z][A-Z0-9-]*>", "", s)
    lines = (re.sub(r"[ \t\xa0\u200b]+", " ", x).strip() for x in s.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def sections(text: str) -> list[dict]:
    """Numbered items in the order of the document. A table of contents repeats every heading: the longest piece of each item wins."""
    marks, pos = [], 0
    for line in text.split("\n"):
        m = HEADING.match(line) if len(line) < 250 else None
        if m and not REFERENCE.match(m.group(2)):
            item = re.sub(r"\s", "", m.group(1)).upper()
            if not marks or marks[-1][1] != item:  # page headers repeat the running item
                marks.append((pos, item, m.group(2).strip(" .|")))
        pos += len(line) + 1
    best: dict[str, dict] = {}
    for (a, item, title), end in zip(marks, [m[0] for m in marks[1:]] + [len(text)]):
        body = text[a:end].strip()
        if item not in best or len(body) > len(best[item]["text"]):
            best[item] = {"item": item, "title": title or None, "text": body, "at": a}
    return sorted(best.values(), key=lambda r: r["at"])


class SecFilingText(Source):
    name = "sec_filing_text"
    parser_version = "2"
    needs = SEC_NEEDS
    tables = {"sec_filing_item": {"cik": "BIGINT", "accession_number": "VARCHAR", "kind": "VARCHAR", "item": "VARCHAR", "title": "VARCHAR", "position": "INTEGER",
                                  "chars": "INTEGER", "text": "VARCHAR"}}

    def targets(self, ctx):
        from ..catalog import build
        focus, every, events = (set(universe_ciks(ctx, t)) for t in ([FOCUS["ticker"]], ISSUER_TICKERS, EVENT_TICKERS))
        done = {k.rsplit("/", 1)[-1].removesuffix(".json") for k in ctx.store.list(f"state/{self.name}/")}
        con, made = build(ctx.store)
        if "ods.sec_filing_latest" not in made:
            raise ContractError("no filing index yet: ingest sec_submissions first")
        rows = con.execute(f"""SELECT DISTINCT cik, accession_number, form, primary_document, filing_date FROM ods.sec_filing_latest
            WHERE form IN {ANNUAL + EVENT} AND primary_document IS NOT NULL""").fetchall()
        con.close()
        h, out = {"User-Agent": ctx.cfg.sec_user_agent}, []
        for cik, acc, form, doc, day in sorted(rows, key=lambda r: (r[0] in focus, r[4], r[1]), reverse=True):
            kind = "annual" if form in ANNUAL else "event"
            key = f"{cik}_{acc}_{kind}"
            if cik in (every if kind == "annual" else events) and key not in done:
                out.append(Target(key, document_url(cik, acc, doc), "html", h))
        return out[:MAX_PER_RUN]

    def parse(self, body, target_key):
        cik, acc, kind = target_key.split("_")
        text = to_text(body)
        require(len(text) > 200, f"almost no text: {len(text)} characters")
        if kind == "event":
            text = re.split(r"\n\s*SIGNATURES?\s*\n", text)[0]
        rows = sections(text)
        # what cannot be cut is kept whole; so is a report whose only numbered lines are an index of its own headings (Intel)
        if not rows or kind == "annual" and sum(len(r["text"]) for r in rows) < len(text) / 2:
            rows = [{"item": "all", "title": None, "text": text}]
        return {"sec_filing_item": [{"cik": int(cik), "accession_number": acc, "kind": kind, "item": r["item"], "title": r["title"], "position": i, "chars": len(r["text"]), "text": r["text"]}
                                    for i, r in enumerate(rows, 1)]}

    def check(self, tables, target_key, prev):
        rows = tables["sec_filing_item"]
        got = {r["item"]: r["chars"] for r in rows}
        warn = []
        if "all" in got:
            warn.append("no numbered items found: kept as one text")
        elif target_key.endswith("_annual") and got.get("1", 0) < 5000:
            warn.append(f"the business section has only {got.get('1', 0)} characters")
        return CheckResult(warnings=warn, state={"items": len(rows), "chars": sum(got.values())})
