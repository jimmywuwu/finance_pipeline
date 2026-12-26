from ..universe import ISSUER_TICKERS, PREDECESSORS
from .base import ContractError

SEC_NEEDS = {"sec_user_agent": "SEC_USER_AGENT is not set (SEC requires a contact in the User-Agent)"}


def universe_ciks(ctx) -> list[int]:
    """CIKs to ingest: the current registrant of every universe ticker plus the listed predecessors,
    resolved from the latest accepted SEC ticker map (its snapshot hash is recorded with the run)."""
    st = ctx.state("sec_tickers", "company_tickers")
    if not st:
        raise ContractError("no accepted SEC ticker map yet: ingest sec_tickers first")
    ciks = {c for old in PREDECESSORS.values() for c in old}
    for t in ISSUER_TICKERS:
        cik = st["universe"].get(t)
        if cik:
            ciks.add(int(cik))
    return sorted(ciks)
