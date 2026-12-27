"""Which category of which company may be compared with which: a judgement, so it lives here and not in the facts."""
from __future__ import annotations

# (company, axis, category key) -> (theme, how well it fits, why)
#   same     the company reports this market itself
#   broader  the category also holds other things: its level and growth are not data-centre numbers
COMPARE = {
    ("MRVL", "product", "datacenter"): ("data_center", "same", "公司自己公布的資料中心營收"),
    ("NVDA", "product", "datacenter"): ("data_center", "same", "公司自己公布的資料中心營收，含整機與網路設備"),
    ("AVGO", "segment", "semiconductorsolutions"): ("data_center", "broader", "半導體整體，含手機、寬頻等；AI 營收只在新聞稿，沒有結構化資料"),
}
THEMES = {"data_center": "資料中心"}


def views(con) -> list[str]:
    """Computed on read, for any point in time; dws.* is what was measured, ads.* adds the mapping above."""
    con.execute("CREATE SCHEMA IF NOT EXISTS dws; CREATE SCHEMA IF NOT EXISTS ads")
    # older_basis: the categories of that year were changed afterwards, so growth has no meaning; mixed_basis: the number itself has none
    # superseded: the company has since split the same quarter differently. Add up only level = 'top' AND NOT superseded
    con.execute("""CREATE OR REPLACE MACRO dws.segment_quarterly_asof(ts) AS TABLE
        WITH s AS (SELECT * FROM dwd.fct_segment_revenue WHERE period_type = 'Q' AND known_at <= ts::TIMESTAMP
                QUALIFY row_number() OVER (PARTITION BY company_id, axis, category, fiscal_year, fiscal_quarter ORDER BY version DESC) = 1),
            r AS (SELECT company_id, fiscal_year, fiscal_quarter, value FROM dwd.fct_financial WHERE metric = 'revenue' AND period_type = 'Q' AND known_at <= ts::TIMESTAMP
                QUALIFY row_number() OVER (PARTITION BY company_id, fiscal_year, fiscal_quarter ORDER BY version DESC) = 1)
        SELECT s.company_id, s.axis, s.category, s.label, s.level, s.parent, s.fiscal_year, s.fiscal_quarter, s.period_end, s.calendar_year, s.calendar_quarter, CASE WHEN s.quality <> 'mixed_basis' THEN s.value END AS revenue,
            CASE WHEN y.value > 0 AND s.quality = 'ok' AND y.quality = 'ok' THEN s.value / y.value - 1 END AS yoy, CASE WHEN s.quality <> 'mixed_basis' THEN s.value / nullif(r.value, 0) END AS share_of_revenue,
            s.source, s.quality, s.version > 1 AS changed_later, coalesce(s.superseded_at <= ts::TIMESTAMP, false) AS superseded, s.known_at
        FROM s LEFT JOIN s y ON y.company_id = s.company_id AND y.axis = s.axis AND y.category = s.category AND y.fiscal_year = s.fiscal_year - 1 AND y.fiscal_quarter = s.fiscal_quarter
        LEFT JOIN r ON r.company_id = s.company_id AND r.fiscal_year = s.fiscal_year AND r.fiscal_quarter = s.fiscal_quarter""")
    con.execute("CREATE OR REPLACE VIEW dws.segment_quarterly AS SELECT * FROM dws.segment_quarterly_asof(TIMESTAMP '9999-01-01')")
    q = lambda x: "'" + x.replace("'", "''") + "'"  # noqa: E731
    con.execute("CREATE OR REPLACE VIEW ads.segment_theme AS SELECT * FROM (VALUES " + ", ".join(f"({', '.join(map(q, (*k, *v)))})" for k, v in COMPARE.items())
                + ") AS x(company_id, axis, category, theme, fit, note)")
    con.execute("""CREATE OR REPLACE MACRO ads.segment_compare_asof(ts) AS TABLE SELECT t.theme, t.fit, t.note, s.* FROM ads.segment_theme t
        JOIN dws.segment_quarterly_asof(ts) s USING (company_id, axis, category)""")
    con.execute("CREATE OR REPLACE VIEW ads.segment_compare AS SELECT * FROM ads.segment_compare_asof(TIMESTAMP '9999-01-01')")
    return ["dws.segment_quarterly", "dws.segment_quarterly_asof(ts)", "ads.segment_theme", "ads.segment_compare", "ads.segment_compare_asof(ts)"]
