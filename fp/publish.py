"""Publishing of computed layers (dwd, dws): a complete set of tables, then one pointer.

  <layer>/build=<run>/<table>.parquet
  <layer>/_current.json                 which build is live; written last, so readers never see half a build
  <layer>/_failed.json                  why the newest attempt was not published

The two newest builds are kept.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections import Counter

from .ods import code_version, new_run_id, utcnow, write_parquet
from .storage import Store


def current(store: Store, layer: str) -> dict | None:
    key = f"{layer}/_current.json"
    return json.loads(store.get(key)) if store.exists(key) else None


def run(store: Store, layer: str, schema: dict, make, dry_run: bool = False, run_id: str | None = None) -> dict:
    """`make()` returns {table: rows}, with check results in the table `quality`. Any row of severity 'error' stops the publication."""
    run_id = run_id or new_run_id()
    out = {"run_id": run_id, "started_at": utcnow(), "code_version": code_version(), "mode": layer, "status": "failed", "sources": {layer: {"error": "aborted"}}}
    try:
        tables = make()
        prev = current(store, layer)
        # the same code on more data must not give fewer rows; new rules may, within reason
        keep = 0.95 if prev and prev.get("code_version") == code_version() else 0.8
        for name, n in (prev or {}).get("rows", {}).items():
            if name != "quality" and len(tables.get(name, ())) < keep * n:
                tables["quality"].append({"check_name": "table_shrank", "severity": "error", "detail": f"{name}: {n} -> {len(tables.get(name, ()))} rows"})
        rows = {k: len(v) for k, v in tables.items()}
        errors = [f"{q['check_name']} {q.get('company_id') or ''} {q.get('metric') or ''} {q['detail']}".replace("  ", " ") for q in tables["quality"] if q["severity"] == "error"]
        out.update(rows=rows, checks={f"{s}:{n}": c for (s, n), c in sorted(Counter((q["severity"], q["check_name"]) for q in tables["quality"]).items())})
        out["sources"] = {layer: {"ok": not errors, **({"errors": errors} if errors else {})}}
        out["status"] = "failed" if errors else "succeeded"
        if not dry_run and not errors:
            publish(store, layer, schema, run_id, tables, {"build": run_id, "code_version": code_version(), "built_at": utcnow(), "rows": rows, "previous": prev and prev["build"]})
        elif errors and not dry_run:
            store.put(f"{layer}/_failed.json", json.dumps(out, indent=1).encode(), overwrite=True)
        out["tables"] = tables
    finally:
        out["finished_at"] = utcnow()
        if not dry_run:
            store.put(f"runs/{run_id}.json", json.dumps({k: v for k, v in out.items() if k != "tables"}, indent=1).encode())
    return out


def publish(store: Store, layer: str, schema: dict, run_id: str, tables: dict[str, list[dict]], pointer: dict):
    for name, rows in tables.items():
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "t.parquet")
            write_parquet(p, schema[name], rows)
            with open(p, "rb") as f:
                store.put(f"{layer}/build={run_id}/{name}.parquet", f.read(), overwrite=True)
    store.put(f"{layer}/_current.json", json.dumps(pointer, indent=1).encode(), overwrite=True)
    keep = {f"{layer}/build={b}/" for b in (run_id, pointer["previous"]) if b}
    for k in store.list(f"{layer}/"):
        if k.startswith(f"{layer}/build=") and k[:k.index("/", len(layer) + 1) + 1] not in keep:
            store.delete(k)
