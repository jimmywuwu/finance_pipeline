"""ODS engine. For every target of a source:

  fetch ──► raw/<source>/...                             the exact payload, immutable (see raw.py)
        └─► manifest/fetch/...jsonl                      one line per attempt (also failures and "unchanged")
  parse ──► contract + continuity checks ──► difference to the target's previous accepted snapshot
        ├─► ods/<table>/parser=<v>/<run>-<n>.parquet     only the rows that were added (_op '+') or removed ('-')
        ├─► quarantine/<source>/<sha>.json               rejected snapshots (never reach ODS) + reasons
        ├─► state/<source>/<target>.json                 the last accepted snapshot and its place (_seq) in the chain
        └─► manifest/parse/...jsonl

A changed row is one '-' and one '+'. The catalog's `_latest` views and `_asof` macros put snapshots back together.

A commit covers several targets: files are written first and `state/_wal/<source>.json` says how to finish. A run that
dies in between is completed or undone by the next one, so a retried job never applies a difference twice.
Re-running is safe: a raw object already parsed by the current parser version is skipped. `reparse` rebuilds a source's
ODS from raw/ alone.
"""
from __future__ import annotations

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
from .raw import CorruptRaw, RawStore
from .sources import ContractError, Source, Target
from .sources.base import CheckResult
from .storage import Store

LINEAGE = {"_raw_sha256": "VARCHAR", "_target": "VARCHAR", "_parser_version": "VARCHAR", "_first_seen_at": "TIMESTAMP", "_run_id": "VARCHAR",
           "_seq": "BIGINT", "_op": "VARCHAR", "_row_id": "VARCHAR"}
COMMIT_ROWS = 200_000  # buffered rows that trigger a commit in the middle of a source (keeps memory bounded)
COMMIT_SNAPSHOTS = 100  # the same for parsed snapshots: a long first load that is cut off keeps what it has


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)


def _hash(row: dict) -> str:
    return hashlib.blake2b(json.dumps(row, default=str, sort_keys=True).encode(), digest_size=8).hexdigest()


def settle(rows: list[dict], noisy: dict[str, float], ref: dict[str, list]) -> tuple[list[dict], dict[str, list]]:
    """Replaces noisy values by the stored ones (`ref`) when they agree within the tolerance.

    Returns the rows and their ref. Comparing with the stored value, not with the last one seen, means noise can neither
    flip a row back and forth nor drift away unnoticed. settle() of a snapshot with its own ref gives the stored rows.
    """
    out, new_ref = [], {}
    for r in rows:
        k = _hash({c: v for c, v in r.items() if c not in noisy})
        old, now = ref.get(k), [r.get(c) for c in noisy]
        if old and all(a == b or (a is not None and b is not None and abs(a - b) <= tol * abs(a))
                       for a, b, tol in zip(old, now, noisy.values())):
            r = {**r, **dict(zip(noisy, old))}
            now = old
        new_ref.setdefault(k, now)
        out.append(r)
    return out, new_ref


