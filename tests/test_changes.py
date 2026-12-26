"""Only differences are stored: every snapshot must still come back exactly, whatever happens in between."""
import json
import random

import pytest

from fp.catalog import build
from fp.config import Config
from fp.ods import Context, Engine
from fp.raw import CorruptRaw, RawStore
from fp.storage import LocalStore
from test_ods import FakeHttp, OneSeries, OneSymbol, files, fred_payload, ingest, lake, yahoo_payload  # noqa: F401

COLS = "obs_date::VARCHAR, raw_value"


def snapshots(n=12, seed=7):
    """A series that grows, gets revised, and sometimes loses an observation."""
    rnd, cur, out = random.Random(seed), {f"2024-01-{d:02d}": "1.0" for d in range(1, 11)}, []
    for i in range(n):
        cur[f"2024-02-{i + 1:02d}"] = str(rnd.randint(1, 9))
        cur[rnd.choice(sorted(cur))] = str(rnd.randint(10, 99))
        if i % 3 == 2:
            del cur[rnd.choice(sorted(cur)[1:-1])]
        out.append(sorted(cur.items()))
    return out


def latest(lake, view="ods.fred_observation_latest"):
    con, _ = build(lake)
    return con.sql(f"SELECT {COLS} FROM {view} ORDER BY 1").fetchall()


def test_every_snapshot_is_reproduced(lake):  # noqa: F811
    snaps, seen = snapshots(), []
    for i, s in enumerate(snaps):
        o = ingest(lake, {"DGS10": fred_payload(s, asof=f"2024-03-{i + 1:02d}")}, OneSeries(), f"r{i:02d}")
        assert o.parsed == 1 and latest(lake) == s
        log = [json.loads(x) for k in files(lake, "manifest/fetch/") for x in lake.get(k).decode().splitlines()]
        seen.append(max(r["first_seen_at"] for r in log))
    for s, ts in zip(snaps, seen):
        assert latest(lake, f"ods.fred_observation_asof('{ts[:-1]}')") == s
    con, _ = build(lake)
    stored = con.sql("SELECT count(*) FROM ods.fred_observation").fetchone()[0]
    assert stored < sum(map(len, snaps)) / 3
    before = con.sql("SELECT * EXCLUDE (_run_id) FROM ods.fred_observation ORDER BY ALL").fetchall()
    eng = Engine(Context(Config("", None, None, "k"), lake, "z"), replay=True)
    eng.reparse(OneSeries())
    assert build(lake)[0].sql("SELECT * EXCLUDE (_run_id) FROM ods.fred_observation ORDER BY ALL").fetchall() == before


def test_unchanged_rows_write_nothing(lake):  # noqa: F811
    s = [("2024-01-02", "1"), ("2024-01-03", "2")]
    ingest(lake, {"DGS10": fred_payload(s)}, OneSeries(), "r1")
    ingest(lake, {"DGS10": fred_payload(s, asof="2024-02-01")}, OneSeries(), "r2")  # new payload, same observations
    assert len(files(lake, "ods/fred_observation/")) == 1 and latest(lake) == s


class Crash(BaseException):
    pass


class CrashingStore(LocalStore):
    """Dies instead of performing write number `at`."""
    at, n = None, 0

    def _tick(self):
        self.n += 1
        if self.n == self.at:
            raise Crash

    def put(self, *a, **k):
        self._tick()
        return super().put(*a, **k)

    def delete(self, key):
        self._tick()
        super().delete(key)


@pytest.mark.parametrize("mode", ["ingest", "reparse"])
def test_crash_at_any_write_recovers(tmp_path, mode):
    a, b, c = snapshots(3)
    pay = [fred_payload(s, asof=f"2024-03-0{i + 1}") for i, s in enumerate((a, b, c))]
    at = 0
    while True:
        at += 1
        root = str(tmp_path / f"lake{at}")
        good = LocalStore(root)
        ingest(good, {"DGS10": pay[0]}, OneSeries(), "r1")
        bad = CrashingStore(root)
        bad.at = at
        try:
            if mode == "ingest":
                ingest(bad, {"DGS10": pay[1]}, OneSeries(), "r2")
            else:
                Engine(Context(Config("", None, None, "k"), bad, "r2"), replay=True).reparse(OneSeries())
        except Crash:
            pass
        else:
            break
        if at % 2:  # the next run may see yet another payload, or the same one again
            ingest(good, {"DGS10": pay[2]}, OneSeries(), "r3")
            assert latest(good) == c, at
        else:
            ingest(good, {"DGS10": pay[1]}, OneSeries(), "r3")
            assert latest(good) == b, at
        assert not files(good, "state/_wal/")
    assert at > 5


