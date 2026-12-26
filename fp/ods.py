"""ODS engine. For every target of a source:

  fetch ──► raw/<source>/<sha[:2]>/<sha>.<ext>.gz        immutable, content-addressed, never overwritten
        ├─► raw/<source>/<sha[:2]>/<sha>.meta.json       immutable: when/where this exact content was first seen
        └─► manifest/fetch/...jsonl                      one line per attempt (also failures and "unchanged")
  parse ──► contract + continuity checks
        ├─► ods/<table>/parser=<v>/<sha>.parquet         rows carry raw hash, target, parser version, first-seen time
        ├─► quarantine/<source>/<sha>.json               rejected snapshots (never reach ODS) + reasons
        ├─► state/<source>/<target>.json                 pointer to the last accepted snapshot (for the next check)
        └─► manifest/parse/...jsonl

Re-running is safe: a raw object already parsed by the current parser version is skipped, so a retried
job converges to the same files. `reparse` rebuilds ODS for a new parser version from raw/ alone.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import secrets
import tempfile
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone

import duckdb

from . import __version__
from .config import Config, platform_context
from .http import Http, HttpError
from .sources import ContractError, Source, Target
from .sources.base import CheckResult
from .storage import Store

LINEAGE = {"_raw_sha256": "VARCHAR", "_target": "VARCHAR", "_parser_version": "VARCHAR", "_first_seen_at": "TIMESTAMP", "_run_id": "VARCHAR"}


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)


def raw_key(source: str, sha: str, ext: str) -> str:
    return f"raw/{source}/{sha[:2]}/{sha}.{ext}.gz"


def meta_key(source: str, sha: str) -> str:
    return f"raw/{source}/{sha[:2]}/{sha}.meta.json"


def code_version() -> str:
    try:
        from ._build import BUILD  # written by `make artifact`
        return f"{__version__}+{BUILD}"
    except ImportError:
        return f"{__version__}+dev"


class Log:
    """Append-only JSONL manifest written in parts, so a crash loses at most the unflushed tail."""

    def __init__(self, store: Store, prefix: str, run_id: str, every: int = 25):
        self.store, self.prefix, self.run_id, self.every = store, prefix, run_id, every
        self.buf, self.part = [], 0

    def add(self, rec: dict):
        self.buf.append(rec)
        if len(self.buf) >= self.every:
            self.flush()

    def flush(self):
        if not self.buf:
            return
        day = self.run_id[:8]
        key = f"{self.prefix}/date={day[:4]}-{day[4:6]}-{day[6:]}/{self.run_id}-{self.part:04d}.jsonl"
        self.store.put(key, ("\n".join(json.dumps(r, default=str, sort_keys=True) for r in self.buf) + "\n").encode())
        self.buf, self.part = [], self.part + 1


@dataclass
class Context:
    cfg: Config
    store: Store
    run_id: str
    http: Http = field(default_factory=Http)

    def state(self, source: str, target: str) -> dict | None:
        key = f"state/{source}/{target}.json"
        return json.loads(self.store.get(key))["summary"] if self.store.exists(key) else None


def write_parquet(path: str, columns: dict[str, str], rows: list[dict]):
    """Rows -> Parquet with an explicit schema (no type inference, so a payload cannot change the table's types)."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "rows.jsonl")
        with open(src, "w") as f:
            for r in rows:
                f.write(json.dumps(r, default=str) + "\n")
        con = duckdb.connect()
        cols = "{" + ", ".join(f"'{c}': '{t}'" for c, t in columns.items()) + "}"
        con.execute(f"COPY (SELECT {', '.join(columns)} FROM read_json('{src}', format='newline_delimited', columns={cols})) "
                    f"TO '{path}' (FORMAT parquet, COMPRESSION zstd)")
        con.close()


@dataclass
class Outcome:
    fetched: int = 0
    new: int = 0
    unchanged: int = 0
    fetch_errors: int = 0
    parsed: int = 0
    quarantined: int = 0
    warnings: int = 0

    def failed(self) -> bool:
        return self.fetch_errors > 0 or self.quarantined > 0


class Engine:
    def __init__(self, ctx: Context, replay: bool = False):
        self.ctx = ctx
        # replay (reparse) rebuilds the continuity chain in memory from the oldest snapshot instead of
        # comparing old snapshots with today's state
        self.replay, self.replay_state = replay, {}
        self.fetch_log = Log(ctx.store, "manifest/fetch", ctx.run_id)
        self.parse_log = Log(ctx.store, "manifest/parse", ctx.run_id)

    # ---------- fetch ----------
    def fetch(self, src: Source, t: Target) -> tuple[str, bytes, str, bool] | None:
        rec = {"run_id": self.ctx.run_id, "source": src.name, "target": t.key, "url": t.url, "requested_at": utcnow(), "code_version": code_version()}
        try:
            r = self.ctx.http.get(t.url, t.headers, t.secret_query)
        except HttpError as e:
            rec.update(outcome="error", status=e.status, attempts=e.attempts, error=str(e))
            self.fetch_log.add(rec)
            return None
        sha = hashlib.sha256(r.body).hexdigest()
        key = raw_key(src.name, sha, t.ext)
        created = self.ctx.store.put(key, gzip.compress(r.body, mtime=0))
        now = utcnow()
        mk = meta_key(src.name, sha)
        if not self.ctx.store.exists(mk):  # also heals a crash between the two writes
            meta = {"source": src.name, "sha256": sha, "first_seen_at": now, "target": t.key, "url": t.url, "ext": t.ext,
                    "run_id": self.ctx.run_id, "bytes": len(r.body), "content_type": r.content_type}
            self.ctx.store.put(mk, json.dumps(meta).encode())
        first_seen = json.loads(self.ctx.store.get(mk))["first_seen_at"]
        rec.update(outcome="new" if created else "unchanged", status=r.status, attempts=r.attempts, elapsed_ms=r.elapsed_ms,
                   bytes=len(r.body), content_type=r.content_type, sha256=sha, raw_key=key, fetched_at=now, first_seen_at=first_seen)
        self.fetch_log.add(rec)
        return sha, r.body, first_seen, created

    # ---------- parse ----------
    def done_key(self, src: Source, sha: str) -> str:
        return f"ods/_done/{src.name}/parser={src.parser_version}/{sha}.json"

    def parse(self, src: Source, target: str, sha: str, body: bytes, first_seen: str, out: Outcome):
        if self.ctx.store.exists(self.done_key(src, sha)):
            return  # this exact snapshot is already in ODS for this parser version
        rec = {"run_id": self.ctx.run_id, "source": src.name, "target": target, "sha256": sha, "parser_version": src.parser_version,
               "code_version": code_version(), "parsed_at": utcnow()}
        prev = self.replay_state.get(target) if self.replay else self.ctx.state(src.name, target)
        try:
            tables = src.parse(body, target)
            chk = src.check(tables, target, prev)
        except ContractError as e:
            tables, chk = None, CheckResult(errors=[f"contract: {e}"])  # contract failures can never be released
        except Exception as e:  # a parser bug must not let a snapshot through silently
            tables, chk = None, CheckResult(errors=[f"parser crashed: {e!r}", traceback.format_exc(limit=3)])
        acc_key = f"quarantine/{src.name}/{sha}.accepted.json"
        if chk.errors and tables is not None and self.ctx.store.exists(acc_key):
            # a person reviewed this snapshot and released it; the release is kept with the reason
            acc = json.loads(self.ctx.store.get(acc_key))
            chk.warnings += [f"released from quarantine by {acc['by']}: {acc['reason']}", *chk.errors]
            chk.errors = []
            rec["released"] = acc
        rec["warnings"] = chk.warnings
        out.warnings += len(chk.warnings)
        if chk.errors:
            q = {**rec, "errors": chk.errors, "raw_key": None, "previous_state": prev}
            self.ctx.store.put(f"quarantine/{src.name}/{sha}.json", json.dumps(q, indent=1, default=str).encode(), overwrite=True)
            rec.update(outcome="quarantined", errors=chk.errors)
            self.parse_log.add(rec)
            out.quarantined += 1
            return
        counts = {}
        for table, rows in tables.items():
            counts[table] = len(rows)
            if not rows:
                continue
            lineage = {"_raw_sha256": sha, "_target": target, "_parser_version": src.parser_version,
                       "_first_seen_at": first_seen.replace("T", " ").rstrip("Z"), "_run_id": self.ctx.run_id}
            with tempfile.TemporaryDirectory() as tmp:
                p = os.path.join(tmp, "part.parquet")
                write_parquet(p, {**src.tables[table], **LINEAGE}, [{**r, **lineage} for r in rows])
                with open(p, "rb") as f:
                    self.ctx.store.put(f"ods/{table}/parser={src.parser_version}/{sha}.parquet", f.read(), overwrite=True)
        state = {"sha256": sha, "first_seen_at": first_seen, "run_id": self.ctx.run_id, "summary": chk.state}
        if self.replay:
            self.replay_state[target] = chk.state
        self.ctx.store.put(f"state/{src.name}/{target}.json", json.dumps(state, default=str).encode(), overwrite=True)
        # the marker is written last: it is what makes a snapshot count as ingested
        self.ctx.store.put(self.done_key(src, sha), json.dumps({**rec, "rows": counts}).encode(), overwrite=True)
        rec.update(outcome="ok", rows=counts)
        self.parse_log.add(rec)
        out.parsed += 1

    # ---------- entry points ----------
    def ingest(self, src: Source, only: set[str] | None = None) -> Outcome:
        out = Outcome()
        queue = [t for t in src.targets(self.ctx) if not only or t.key in only]
        seen = set()
        while queue:
            t = queue.pop(0)
            if t.key in seen:
                continue
            seen.add(t.key)
            got = self.fetch(src, t)
            out.fetched += 1
            if got is None:
                out.fetch_errors += 1
                continue
            sha, body, first_seen, created = got
            out.new += created
            out.unchanged += not created
            self.parse(src, t.key, sha, body, first_seen, out)
            queue += src.expand(t, body)
        return out

    def reparse(self, src: Source) -> Outcome:
        """Rebuild ODS for the source's current parser version from raw/ only (no network)."""
        out = Outcome()
        metas = [json.loads(self.ctx.store.get(k)) for k in self.ctx.store.list(f"raw/{src.name}/") if k.endswith(".meta.json")]
        for m in sorted(metas, key=lambda m: m["first_seen_at"]):
            body = gzip.decompress(self.ctx.store.get(raw_key(src.name, m["sha256"], m["ext"])))
            if hashlib.sha256(body).hexdigest() != m["sha256"]:
                out.quarantined += 1
                self.parse_log.add({"run_id": self.ctx.run_id, "source": src.name, "sha256": m["sha256"], "outcome": "corrupt_raw"})
                continue
            self.parse(src, m["target"], m["sha256"], body, m["first_seen_at"], out)
        return out

    def close(self):
        self.fetch_log.flush()
        self.parse_log.flush()


def run(cfg: Config, store: Store, sources: list[Source], only: set[str] | None = None, run_id: str | None = None,
        replay: bool = False) -> dict:
    ctx = Context(cfg, store, run_id or new_run_id())
    eng = Engine(ctx, replay=replay)
    summary = {"run_id": ctx.run_id, "started_at": utcnow(), "code_version": code_version(), "platform": platform_context(),
               "sources": {}, "status": "running"}
    try:
        for src in sources:
            missing = [msg for f, msg in src.needs.items() if not getattr(cfg, f)]
            if missing and not replay:
                summary["sources"][src.name] = {"error": "; ".join(missing)}
                continue
            try:
                o = eng.reparse(src) if replay else eng.ingest(src, only)
                summary["sources"][src.name] = o.__dict__ | {"ok": not o.failed()}
            except ContractError as e:  # e.g. a dependency (ticker map) is missing
                summary["sources"][src.name] = {"error": str(e)}
            except BaseException as e:  # crash or SIGTERM: the run record must not read "succeeded"
                summary["sources"][src.name] = {"error": f"aborted: {e!r}"}
                raise
            finally:
                eng.close()
    finally:
        eng.close()
        bad = [n for n, s in summary["sources"].items() if "error" in s or not s.get("ok")]
        summary.update(finished_at=utcnow(), status="failed" if bad else "succeeded", failed_sources=bad, mode="reparse" if replay else "ingest")
        store.put(f"runs/{ctx.run_id}.json", json.dumps(summary, indent=1).encode())
    return summary
