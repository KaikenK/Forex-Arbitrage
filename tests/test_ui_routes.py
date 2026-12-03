"""Display-only /ui routes for the retail dashboard."""
import copy
import json
import time
from collections import deque

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.server import ui_routes


def _row(i, pair="EURUSD", penalty=0.03, ratio=2.1, ts=None):
    return {
        "id": f"cross_source_{pair}_{i}", "type": "cross_source", "symbols": [pair],
        "buy_source": f"spot_truefx_{pair.lower()}", "sell_source": f"spot_kraken_{pair.lower()}",
        "buy_price": 1.08452, "sell_price": 1.08461, "estimated_profit_pips": 0.9, "confidence_score": 0.72,
        "raw_confidence_score": 0.75, "timestamp_ms": ts or int(time.time() * 1000) - i * 1000,
        "semantic_applied": {"mode": "risk", "risk_penalty": penalty, "stale_caution": 0.0, "older_leg_age_ms": 400},
        "semantic_snapshot": {"risk_channel": {"penalty": penalty, "reason": "expected move 23 bps, 2.1x normal",
                                               "inputs": {"risk_ratio": ratio, "expected_move_bps": 23.0,
                                                          "release_proximity": None}}},
    }


class FakeBridge:
    def __init__(self, calendar_ok=True):
        self.calendar_ok = calendar_ok

    def _fetch_json(self, path, query, record=True):
        if not self.calendar_ok:
            raise OSError("connection refused")
        assert path == "/calendar/upcoming"
        return {"releases": [{"utc": "2026-11-26T13:30:00Z", "currency": "USD", "event": "CPI y/y", "impact": "High",
                              "forecast": "3.2%", "previous": "3.4%", "minutes_from_now": 18}]}

    def get_analysis_history(self, pair, limit):
        now = time.time()
        item = {
            "event_id": "e1", "sentiment_score": -0.4, "confidence": 0.7, "affected_symbols": ["EUR/USD"],
            "key_drivers": [{"label": "FinBERT: NEGATIVE"}],
            "feed": {"headline": "ECB official signals a rate cut could come sooner", "source": "RSS (bloomberg.com)",
                     "url": "https://example.com/a", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 60)),
                     "publisher_time": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 300))},
            "pair_scores": {"EUR/USD": {"magnitude": 0.0024, "basis": "news"}, "USD/JPY": {"magnitude": 0.001}},
        }
        repeat = {**item, "event_id": "e1-copy"}     # same story re-issued under a new id
        return {"items": [item, repeat]}


def _client(bridge=None, rows=()):
    state = ui_routes.UIState()
    for r in rows:
        state.observe_row(r)
    buffers = {"spot_kraken_eurusd": {"EURUSD": deque(
        [{"time_ms": int(time.time() * 1000) - k * 1000, "mid": 1.0846, "bid": 1.0845, "ask": 1.0847} for k in range(60, 0, -1)])}}

    async def bias():
        return {"status": "ok", "pairs": {"EUR/USD": {"event_risk": {
            "risk_ratio": 2.4, "expected_move_bps": 12.0, "baseline_move_bps": 5.0,
            "next_release": {"minutes": 18, "event": "CPI y/y"}}}}}

    ctx = ui_routes.UIContext(
        state=state, symbols=lambda: ["EURUSD"], last_ticks=lambda: {"EURUSD": {"mid": 1.0846}},
        legs=lambda: [{"id": "spot_kraken_eurusd", "symbol": "EURUSD", "bid": 1.0845, "ask": 1.0847, "age_ms": 300, "healthy": True}],
        feed_status=lambda: {"mode": "live"}, tick_buffers=lambda: buffers, currency_bias=bias,
        bridge=bridge or FakeBridge(), pairs=lambda: ["EUR/USD"])
    app = FastAPI()
    app.include_router(ui_routes.build_router(ctx))
    return TestClient(app), state


def test_observe_row_never_changes_the_recorded_row():
    row = _row(1)
    before = json.dumps(row, sort_keys=True)
    state = ui_routes.UIState()
    state.observe_row(row)
    assert json.dumps(row, sort_keys=True) == before
    assert state.rows[0]["pair"] == "EUR/USD" and state.rows[0]["risk_penalty"] == 0.03


