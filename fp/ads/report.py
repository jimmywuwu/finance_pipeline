"""One page on any company in the lake: what it is, how it is doing, what it costs, and what each school would say."""
from __future__ import annotations

from .rules import RULES
from .segments import THEMES

PERCENT = {(r.school, r.id) for r in RULES if r.percent}
SCHOOLS = {"graham": "Graham 防禦型投資人", "lynch": "Lynch 合理價成長", "marks": "Marks 週期溫度", "oneil": "O'Neil 價量與成長（不含機構持股）"}
CATEGORY = {"turnaround": "轉機股（近三年曾虧損，現在獲利）", "losing_money": "虧損中", "cyclical": "循環股（營業利益率五年內擺動超過 20 個百分點）", "fast_grower": "快速成長股",
            "stalwart": "穩定成長股", "slow_grower": "緩慢成長股", None: "無法分類"}
MARK = {"pass": "✅", "fail": "❌", "no_data": "⚪"}


def pct(x, sign=False):
    return "—" if x is None else f"{x * 100:{'+' if sign else ''}.1f}%"


def num(x, d=1):
    return "—" if x is None else f"{x:,.{d}f}"


def usd(x):
    return "—" if x is None else f"{x / 1e8:,.1f}"  # 億美元


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(map(str, r)) + " |" for r in rows)])


def segments(q, company: str, known_at) -> list[str]:
    """Revenue by category, and the same market at other companies, as far as it was public with the newest report used on this page."""
    if not q("SELECT 1 FROM information_schema.tables WHERE table_schema = 'dws' AND table_name = 'segment_quarterly'"):
        return []
    rows, out = q("SELECT * FROM dws.segment_quarterly_asof(?) WHERE company_id = ? ORDER BY period_end DESC, revenue DESC", known_at, company), []
    for axis, title in (("product", "產品／市場"), ("segment", "事業部門")):
        mine = [r for r in rows if r["axis"] == axis]
        ends = sorted({r["period_end"] for r in mine if r["level"] == "top"})[-5:]
        if not ends:
            continue
        cell = {(r["category"], r["period_end"]): r for r in mine}
        now = [r for r in mine if r["period_end"] == ends[-1]]
        order = [x for r in now if r["level"] == "top" for x in (r, *(d for d in now if d["parent"] == r["category"]))] + [r for r in now if r["level"] == "detail" and not r["parent"]]
        heads = [f"FY{r['fiscal_year']} Q{r['fiscal_quarter']}" for e in ends for r in [next(r for r in mine if r["period_end"] == e)]]
        out += [f"## 營收：依{title}", table(["類別", *heads, "年增", "佔營收"], [
            [("" if r["level"] == "top" else "└ ") + r["label"], *(usd(cell[r["category"], e]["revenue"]) if (r["category"], e) in cell else "—" for e in ends), pct(r["yoy"], True), pct(r["share_of_revenue"])]
            for r in order])]
        gone = {}
        for r in mine:
            if r["level"] == "top" and r["category"] not in {x["category"] for x in now}:
                gone.setdefault(r["category"], f"{r['label']}（到 FY{r['fiscal_year']} Q{r['fiscal_quarter']}）")
        if gone:
            out.append("以前用過、現在沒有的類別，不和現在的硬接：" + "、".join(gone.values()))
    for theme, title in THEMES.items():
        cmp = q("SELECT * FROM ads.segment_compare_asof(?) WHERE theme = ? ORDER BY period_end DESC", known_at, theme)
        if not any(r["company_id"] == company for r in cmp):
            continue
        cq = sorted({(r["calendar_year"], r["calendar_quarter"]) for r in cmp})[-5:]
        cell = {(r["company_id"], r["calendar_year"], r["calendar_quarter"]): r for r in cmp}
        latest = {}
        for r in cmp:
            latest.setdefault(r["company_id"], r)
        body = [[f"**{c}**" if c == company else c, "" if r["fit"] == "same" else "⚠️ 範圍較大", *(usd(cell[c, *k]["revenue"]) if (c, *k) in cell else "—" for k in cq), pct(r["yoy"], True), pct(r["share_of_revenue"])]
                for c, r in sorted(latest.items(), key=lambda x: (x[1]["fit"] != "same", -x[1]["revenue"]))]
        out += [f"## {title}：和其他公司比（對齊日曆季度）", table(["", "", *(f"{y} Q{n}" for y, n in cq), "最近一季年增", "佔營收"], body), *("- " + f"{c}：{r['note']}" for c, r in latest.items())]
    return out


