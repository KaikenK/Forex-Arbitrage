"""Hypothetical P&L (ideal execution): one trade per gap episode, gross at the exact quoted prices."""
import json
import time

import pytest

from backend.server import paper_ledger as pl
from backend.server import ui_routes


def _row(ts, pair="EUR/USD", buy=1.08450, sell=1.08480, gap=0.3, buy_venue="kraken", sell_venue="truefx", i=None):
    return {"id": f"opp_{pair}_{ts if i is None else i}", "ts_ms": ts, "pair": pair, "buy_venue": buy_venue,
            "sell_venue": sell_venue, "buy_price": buy, "sell_price": sell, "gap_pips": gap,
            "confidence": 0.75, "risk_penalty": 0.0, "risk_ratio": 1.2, "release_proximity": None}


def test_a_continuing_gap_is_one_trade():
    t0 = 1_800_000_000_000
    rows = [_row(t0), _row(t0 + 1400, gap=0.5), _row(t0 + 2800, gap=0.4),     # one gap seen on three polls
            _row(t0 + 9000),                                                   # a pause longer than 3 s: new gap
            _row(t0 + 9500, buy_venue="truefx", sell_venue="kraken"),          # other direction: separate
            _row(t0 + 9600, pair="GBP/USD", buy=1.31, sell=1.3103)]            # other pair: separate
    eps = pl.build_episodes(rows, tolerance_ms=3000)
    assert [e["detections"] for e in eps] == [3, 1, 1, 1]
    first = eps[0]
    assert first["start_ms"] == t0 and first["end_ms"] == t0 + 2800
    assert first["gap_pips"] == 0.3 and first["max_gap_pips"] == 0.5        # traded at its first detection


def test_gross_splits_into_usual_offset_and_unusual_gap():
    ep = pl.build_episodes([_row(1, buy=1.30976, sell=1.31008, gap=0.35, pair="GBP/USD")])[0]
    assert ep["full_diff_pips"] == pytest.approx(3.2)
    assert ep["usual_gap_pips"] == pytest.approx(2.85)
    assert ep["gross_usd_per_unit"] == pytest.approx(0.00032)                # $32 on 100k at the quoted prices
    assert ep["unusual_usd_per_unit"] == pytest.approx(0.000035)            # $3.50 on 100k, detected gap only
    assert ep["notional_usd_per_unit"] == pytest.approx((1.30976 + 1.31008) / 2)


@pytest.mark.parametrize("pair,buy,sell,gross_usd_100k", [
    ("EUR/USD", 1.08450, 1.08480, 30.0),                 # quote USD: 3 pips x $10
    ("USD/CHF", 0.88000, 0.88030, 30.0 / 0.88015),       # quote CHF: converted at the mid
    ("USD/JPY", 150.000, 150.030, 3000.0 / 150.015),     # quote JPY
])
def test_gross_in_usd_for_each_quote_currency(pair, buy, sell, gross_usd_100k):
    ep = pl.build_episodes([_row(1, pair=pair, buy=buy, sell=sell)])[0]
    assert pl.trade_value(ep, notional=100_000, kraken_fee=0, other_fee=0)["gross"] == pytest.approx(gross_usd_100k, rel=1e-6)


