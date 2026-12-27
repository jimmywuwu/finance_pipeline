import json

from ..universe import ISSUER_TICKERS, PREDECESSORS
from .base import ContractError

SEC_NEEDS = {"sec_user_agent": "SEC_USER_AGENT is not set (SEC requires a contact in the User-Agent)"}


def universe_ciks(ctx, tickers=ISSUER_TICKERS) -> list[int]:
    """CIKs to ingest: the current registrant of every ticker plus the listed predecessors.

    Read from the latest accepted SEC ticker map itself, not from its state summary: that one is only written when the map
    changes, so a ticker added to the universe today would be missing from it."""
    from ..raw import RawStore
    from .sec_tickers import SecTickers
    key = "state/sec_tickers/company_tickers.json"
    if not ctx.store.exists(key):
        raise ContractError("no accepted SEC ticker map yet: ingest sec_tickers first")
    body = RawStore(ctx.store).get("sec_tickers", json.loads(ctx.store.get(key))["sha256"])
    by = {r["ticker"]: r["cik"] for r in SecTickers().parse(body, "company_tickers")["sec_ticker"]}
    missing = [t for t in tickers if t not in by]
    if missing:
        raise ContractError(f"not in the SEC ticker map: {missing}")
    return sorted({int(by[t]) for t in tickers} | {c for t, old in PREDECESSORS.items() if t in tickers for c in old})
