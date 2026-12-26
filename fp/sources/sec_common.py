from ..universe import FOCUS, ISSUER_TICKERS
from .base import ContractError


def universe_ciks(ctx) -> list[int]:
    """CIKs to ingest: Marvell's two registrants plus the current registrant of every other universe ticker,
    resolved from the latest accepted SEC ticker map (its snapshot hash is recorded with the run)."""
    st = ctx.state("sec_tickers", "company_tickers")
    if not st:
        raise ContractError("no accepted SEC ticker map yet: ingest sec_tickers first")
    ciks = set(FOCUS["ciks"])
    for t in ISSUER_TICKERS:
        cik = st["universe"].get(t)
        if cik:
            ciks.add(int(cik))
    return sorted(ciks)