def test_snapshot_shape_and_timing_header():
    client, _ = _client(rows=[_row(i) for i in range(5)])
    r = client.get("/ui/snapshot")
    assert r.status_code == 200 and "Server-Timing" in r.headers
    body = r.json()
    p = body["pairs"][0]
    assert p["pair"] == "EUR/USD" and p["news"]["level"] == "busy" and p["news"]["ratio"] == 2.4
    assert p["open"]["mid"] == 1.0846 and p["change_pct"] == 0.0
    assert len(p["spark"]) >= 2
    assert body["best_opportunity"]["pair"] == "EUR/USD" and body["next_release"]["minutes"] == 18
    assert body["opportunities_today"] == 5


def test_opportunities_rows_hourly_and_lasted():
    rows = [_row(i, penalty=0.03 if i % 2 else 0.0) for i in range(10)]
    client, state = _client(rows=rows)
    # one gap seen on three polls: every detection reports the gap's final duration
    for i, dur in ((2, 0), (1, 1400), (0, 2800)):
        state.note_scored({"opportunity": {"id": rows[i]["id"], "type": "cross_source", "buy_source": "a", "sell_source": "b",
                                           "symbols": ["EURUSD"]}, "persistence": {"duration_ms": dur, "first_seen_ts": 111}})
    body = client.get("/ui/opportunities?pair=EUR/USD").json()
    assert body["summary"]["count"] == 10 and body["summary"]["share_penalised"] == 0.5
    assert sum(h["count"] for h in body["hourly"]) == 10
    lasted = {r["id"]: r["lasted_ms"] for r in body["rows"]}
    assert lasted[rows[0]["id"]] == lasted[rows[1]["id"]] == lasted[rows[2]["id"]] == 2800
    # no tracker data for row 3: its duration comes from the gap episode (ten rows 1 s apart = one 9 s gap)
    assert lasted[rows[3]["id"]] == 9000
    assert client.get("/ui/opportunities?pair=USD/JPY").json()["summary"]["count"] == 0
    newest = max(r["timestamp_ms"] for r in rows)
    # rows are 1 s apart: the newest three are within 2.5 s of the newest
    assert client.get(f"/ui/opportunities?since_ms={newest - 2500}").json()["summary"]["count"] == 3


def test_ledger_route_and_snapshot_health():
    import pytest

    t0 = int(time.time() * 1000) - 60_000
    rows = [{**_row(i, ts=t0 + i * 1400), "id": f"g{i}"} for i in range(3)]       # one gap on three polls
    rows.append({**_row(9, ts=t0 + 30_000), "id": "g9"})                           # a second gap
    client, _ = _client(rows=rows)
    body = client.get("/ui/ledger").json()
    assert [e["detections"] for e in body["episodes"]] == [3, 1] and body["detections"] == 4
    ep = body["episodes"][0]
    assert ep["full_diff_pips"] == pytest.approx(0.9) and ep["gross_usd_per_unit"] == pytest.approx(0.00009)
    assert body["defaults"]["kraken_fee"] == 0.002
    assert [e["id"] for e in client.get(f"/ui/ledger?since_ms={t0 + 10_000}").json()["episodes"]] == ["g9"]
    snap = client.get("/ui/snapshot").json()
    assert snap["prices"] == {"healthy": 1, "total": 1}
    assert snap["news_service"] == {"status": None, "age_s": None}


def test_recorded_day_ledger(tmp_path):
    day = tmp_path / "2026-11-26"
    day.mkdir()
    t0 = 1_795_699_286_712
    (day / "opportunities.jsonl").write_text("\n".join(json.dumps({**_row(i, ts=t0 + i * 1400), "id": f"d{i}"})
                                                       for i in range(3)) + "\n", encoding="utf-8")
    (tmp_path / "not-a-day").mkdir()
    state = ui_routes.UIState()
    ctx = ui_routes.UIContext(state=state, symbols=lambda: [], last_ticks=lambda: {}, legs=lambda: [],
                              feed_status=lambda: {}, tick_buffers=lambda: {}, currency_bias=None, bridge=None,
                              pairs=lambda: [], recordings_root=lambda: tmp_path)
    app = FastAPI()
    app.include_router(ui_routes.build_router(ctx))
    c = TestClient(app)
    assert c.get("/ui/ledger/days").json()["days"] == [{"day": "2026-11-26", "bytes": (day / "opportunities.jsonl").stat().st_size}]
    body = c.get("/ui/ledger/day/2026-11-26").json()
    assert body["available"] and body["detections"] == 3 and [e["detections"] for e in body["episodes"]] == [3]
    assert c.get("/ui/ledger/day/2026-01-01").json()["available"] is False          # only listed day names
    assert c.get("/ui/ledger/day/..%2F..%2Fsecret").status_code == 404              # never a path