def test_costs_are_per_leg_and_kraken_fees_dominate():
    ep = pl.build_episodes([_row(1, buy=1.08450, sell=1.08480)])[0]          # buy Kraken, sell TrueFX
    v = pl.trade_value(ep, notional=100_000, kraken_fee=0.002, other_fee=0.000005)
    leg_usd = 100_000 * (1.08450 + 1.08480) / 2
    assert v["costs"] == pytest.approx(leg_usd * (0.002 + 0.000005))         # about $217 against $30 gross
    assert v["net"] == pytest.approx(v["gross"] - v["costs"]) and v["net"] < 0
    free = pl.trade_value(ep, notional=100_000, kraken_fee=0, other_fee=0, basis="unusual")
    assert free["net"] == pytest.approx(0.3 * 0.0001 * 100_000)              # the detected gap only, no costs
    totals = pl.summarise([ep, ep], notional=100_000, kraken_fee=0, other_fee=0)
    assert totals["trades"] == 2 and totals["profitable"] == 2 and totals["gross"] == pytest.approx(60.0)
    # a gap smaller than its fees is skipped (decided at detection), unless every gap is taken
    small = pl.build_episodes([_row(1, buy=1.08450, sell=1.08451, gap=0.01)])[0]       # 0.1 pip: $1 on 100k
    taken = pl.summarise([ep, small], notional=100_000, kraken_fee=0.00001, other_fee=0.00001)
    assert taken["trades"] == 1 and taken["skipped"] == 1 and taken["net"] > 0
    every = pl.summarise([ep, small], notional=100_000, kraken_fee=0.00001, other_fee=0.00001, take_only_profitable=False)
    assert every["trades"] == 2 and every["skipped"] == 0 and every["net"] < taken["net"]


def test_compact_row_shows_how_the_prices_add_up_and_when_news_was_down():
    base = {"id": "x", "symbols": ["GBPUSD"], "buy_source": "spot_kraken_gbpusd", "sell_source": "spot_truefx_gbpusd",
            "buy_price": 1.30976, "sell_price": 1.31008, "estimated_profit_pips": 0.35, "timestamp_ms": 1,
            "confidence_score": 0.75}
    ok = {**base, "semantic_snapshot": {"currency_bias_status": "live", "currency_bias_age_seconds": 12,
                                        "risk_channel": {"penalty": 0.0, "reason": "expected move 3 bps, 0.8x normal",
                                                         "inputs": {"risk_ratio": 0.8}}}}
    c = ui_routes.compact_row(ok)
    assert c["full_diff_pips"] == pytest.approx(3.2) and c["usual_gap_pips"] == pytest.approx(2.85)
    assert c["news_state"] == "ok"
    down = {**base, "semantic_snapshot": {"currency_bias_status": "unavailable",
                                          "risk_channel": {"penalty": 0.0, "reason": "no currency-bias data", "inputs": {}}}}
    assert ui_routes.compact_row(down)["news_state"] == "unavailable"
    warming = {**base, "semantic_snapshot": {"currency_bias_status": "live",
                                             "risk_channel": {"penalty": 0.0, "reason": "x", "inputs": {"risk_ratio": None}}}}
    assert ui_routes.compact_row(warming)["news_state"] == "learning"


def test_seed_rows_reloads_todays_recording_in_time_order(tmp_path):
    now = int(time.time() * 1000)
    rec = lambda ts, i: {"id": f"r{i}", "symbols": ["EURUSD"], "buy_source": "spot_kraken_eurusd",
                         "sell_source": "spot_truefx_eurusd", "buy_price": 1.0845, "sell_price": 1.0848,
                         "estimated_profit_pips": 0.3, "timestamp_ms": ts, "confidence_score": 0.7}
    path = tmp_path / "opportunities.jsonl"
    path.write_text("\n".join(json.dumps(rec(now - 60_000 + k * 1000, k)) for k in range(10)) + "\nnot json\n",
                    encoding="utf-8")
    state = ui_routes.UIState()
    state.observe_row(rec(now - 55_000, "live"))          # arrived live before the seed ran
    assert state.seed_rows(path) == 5                      # only rows older than the first live one
    assert [r["ts_ms"] for r in state.rows] == sorted(r["ts_ms"] for r in state.rows)
    assert len(state.rows) == 6 and sum(h["count"] for h in state.hourly(None)) == 6
    assert state.seed_rows(tmp_path / "missing.jsonl") == 0


# -- gaps that look like a lagging venue (money view only; 4 Dec 2026, the US jobs report) -----------------------
def _ep(ts, gap, pair="GBP/USD", buy="kraken", sell="truefx", release=None, i=None):
    row = _row(ts, pair=pair, buy=1.29506, sell=1.29506 + gap * 0.0001 + 0.0003, gap=gap, buy_venue=buy, sell_venue=sell, i=i)
    row["release_proximity"] = release
    return pl.build_episodes([row])[0]


