from .base import ContractError, Source, Target  # noqa: F401


def registry():
    from .fred import Fred
    from .sec_companyfacts import SecCompanyFacts
    from .sec_filing_text import SecFilingText
    from .sec_segments import SecSegments
    from .sec_submissions import SecSubmissions
    from .sec_tickers import SecTickers
    from .yahoo_prices import YahooPrices

    # order matters: SEC sources resolve CIKs from the ticker map ingested first
    return {s.name: s for s in (SecTickers(), SecSubmissions(), SecCompanyFacts(), SecSegments(), YahooPrices(), Fred(), SecFilingText())}