def test_raw_is_byte_exact_and_small(lake):  # noqa: F811
    rnd = random.Random(1)
    px = [round(rnd.uniform(10, 90), 4) for _ in range(3000)]
    bodies = [yahoo_payload("MRVL", px[:2900 + i]) for i in range(5)]
    for i, b in enumerate(bodies):
        ingest(lake, {"MRVL": b}, OneSymbol(), f"r{i}")
    raw = RawStore(lake)
    metas = sorted((json.loads(lake.get(k)) for k in files(lake, "raw/") if k.endswith(".meta.json")), key=lambda m: m["first_seen_at"])
    assert [raw.get("yahoo_prices", m["sha256"]) for m in metas] == bodies
    assert metas[0]["base_sha256"] is None and all(m["base_sha256"] == metas[0]["sha256"] for m in metas[1:])
    assert all(m["stored_bytes"] < metas[0]["stored_bytes"] / 20 for m in metas[1:])
    p = lake.root / metas[0]["raw_key"]
    p.write_bytes(p.read_bytes()[:-9])
    with pytest.raises(CorruptRaw):
        raw.get("yahoo_prices", metas[2]["sha256"])


def test_noise_in_adj_close_is_not_a_change(lake):  # noqa: F811
    def pay(adj, n):
        d = json.loads(yahoo_payload("MRVL", [10.0] * n))
        d["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"] = [adj] * n
        return json.dumps(d).encode()

    counts = []
    for i, (adj, n) in enumerate([(9.123456, 30), (9.1234561, 31), (9.05, 31)]):
        ingest(lake, {"MRVL": pay(adj, n)}, OneSymbol(), f"r{i}")
        con, _ = build(lake)
        counts.append(con.sql(f"SELECT count(*) FILTER (_op = '+'), count(*) FILTER (_op = '-') FROM ods.price_bar WHERE _run_id = 'r{i}'").fetchone())
        assert con.sql("SELECT count(*), count(DISTINCT trade_date) FROM ods.price_bar_latest").fetchone() == (n, n)
    assert counts == [(30, 0), (1, 0), (31, 31)]


def test_noise_never_flips_a_row_whatever_the_value(lake):  # noqa: F811
    """Rounding would: some values always sit next to a rounding boundary."""
    rnd = random.Random(5)
    true = [round(rnd.uniform(1, 200), 4) for _ in range(2000)]

    def pay(scale=1.0):
        d = json.loads(yahoo_payload("MRVL", [10.0] * len(true)))
        d["chart"]["result"][0]["indicators"]["adjclose"][0]["adjclose"] = [v * scale * (1 + rnd.uniform(-2.5e-6, 2.5e-6)) for v in true]
        return json.dumps(d).encode()

    for i in range(5):
        ingest(lake, {"MRVL": pay()}, OneSymbol(), f"r{i}")
    assert len(files(lake, "ods/price_bar/")) == 1
    ingest(lake, {"MRVL": pay(0.999)}, OneSymbol(), "r5")  # a dividend: every row moves, once
    ingest(lake, {"MRVL": pay(0.999)}, OneSymbol(), "r6")
    con, _ = build(lake)
    q = "SELECT _run_id, count(*) FILTER (_op='+'), count(*) FILTER (_op='-') FROM ods.price_bar GROUP BY 1 ORDER BY 1"
    assert con.sql(q).fetchall() == [("r0", 2000, 0), ("r5", 2000, 2000)]
    assert con.sql("SELECT count(*), count(DISTINCT trade_date) FROM ods.price_bar_latest").fetchone() == (2000, 2000)
    before = con.sql("SELECT * EXCLUDE (_run_id) FROM ods.price_bar ORDER BY ALL").fetchall()
    Engine(Context(Config("", None, None, "k"), lake, "z"), replay=True).reparse(OneSymbol())
    assert build(lake)[0].sql("SELECT * EXCLUDE (_run_id) FROM ods.price_bar ORDER BY ALL").fetchall() == before