def test_a_venue_that_has_not_moved_while_the_other_jumped_is_lagging():
    t0 = 1_800_000_000_000
    prices = {("GBPUSD", "kraken"): {t0 - 3000: 1.29500, t0: 1.29505},      # 0.5 pip: still the old price
              ("GBPUSD", "truefx"): {t0 - 3000: 1.29500, t0: 1.29760}}      # 26 pips: the release jump
    mid_at = lambda sym, venue, t: prices.get((sym, venue), {}).get(t)
    lagging = pl.flag_lags([_ep(t0, 21.95)], mid_at)[0]
    assert lagging["lag"] and "Kraken was lagging" in lagging["lag"]
    calm = {("GBPUSD", "kraken"): {t0 - 3000: 1.29500, t0: 1.29510}, ("GBPUSD", "truefx"): {t0 - 3000: 1.29500, t0: 1.29512}}
    quiet = pl.flag_lags([_ep(t0, 0.25)], lambda s, v, t: calm.get((s, v), {}).get(t))[0]
    assert quiet["lag"] is None                                              # both moved a little: a normal gap
    assert pl.flag_lags([_ep(t0, 0.25)], lambda s, v, t: None)[0]["lag"] is None   # no prices: no verdict


def test_the_first_minute_of_a_release_and_oversized_gaps_are_flagged():
    near = _ep(1, 0.4, release={"phase": "pre_release", "minutes": 0.1, "currency": "USD", "event": "Non-Farm Employment Change"})
    later = _ep(2, 0.4, release={"phase": "post_release", "minutes": 5.5, "currency": "USD", "event": "x"})
    usual = [_ep(10 + k, 0.2, i=k) for k in range(20)]
    huge = _ep(99, 18.15, pair="USD/CHF")
    pl.flag_lags([near, later, huge] + usual)
    assert "big release (USD Non-Farm Employment Change)" in near["lag"]
    assert later["lag"] is None and all(e["lag"] is None for e in usual)
    assert "18.1 pips, over 2.5" in huge["lag"]                              # 10x the typical 0.2 pips, floored at 2.5


def test_lagged_gaps_are_left_out_of_the_money_unless_counted():
    good, lagged = _ep(1, 0.5), _ep(2, 21.95)
    lagged["lag"] = "Kraken was lagging"
    kw = dict(notional=1_000_000, kraken_fee=5e-6, other_fee=5e-6, basis="unusual")
    out = pl.summarise([good, lagged], **kw)
    assert out["trades"] == 1 and out["lagged"] == 1 and out["lagged_net"] > 2000
    assert out["net"] == pytest.approx(pl.trade_value(good, **kw)["net"])
    both = pl.summarise([good, lagged], include_lagged=True, **kw)
    assert both["trades"] == 2 and both["lagged"] == 0 and both["net"] > out["net"]


def test_mid_at_is_the_price_in_force_and_never_a_stale_one():
    s = ui_routes.UIState()
    s._quote_add("EURUSD", "truefx", 1_000, 1.08000, 1.08002)
    s._quote_add("EURUSD", "truefx", 2_000, 1.08010, 1.08012)
    assert s.mid_at("EURUSD", "truefx", 1_500) == pytest.approx(1.08001)
    assert s.mid_at("EURUSD", "truefx", 2_000) == pytest.approx(1.08011)
    assert s.mid_at("EURUSD", "truefx", 500) is None and s.mid_at("EURUSD", "truefx", 20_000) is None
    assert s.mid_at("EURUSD", "kraken", 1_500) is None


def test_macro_headlines_name_the_country_currency():
    assert ui_routes.macro_currencies("US Employers Unexpectedly Cut 6,000 Jobs, Unemployment Falls") == {"USD"}
    assert ui_routes.macro_currencies("Japan CPI rises 0.3%") == {"JPY"}
    assert ui_routes.macro_currencies("Apple shares fall as US tech stocks slide") == set()      # no indicator
    assert ui_routes.macro_currencies("Tell us about your unemployment story") == set()          # "us", not "US"