def test_prices_history_per_venue():
    client, _ = _client()
    body = client.get("/ui/prices/EUR%2FUSD?seconds=30").json()
    assert body["symbol"] == "EURUSD" and body["series"][0]["venue"] == "kraken"
    assert 25 <= len(body["series"][0]["points"]) <= 31


def test_minute_bars_from_tick_buffers_and_recording(tmp_path):
    client, state = _client()
    body = client.get("/ui/bars/EURUSD?minutes=10").json()
    assert body["venue"] == "kraken" and 1 <= len(body["bars"]) <= 3
    t, o, h, low, c, n = body["bars"][0]
    assert t % 60_000 == 0 and low <= o <= h and n >= 1
    # a second fold adds nothing new (no double counting)
    assert state.fold_ticks({"spot_kraken_eurusd": {"EURUSD": []}}) == 0
    spot = tmp_path / "spot.jsonl"
    now = int(time.time() * 1000)
    spot.write_text("\n".join(json.dumps({"symbol": "GBPUSD", "provider": "truefx", "bid": 1.30 + i * 1e-5,
                                          "ask": 1.30 + i * 1e-5 + 2e-5, "recv_ts_ms": now - (100 - i) * 1000})
                              for i in range(100)), encoding="utf-8")
    assert state.seed_bars(spot) == 99
    seeded = state.bars("GBPUSD", 10)
    assert seeded["venue"] == "truefx" and sum(b[5] for b in seeded["bars"]) == 100


def test_calendar_proxy_and_clean_failure():
    ok, _ = _client()
    assert ok.get("/ui/calendar").json()["releases"][0]["event"] == "CPI y/y"
    down, _ = _client(bridge=FakeBridge(calendar_ok=False))
    body = down.get("/ui/calendar").json()
    assert body["available"] is False and body["releases"] == []


def test_news_merges_scores_tags_currencies_and_levels():
    client, _ = _client()
    body = client.get("/ui/news").json()
    assert len(body["items"]) == 1          # the re-issued copy is merged into one headline
    item = body["items"][0]
    assert item["currencies"] == ["EUR"] and item["relevant_pairs"] == ["EUR/USD"]
    assert item["pairs"]["EUR/USD"]["expected_move_bps"] == 24.0
    assert item["pairs"]["EUR/USD"]["ratio_to_normal"] == 4.8 and item["level"] == "very_busy"
    assert item["delay_ms"] == 240_000
    # counted at publication time (5 min ago), not arrival (1 min ago)
    assert body["counts"]["last_5_min"] == 0 and body["counts"]["last_30_min"] == 1
    assert sum(body["counts"]["pulse_5min_2h"]) == 1


def test_both_venues_quotes_and_bars():
    now = int(time.time() * 1000)
    tick = lambda k, bid: {"time_ms": now - k * 1000, "bid": bid, "ask": bid + 0.0002, "mid": bid + 0.0001}
    buffers = {"spot_kraken_eurusd": {"EURUSD": [tick(k, 1.0840) for k in range(120, 0, -1)]},
               "spot_truefx_eurusd": {"EURUSD": [tick(k, 1.0843) for k in range(120, 0, -1)]}}
    state = ui_routes.UIState()
    state.fold_ticks(buffers)
    state.fold_ticks(buffers)                                   # a second fold adds no duplicates
    series = {s["venue"]: s["points"] for s in state.quotes("EURUSD", now - 30_000, now - 20_000)}
    assert set(series) == {"kraken", "truefx"}
    assert len(series["kraken"]) == 12                           # 11 in the window + the one in force at its start
    assert series["truefx"][0][1] == 1.0843 and series["truefx"][0][0] < now - 30_000
    bars = state.bars("EURUSD", 10)
    assert set(bars["by_venue"]) == {"kraken", "truefx"} and bars["venue"] == "truefx"


def test_feed_switch_forgets_the_old_feed():
    rows = [_row(i) for i in range(3)]
    client, state = _client(rows=rows)
    assert client.get("/ui/bars/EURUSD?minutes=10").json()["bars"]          # seeded and folded
    gen = state.generation
    state.reset_market()
    assert state.generation == gen + 1 and not state.rows and state.hourly(None) == []
    assert state.bars("EURUSD", 10)["bars"] == [] and state.quotes("EURUSD", 0, 10**13) == []
    assert client.get("/ui/bars/EURUSD?minutes=10").json()["bars"]          # re-seeded from the new feed