def report(con, company: str, day: str | None = None) -> str:
    def q(sql, *args):
        cur = con.execute(sql, args)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    company = company.upper()
    who = q("SELECT * FROM dwd.dim_company WHERE company_id = ?", company)
    if not who:
        have = ", ".join(r["company_id"] for r in q("SELECT company_id FROM dwd.dim_company ORDER BY 1"))
        raise SystemExit(f"{company} is not in the lake; available: {have}")
    val = q("SELECT * FROM dws.dws_valuation_daily WHERE company_id = ? AND trade_date <= coalesce(?::DATE, DATE '9999-01-01') ORDER BY trade_date DESC LIMIT 1", company, day)
    if not val:
        raise SystemExit(f"no valuation for {company} on or before {day}")
    v, d = val[0], val[0]["trade_date"]
    f = q("SELECT * FROM dws.dws_fundamental WHERE company_id = ? AND known_at = ?", company, v["known_at"])[0]
    t = (q("SELECT * FROM dws.dws_technical_daily WHERE symbol = ? AND trade_date = ?", company, d) or [{}])[0]
    cat = q("SELECT category FROM ads.lynch_category WHERE company_id = ? AND trade_date = ?", company, d)[0]["category"]
    out = [f"# {who[0]['name']}（{company}）", f"{d} 收盤 {v['close']:.2f} 美元｜財報到 FY{f['fiscal_year']} Q{f['fiscal_quarter']}（{f['period_end']} 止）｜{who[0]['industry']}｜金額單位：億美元"]

    out += ["## 現況", table(["", "近四季", "年增"], [
        ["營收", usd(f["revenue_ttm"]), pct(f["revenue_yoy_ttm"], True)], ["營業利益", usd(f["operating_income_ttm"]), ""], ["淨利", usd(f["net_income_ttm"]), pct(f["eps_yoy_ttm"], True) + "（EPS）" if f["eps_yoy_ttm"] is not None else ""],
        ["自由現金流", usd(f["fcf_ttm"]), ""], ["毛利率／營業利益率", f"{pct(f['gross_margin_ttm'])}／{pct(f['operating_margin_ttm'])}", ""], ["研發佔營收", pct(f["rd_expense_ttm"] / f["revenue_ttm"] if f["rd_expense_ttm"] and f["revenue_ttm"] else None), ""],
        ["股東權益報酬率", pct(f["roe_ttm"]), ""], ["現金與短投／有息負債", f"{usd(f['cash_and_investments'])}／{usd(f['total_debt'])}", ""]])]
    if f["net_income_ttm"] is not None and f["operating_income_ttm"] and abs(f["net_income_ttm"] - f["operating_income_ttm"] * 0.79) > 0.4 * abs(f["operating_income_ttm"]):
        out.append("> 淨利和本業獲利差距很大，可能有一次性損益或異常稅額；看本益比時以「本業」那一行為準。")

    if f["weeks_vs_last_year"]:
        out.append(f"> 這一季比去年同季{'多' if f['weeks_vs_last_year'] > 0 else '少'}一週，營收年增率約有 7 個百分點來自天數，沒有調整。")

    out += ["## 各季", table(["季度", "營收", "營收年增", "營業利益", "淨利", "單季 EPS"], [
        [f"FY{r['fiscal_year']} Q{r['fiscal_quarter']}", usd(r["revenue"]), pct(r["yoy"], True), usd(r["operating_income"]), usd(r["net_income"]), num(r["eps_q"], 2)]
        for r in q("""SELECT * FROM (SELECT *, revenue / lag(revenue, 4) OVER (ORDER BY fiscal_year, fiscal_quarter) - 1 AS yoy FROM dwd.financial_quarterly WHERE company_id = ?)
            LEFT JOIN (SELECT fiscal_year, fiscal_quarter, arg_max(eps_q, known_at) AS eps_q FROM dws.dws_fundamental WHERE company_id = ? AND known_at <= ?::TIMESTAMP GROUP BY ALL) USING (fiscal_year, fiscal_quarter)
            WHERE first_known_at <= ?::TIMESTAMP ORDER BY fiscal_year DESC, fiscal_quarter DESC LIMIT 8""", company, company, v["known_at"], v["known_at"])][::-1]), "第四季 EPS 是估計值：全年減前三季。"]

    out += segments(q, company, v["known_at"])

    out += ["## 估值", table(["", "目前", "在自己十年中的位置"], [
        ["市值", usd(v["market_cap"]), ""], ["EV／營收", num(v["ev_sales"]), pct(v["ev_sales_pct_10y"])], ["本益比（近四季）", num(v["pe_ttm"]), ""],
        ["本益比（本業，稅後）", num(v["pe_core_ttm"]), pct(v["pe_core_pct_10y"])], ["EV／EBITA", num(v["ev_ebita"]), ""], ["股價淨值比", num(v["pb"]), pct(v["pb_pct_10y"])],
        ["自由現金流殖利率", pct(v["fcf_yield"]), pct(v["fcf_yield_pct_10y"])]]), "位置：0% 是十年最低，100% 是最高。"]

    peers = q("""SELECT c.company_id, v.ev_sales, v.pe_core_ttm, f.revenue_yoy_ttm, f.gross_margin_ttm, f.operating_margin_ttm, f.rd_expense_ttm / f.revenue_ttm AS rd, t.return_12m
        FROM dwd.dim_company c JOIN dws.dws_valuation_daily v ON v.company_id = c.company_id AND v.trade_date = ? JOIN dws.dws_fundamental f ON f.company_id = v.company_id AND f.known_at = v.known_at
        LEFT JOIN dws.dws_technical_daily t ON t.symbol = v.company_id AND t.trade_date = v.trade_date WHERE c.sic = ? ORDER BY f.revenue_yoy_ttm DESC NULLS LAST""", d, who[0]["sic"])
    if len(peers) > 1:
        out += [f"## 同業（SEC 產業代碼 {who[0]['sic']}，{len(peers)} 家）", table(["", "營收年增", "毛利率", "營業利益率", "研發佔比", "EV／營收", "本業本益比", "近一年股價"], [
            [f"**{p['company_id']}**" if p["company_id"] == company else p["company_id"], pct(p["revenue_yoy_ttm"], True), pct(p["gross_margin_ttm"]), pct(p["operating_margin_ttm"]), pct(p["rd"]),
             num(p["ev_sales"]), num(p["pe_core_ttm"]), pct(p["return_12m"], True)] for p in peers])]

    checks = q("SELECT * FROM ads.framework_check WHERE company_id = ? AND trade_date = ? ORDER BY rule_no", company, d)
    out.append("## 各流派")
    for s, name in SCHOOLS.items():
        rs = [c for c in checks if c["school"] == s]
        n = {k: sum(c["status"] == k for c in rs) for k in MARK}
        out.append(f"### {name}：通過 {n['pass']}、未通過 {n['fail']}、無法判斷 {n['no_data']}")
        if s == "lynch":
            out.append(f"分類：{CATEGORY[cat]}")
        out.append(table(["", "規則", "實際", "依據"], [[MARK[c["status"]], c["title"], c["why_no_data"] if c["value"] is None else pct(c["value"]) if (s, c["rule_id"]) in PERCENT else num(c["value"], 2).removesuffix(".00"),
                                                    {"book": "原著", "adapted": "依原著調整", "ours": "我們自訂"}[c["source"]]] for c in rs]))
    rev = q("""SELECT metric, fiscal_year, fiscal_quarter, revised_at::DATE AS at, reason, change_pct FROM dwd.fct_revision WHERE company_id = ? AND period_type IN ('Q', 'FY') AND revised_at <= ?::TIMESTAMP + INTERVAL 1 DAY
        AND reason IN ('restated', 'reclassified', 'unknown', 'sign_flip') AND abs(change_pct) > 0.02 AND metric IN ('revenue', 'gross_profit', 'operating_income', 'net_income', 'operating_cash_flow')
        ORDER BY revised_at DESC LIMIT 6""", company, d)
    out.append("## 最近改過的重要數字")
    out.append(table(["科目", "期間", "修改日", "原因", "幅度"], [[r["metric"], f"FY{r['fiscal_year']} Q{r['fiscal_quarter']}", r["at"], r["reason"], pct(r["change_pct"], True)] for r in rev]) if rev else "沒有超過 2% 的修改。")
    notes = q("SELECT check_name, metric, period, detail FROM dws.quality WHERE company_id = ? UNION ALL SELECT check_name, metric, period, detail FROM dwd.quality WHERE company_id = ? AND severity = 'warn'", company, company)
    if notes:
        out += ["## 資料提醒", *("- " + "　".join(str(x) for x in r.values() if x) for r in notes[:8])]
    return "\n\n".join(out).replace("|\n\n|", "|\n|")