def identify(rows: list[dict]) -> dict[str, dict]:
    """Row id -> row. The id is a hash of the whole row (repeats are numbered), so any changed value is a new id."""
    out, repeats = {}, {}
    for r in rows:
        h = _hash(r)
        n = repeats[h] = repeats.get(h, 0) + 1
        out[h if n == 1 else f"{h}-{n}"] = r
    return out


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
        self.replay = replay
        self.raw = RawStore(ctx.store)
        self.chain: dict[str, dict] = {}  # replay only: target -> {sha256, seq, summary, ids} as of the last snapshot
        self.rows: dict[str, list[dict]] = {}  # table -> rows waiting for the next commit
        self.puts: dict[str, dict] = {}  # state and done records that become true with that commit
        self.files = 0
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
        sha, now = hashlib.sha256(r.body).hexdigest(), utcnow()
        meta, created = self.raw.put(src.name, t.key, sha, r.body, t.ext,
                                     {"first_seen_at": now, "url": t.url, "run_id": self.ctx.run_id, "content_type": r.content_type})
        first_seen = meta["first_seen_at"]
        rec.update(outcome="new" if created else "unchanged", status=r.status, attempts=r.attempts, elapsed_ms=r.elapsed_ms,
                   bytes=len(r.body), content_type=r.content_type, sha256=sha, raw_key=meta.get("raw_key"),
                   stored_bytes=meta.get("stored_bytes") if created else 0, fetched_at=now, first_seen_at=first_seen)
        self.fetch_log.add(rec)
        return sha, r.body, first_seen, created

    # ---------- parse ----------
    def done_key(self, src: Source, sha: str) -> str:
        return f"ods/_done/{src.name}/parser={src.parser_version}/{sha}.json"

    def parse(self, src: Source, target: str, sha: str, body: bytes, first_seen: str, out: Outcome):
        done, state = self.done_key(src, sha), f"state/{src.name}/{target}.json"
        if done in self.puts or self.ctx.store.exists(done):
            # already in ODS for this parser version, unless it came in under another target with the very same bytes
            if self.replay or state in self.puts or self.ctx.store.exists(state):
                return
        rec = {"run_id": self.ctx.run_id, "source": src.name, "target": target, "sha256": sha, "parser_version": src.parser_version,
               "code_version": code_version(), "parsed_at": utcnow()}
        last = self.previous(src, target)
        prev = last["summary"] if last else None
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
        old = self.previous_ids(src, target, last)
        seq = last["seq"] + 1 if old is not None else 1
        lineage = {"_raw_sha256": sha, "_target": target, "_parser_version": src.parser_version,
                   "_first_seen_at": first_seen.replace("T", " ").rstrip("Z"), "_run_id": self.ctx.run_id, "_seq": seq}
        counts, ids, refs = {}, {}, {}
        old_refs = last.get("ref") or {} if old is not None else {}
        for table, rows in tables.items():
            if src.noisy:
                rows, refs[table] = settle(rows, src.noisy, old_refs.get(table, {}))
            new = identify(rows)
            before = (old or {}).get(table, set())
            added, removed = [i for i in new if i not in before], sorted(before - new.keys())
            buf = self.rows.setdefault(table, [])
            buf += [{**new[i], **lineage, "_op": "+", "_row_id": i} for i in added]
            buf += [{**lineage, "_op": "-", "_row_id": i} for i in removed]
            counts[table] = {"total": len(rows), "added": len(added), "removed": len(removed)}
            if self.replay:
                ids[table] = set(new)
        if self.replay:
            self.chain[target] = {"sha256": sha, "seq": seq, "summary": chk.state, "ids": ids, "ref": refs}
        self.puts[f"state/{src.name}/{target}.json"] = {
            "sha256": sha, "first_seen_at": first_seen, "run_id": self.ctx.run_id, "parser_version": src.parser_version,
            "seq": seq, "summary": chk.state, **({"ref": refs} if refs else {})}
        rec.update(outcome="ok", rows=counts)
        self.puts[self.done_key(src, sha)] = rec
        self.parse_log.add(rec)
        out.parsed += 1
        if sum(map(len, self.rows.values())) >= COMMIT_ROWS or len(self.puts) >= 2 * COMMIT_SNAPSHOTS:
            self.commit(src)

    def previous(self, src: Source, target: str) -> dict | None:
        if self.replay:
            return self.chain.get(target)
        key = f"state/{src.name}/{target}.json"
        return json.loads(self.ctx.store.get(key)) if self.ctx.store.exists(key) else None

    def previous_ids(self, src: Source, target: str, last: dict | None) -> dict[str, set] | None:
        """Row ids of the previous snapshot by table; None starts a new chain (first snapshot, or a new parser version)."""
        if last is None or "ids" in last:
            return last and last["ids"]
        if "seq" not in last or last["parser_version"] != src.parser_version:
            return None
        tables = src.parse(self.raw.get(src.name, last["sha256"]), target)
        if src.noisy:
            tables = {t: settle(rows, src.noisy, last["ref"].get(t, {}))[0] for t, rows in tables.items()}
        return {t: set(identify(rows)) for t, rows in tables.items()}

    # ---------- commit ----------
    def commit(self, src: Source):
        """Makes the buffered rows and their state visible together (see the module docstring)."""
        if not self.puts:
            return
        store, wal = self.ctx.store, f"state/_wal/{src.name}.json"
        tables = {t: rows for t, rows in self.rows.items() if rows}
        files = {t: f"ods/{t}/parser={src.parser_version}/{self.ctx.run_id}-{self.files:04d}.parquet" for t in tables}
        self.files += 1
        store.put(wal, json.dumps({"files": list(files.values()), "puts": self.puts}, default=str).encode(), overwrite=True)
        for t, rows in tables.items():
            with tempfile.TemporaryDirectory() as tmp:
                p = os.path.join(tmp, "part.parquet")
                write_parquet(p, {**src.tables[t], **LINEAGE}, rows)
                with open(p, "rb") as f:
                    store.put(files[t], f.read(), overwrite=True)
        self.recover(src)
        self.rows, self.puts = {}, {}

    def recover(self, src: Source):
        """Finishes the commit or wipe recorded in the write-ahead record, if there is one."""
        store, wal = self.ctx.store, f"state/_wal/{src.name}.json"
        if not store.exists(wal):
            return
        w = json.loads(store.get(wal))
        if "wipe" in w:
            for k in w["wipe"]:
                store.delete(k)
        elif all(store.exists(k) for k in w["files"]):
            for k, v in w["puts"].items():
                store.put(k, json.dumps(v).encode(), overwrite=True)
        else:  # died while writing the files: none of it counts, the snapshots are parsed again
            for k in w["files"]:
                store.delete(k)
        store.delete(wal)

    def wipe(self, src: Source):
        """Removes the source's ODS rows of the current parser version and its chain state. raw/ is never touched."""
        store = self.ctx.store
        keys = [k for t in src.tables for k in store.list(f"ods/{t}/parser={src.parser_version}/")]
        keys += store.list(f"ods/_done/{src.name}/parser={src.parser_version}/") + store.list(f"state/{src.name}/")
        store.put(f"state/_wal/{src.name}.json", json.dumps({"wipe": keys}).encode(), overwrite=True)
        self.recover(src)

    # ---------- entry points ----------
    def ingest(self, src: Source, only: set[str] | None = None) -> Outcome:
        out = Outcome()
        self.recover(src)
        queue = [t for t in src.targets(self.ctx) if not only or t.key in only]
        seen = set()
        try:
            self._ingest(src, queue, seen, out)
        finally:  # also on SIGTERM: what was parsed so far is worth keeping
            self.commit(src)
        return out

    def _ingest(self, src: Source, queue: list[Target], seen: set[str], out: Outcome):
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

    def reparse(self, src: Source) -> Outcome:
        """Rebuild the source's ODS for its current parser version from raw/ only (no network)."""
        out = Outcome()
        self.recover(src)
        metas = [json.loads(self.ctx.store.get(k)) for k in self.ctx.store.list(f"raw/{src.name}/") if k.endswith(".meta.json")]
        if not metas:
            return out  # nothing to rebuild from: leave what is there
        self.wipe(src)
        for m in sorted(metas, key=lambda m: m["first_seen_at"]):
            try:
                body = self.raw.get(src.name, m["sha256"])
            except CorruptRaw as e:
                out.quarantined += 1
                self.parse_log.add({"run_id": self.ctx.run_id, "source": src.name, "sha256": m["sha256"], "outcome": "corrupt_raw", "errors": [str(e)]})
                continue
            self.parse(src, m["target"], m["sha256"], body, m["first_seen_at"], out)
        self.commit(src)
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
            except (ContractError, CorruptRaw) as e:  # e.g. a dependency (ticker map) is missing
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