def test_seed_waits_for_the_recording(tmp_path):
    """A request before the live feed is set up (no recording yet) must not use up the one seed."""
    rec = {"path": None}
    state = ui_routes.UIState()
    ctx = ui_routes.UIContext(state=state, symbols=lambda: [], last_ticks=lambda: {}, legs=lambda: [],
                              feed_status=lambda: {}, tick_buffers=lambda: {}, currency_bias=None, bridge=None,
                              pairs=lambda: [], spot_file=lambda: rec["path"])
    app = FastAPI()
    app.include_router(ui_routes.build_router(ctx))
    c = TestClient(app)
    assert c.get("/ui/bars/EURUSD?minutes=60").json()["bars"] == []          # no recording yet
    spot = tmp_path / "spot.jsonl"
    now = int(time.time() * 1000)
    spot.write_text("\n".join(json.dumps({"symbol": "EURUSD", "provider": "kraken", "bid": 1.08, "ask": 1.0802,
                                          "recv_ts_ms": now - k * 1000}) for k in range(300, 0, -1)), encoding="utf-8")
    rec["path"] = spot
    assert len(c.get("/ui/bars/EURUSD?minutes=60").json()["bars"]) >= 5       # seeded once it exists


def test_recorded_day_rows_hourly_and_quotes(tmp_path):
    day = tmp_path / "2026-11-26"
    day.mkdir()
    t0 = 1_795_699_286_712
    (day / "opportunities.jsonl").write_text("\n".join(json.dumps({**_row(i, ts=t0 + i * 1400), "id": f"d{i}"})
                                                       for i in range(3)) + "\n", encoding="utf-8")
    (day / "spot.jsonl").write_text("\n".join(json.dumps({"symbol": "EURUSD", "provider": v, "bid": b, "ask": b + 0.0002,
                                                          "recv_ts_ms": t0 + k * 1000})
                                              for k in range(-30, 30) for v, b in (("kraken", 1.0840), ("truefx", 1.0843))),
                                    encoding="utf-8")
    ctx = ui_routes.UIContext(state=ui_routes.UIState(), symbols=lambda: [], last_ticks=lambda: {}, legs=lambda: [],
                              feed_status=lambda: {}, tick_buffers=lambda: {}, currency_bias=None, bridge=None,
                              pairs=lambda: [], recordings_root=lambda: tmp_path)
    app = FastAPI()
    app.include_router(ui_routes.build_router(ctx))
    c = TestClient(app)
    body = c.get("/ui/opportunities/day/2026-11-26").json()
    assert body["count"] == 3 and [r["lasted_ms"] for r in body["rows"]] == [2800.0, 2800.0, 2800.0]
    assert sum(h["count"] for h in body["hourly"]) == 3
    q = c.get(f"/ui/quotes/EURUSD?from_ms={t0 - 5000}&to_ms={t0 + 5000}&day=2026-11-26").json()
    assert {s["venue"] for s in q["series"]} == {"kraken", "truefx"} and len(q["series"][0]["points"]) == 12
    assert c.get("/ui/opportunities/day/2026-01-01").json()["available"] is False


def test_reference_price_prefers_truefx_and_skips_unusable_books():
    kraken = {"venue": "kraken", "bid": 158.58, "ask": 162.33, "spread_pips": 375.0, "healthy": True}
    truefx = {"venue": "truefx", "bid": 160.562, "ask": 160.567, "spread_pips": 0.5, "healthy": True}
    assert abs(ui_routes.reference_mid([kraken, truefx]) - 160.5645) < 1e-9
    assert ui_routes.reference_mid([kraken], fallback=1.0) == 1.0                 # no usable venue
    eur_k = {"venue": "kraken", "bid": 1.08104, "ask": 1.08105, "spread_pips": 0.1, "healthy": True}
    assert abs(ui_routes.reference_mid([eur_k, {**truefx, "healthy": False}]) - 1.081045) < 1e-9


def test_quote_store_inserts_older_quotes_in_place():
    s = ui_routes._QuoteSeries()
    for t in (10_000, 11_000, 12_000):
        s.add(t, 1.0, 1.1)
    s.add(5_000, 0.9, 1.0)                 # re-read recording after live ticks: inserted, not dropped
    s.add(11_000, 2.0, 2.1)                # already held: skipped
    assert list(s.ts) == [5_000, 10_000, 11_000, 12_000] and s.bid[2] == 1.0
    assert [p[0] for p in s.window(9_000, 11_500)] == [5_000, 10_000, 11_000]
