"""A source knows how to address its targets, check the raw bytes against a contract, and parse them.

Parsing must be a pure function of (bytes, target): the same raw object always yields the same rows,
so any ODS table can be rebuilt from raw/ at any time.
"""
from __future__ import annotations

from dataclasses import dataclass, field


class ContractError(Exception):
    """The raw payload does not look like what this source promises; it is quarantined, never parsed."""


@dataclass(frozen=True)
class Target:
    key: str  # stable logical id within the source: a CIK, a ticker, a series id
    url: str
    ext: str = "json"
    headers: dict = field(default_factory=dict, hash=False, compare=False)
    # credentials the API only accepts in the query string; sent, but never part of `url`, which is logged and stored
    secret_query: dict = field(default_factory=dict, hash=False, compare=False, repr=False)


@dataclass
class CheckResult:
    errors: list[str] = field(default_factory=list)  # any error quarantines the snapshot
    warnings: list[str] = field(default_factory=list)
    state: dict = field(default_factory=dict)  # summary kept for the next snapshot's continuity check


class Source:
    name: str
    parser_version: str
    # table -> ordered {column: duckdb type}; lineage columns are added by the engine
    tables: dict[str, dict[str, str]]
    # float columns the provider recomputes with noise in the last digits -> relative difference that is not a change
    noisy: dict[str, float] = {}
    needs: dict[str, str] = {}  # Config field that must be set to fetch -> message when it is not

    def targets(self, ctx) -> list[Target]:
        raise NotImplementedError

    def expand(self, target: Target, body: bytes) -> list[Target]:
        """Follow-up targets discovered in a payload (e.g. older SEC filing pages)."""
        return []

    def parse(self, body: bytes, target_key: str) -> dict[str, list[dict]]:
        raise NotImplementedError

    def check(self, tables: dict[str, list[dict]], target_key: str, prev: dict | None) -> CheckResult:
        """Continuity against the previous accepted snapshot of the same target."""
        return CheckResult()


def require(cond: bool, msg: str):
    if not cond:
        raise ContractError(msg)
