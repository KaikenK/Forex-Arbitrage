"""Tests for the Kraken-Dukascopy tradable-cross analysis. Synthetic quotes only, no network."""
from __future__ import annotations

import lzma
import random
import struct

import pytest

from research import tradable_venue as tv


# ------------------------------------------------------------------ bi5 parser

def test_parse_bi5_ticks_keeps_bid_ask_and_volumes():
    hour_start = 1_700_000_000_000
    record = struct.Struct(">IIIff")
    raw = (
        record.pack(0, 110_012, 110_010, 3.0, 1.5)
        + record.pack(60_000, 110_018, 110_014, 2.0, 4.0)
    )
    ticks = tv.parse_bi5_ticks(lzma.compress(raw), hour_start, point=tv.POINT)
    assert ticks[0].ts_ms == hour_start and ticks[1].ts_ms == hour_start + 60_000
    assert (ticks[0].bid, ticks[0].ask) == (pytest.approx(1.1001), pytest.approx(1.10012))
    assert (ticks[0].bid_qty, ticks[0].ask_qty) == (1.5, 3.0)
    assert (ticks[1].bid, ticks[1].ask) == (pytest.approx(1.10014), pytest.approx(1.10018))
    assert (ticks[1].bid_qty, ticks[1].ask_qty) == (4.0, 2.0)


def test_parse_bi5_ticks_jpy_point_is_1e_3():
    hour_start = 1_700_000_000_000
    raw = struct.Struct(">IIIff").pack(1_000, 150_200, 150_100, 1.0, 1.0)
    ticks = tv.parse_bi5_ticks(lzma.compress(raw), hour_start, point=tv.dukascopy_point("USD/JPY"))
    assert ticks[0].bid == pytest.approx(150.10)
    assert ticks[0].ask == pytest.approx(150.20)


# ------------------------------------------------------------------ clock alignment

_TICK_MS = 10


def _path_prices(length_ms: int = 600_000, seed: int = 7) -> list[float]:
    """A deterministic random walk with one independent increment per 10 ms.

    Dukascopy is sampled at the same 10 ms resolution, so only the true clock lag reproduces the
    Kraken 1-second changes exactly; a 10 ms shift swaps increments and lowers the correlation.
    """
    rng = random.Random(seed)
    price, prices = 1.1, []
    for _ in range(length_ms // _TICK_MS):
        price += rng.uniform(-1.0, 1.0) * 0.000004
        prices.append(price)
    return prices


def _synthetic_pair(true_lag_ms: int) -> tuple[list[tv.Quote], list[tv.Quote]]:
    """Kraken samples every 500 ms; Dukascopy every 10 ms with timestamps `true_lag_ms` too low."""
    prices = _path_prices()

    def price_at(t_ms: int) -> float:
        return prices[t_ms // _TICK_MS]

    kraken = [tv.Quote(t, price_at(t) - 0.00008, price_at(t) + 0.00008)
              for t in range(0, 600_000, 500)]
    duka = [tv.Quote(t - true_lag_ms, price_at(t) - 0.00005, price_at(t) + 0.00005)
            for t in range(0, 600_000, _TICK_MS)]
    return kraken, duka


@pytest.mark.parametrize("true_lag_ms", [0, 1_500, -1_000, 3_000])
def test_estimate_lag_recovers_known_shift(true_lag_ms):
    kraken, duka = _synthetic_pair(true_lag_ms)
    estimate = tv.estimate_lag(kraken, duka)
    assert estimate["lag_ms"] == true_lag_ms
    assert estimate["correlation"] > 0.99
    assert estimate["points"] > 100


# ------------------------------------------------------------------ crosses

def test_cross_buy_dukascopy_sell_kraken():
    kraken = [tv.Quote(10_000, 1.1010, 1.1012)]
    duka = [tv.Quote(9_950, 1.1000, 1.1002)]
    crosses = tv.detect_crosses("EUR/USD", kraken, duka, lag_ms=0, max_age_ms=250)
    assert len(crosses) == 1
    cross = crosses[0]
    assert cross.direction == tv.BUY_DUKA
    assert cross.buy_venue == "dukascopy" and cross.sell_venue == "kraken"
    assert cross.buy_price == pytest.approx(1.1002)
    assert cross.sell_price == pytest.approx(1.1010)
    assert tv.pip_size("EUR/USD") == pytest.approx(0.0001)
    assert cross.size_pips == pytest.approx(8.0)


def test_cross_buy_kraken_sell_dukascopy():
    kraken = [tv.Quote(10_000, 1.1000, 1.1001)]
    duka = [tv.Quote(9_990, 1.1015, 1.1017)]
    crosses = tv.detect_crosses("EUR/USD", kraken, duka, lag_ms=0, max_age_ms=250)
    assert len(crosses) == 1
    assert crosses[0].direction == tv.BUY_KRAKEN
    assert crosses[0].buy_price == pytest.approx(1.1001)
    assert crosses[0].sell_price == pytest.approx(1.1015)
    assert crosses[0].size_pips == pytest.approx(14.0)


def test_no_cross_when_quotes_do_not_overlap():
    kraken = [tv.Quote(10_000, 1.1000, 1.1002)]
    duka = [tv.Quote(9_990, 1.1000, 1.1001)]
    assert tv.detect_crosses("EUR/USD", kraken, duka, max_age_ms=250) == []


def test_detect_crosses_applies_clock_lag():
    # Dukascopy server stamps are 700 ms low; with lag=+700 they align with Kraken's 10_000 ms quote.
    kraken = [tv.Quote(10_000, 1.1010, 1.1012)]
    duka = [tv.Quote(9_300, 1.1000, 1.1002)]
    assert tv.detect_crosses("EUR/USD", kraken, duka, lag_ms=0, max_age_ms=250) == []
    assert len(tv.detect_crosses("EUR/USD", kraken, duka, lag_ms=700, max_age_ms=250)) == 1


def test_max_age_filter():
    kraken = [tv.Quote(10_000, 1.1010, 1.1012)]
    duka = [tv.Quote(9_800, 1.1000, 1.1002)]      # 200 ms old at the Kraken update
    assert len(tv.detect_crosses("EUR/USD", kraken, duka, max_age_ms=250)) == 1
    assert tv.detect_crosses("EUR/USD", kraken, duka, max_age_ms=100) == []


# ------------------------------------------------------------------ episodes

def _cross(ts_ms: int, direction: str = tv.BUY_DUKA, size: float = 2.0) -> tv.Cross:
    if direction == tv.BUY_DUKA:
        return tv.Cross(ts_ms, "EUR/USD", direction, "dukascopy", "kraken", 1.1000, 1.1020, size, 100.0)
    return tv.Cross(ts_ms, "EUR/USD", direction, "kraken", "dukascopy", 1.1000, 1.1020, size, 100.0)


def test_group_episodes_splits_on_time_and_direction():
    crosses = [
        _cross(0), _cross(1_000), _cross(2_500),          # one episode
        _cross(4_000),                                     # 1.5 s later: same episode
        _cross(10_000),                                    # 6 s later: new episode
        _cross(10_500, direction=tv.BUY_KRAKEN),           # different direction
    ]
    episodes = tv.group_episodes(crosses, tolerance_ms=3_000)
    assert len(episodes) == 3
    assert episodes[0].start_ms == 0 and episodes[0].end_ms == 4_000
    assert episodes[0].detections == 4
    assert episodes[1].start_ms == 10_000 and episodes[1].direction == tv.BUY_DUKA
    assert episodes[2].direction == tv.BUY_KRAKEN


def test_group_episodes_keeps_first_observation_for_valuation():
    first = _cross(0, size=1.0)
    episodes = tv.group_episodes([first, _cross(1_500, size=9.0)])
    assert episodes[0].first is first
    assert episodes[0].first.size_pips == 1.0


# ------------------------------------------------------------------ fees and USD conversion

def _episode(pair: str, buy: float, sell: float) -> tv.Episode:
    buy_venue, sell_venue = "dukascopy", "kraken"
    cross = tv.Cross(0, pair, tv.BUY_DUKA, buy_venue, sell_venue, buy, sell,
                     1.0, None)
    return tv.Episode(pair, tv.BUY_DUKA, buy_venue, sell_venue, 0, 0, cross, 1, [cross])


def test_fee_arithmetic_eurusd():
    episode = _episode("EUR/USD", 1.1000, 1.1010)
    value = tv.episode_pnl(episode, notional=1_000_000.0, fees=tv.FEE_SCENARIOS["fx_only_account"])
    # gross = 0.0010 USD per unit x 1M; costs = 1.1005e6 x (0.20% + 0.0035%)
    assert value["gross"] == pytest.approx(1_000.0)
    assert value["costs"] == pytest.approx(1_100_500.0 * 0.002035)
    assert value["net"] == pytest.approx(1_000.0 - 1_100_500.0 * 0.002035)


def test_fee_arithmetic_usdjpy_uses_quote_currency_conversion():
    episode = _episode("USD/JPY", 150.00, 150.20)
    value = tv.episode_pnl(episode, notional=1_000_000.0, fees=tv.FEE_SCENARIOS["fx_only_account"])
    # One pip is 0.01 for JPY pairs and 0.20 JPY must be converted at the 150.10 mid.
    assert value["gross"] == pytest.approx(0.20 * 1_000_000.0 / 150.10)
    assert value["costs"] == pytest.approx(1_000_000.0 * 0.002035)
    assert value["net"] == pytest.approx(0.20 * 1_000_000.0 / 150.10 - 1_000_000.0 * 0.002035)


def test_scenarios_use_published_fees_only():
    assert list(tv.FEE_SCENARIOS) == ["fx_only_account", "kraken_1m_crypto", "kraken_best_tier"]
    assert tv.FEE_SCENARIOS["fx_only_account"] == {"kraken": pytest.approx(0.0020), "other": pytest.approx(0.000035)}
    assert tv.FEE_SCENARIOS["kraken_1m_crypto"] == {"kraken": pytest.approx(0.0002), "other": pytest.approx(0.000035)}
    assert tv.FEE_SCENARIOS["kraken_best_tier"] == {"kraken": pytest.approx(0.00001), "other": pytest.approx(0.000005)}
    # Kraken's eight published FX tiers, entry tier first; Dukascopy's ten SWFX commission tiers.
    assert [fee for _, _, fee in tv.KRAKEN_FX_TAKER_TIERS] == pytest.approx(
        [0.0020, 0.0016, 0.0012, 0.0008, 0.0004, 0.0002, 0.0001, 0.00001])
    assert [volume for _, volume, _ in tv.KRAKEN_FX_TAKER_TIERS] == [
        0, 50_000, 100_000, 250_000, 500_000, 1_000_000, 10_000_000, 100_000_000]
    assert tv.DUKASCOPY_SWFX_USD_PER_MILLION == (35, 33, 30, 25, 18, 16, 15, 14, 10, 5)


def test_scenarios_compare_net_as_kraken_fees_fall():
    episode = _episode("EUR/USD", 1.1000, 1.1010)
    fx_only = tv.episode_pnl(episode, fees=tv.FEE_SCENARIOS["fx_only_account"])
    one_m = tv.episode_pnl(episode, fees=tv.FEE_SCENARIOS["kraken_1m_crypto"])
    best = tv.episode_pnl(episode, fees=tv.FEE_SCENARIOS["kraken_best_tier"])
    assert best["costs"] == pytest.approx(1_100_500.0 * 0.000015)
    assert one_m["costs"] == pytest.approx(1_100_500.0 * 0.000235)
    assert best["net"] > one_m["net"] > fx_only["net"]


def test_capped_notional_uses_kraken_top_of_book():
    cross = tv.Cross(0, "EUR/USD", tv.BUY_DUKA, "dukascopy", "kraken", 1.1000, 1.1010, 1.0, 2_500.0)
    episode = tv.Episode("EUR/USD", tv.BUY_DUKA, "dukascopy", "kraken", 0, 0, cross, 1, [cross])
    assert tv.capped_notional(episode) == pytest.approx(2_500.0)
    unbounded = _episode("EUR/USD", 1.1000, 1.1010)
    assert tv.capped_notional(unbounded) is None


# ------------------------------------------------------------------ persistence / old gaps

def test_persistence_counts_crosses_after_horizons():
    kraken = [tv.Quote(0, 1.1010, 1.1012), tv.Quote(1_100, 1.1010, 1.1012),
              tv.Quote(1_900, 1.0990, 1.0992), tv.Quote(2_600, 1.0990, 1.0992)]
    duka = [tv.Quote(0, 1.1000, 1.1002), tv.Quote(1_100, 1.1000, 1.1002),
            tv.Quote(1_900, 1.1000, 1.1002), tv.Quote(2_600, 1.1000, 1.1002)]
    episodes = tv.group_episodes(tv.detect_crosses("EUR/USD", kraken, duka, max_age_ms=3_000))
    assert episodes
    shares = tv.persistence(episodes, kraken, duka, lag_ms=0, join_window_ms=3_000,
                            horizons_ms=(1_000, 2_000))
    # At +1 s the cross still exists; at +2 s the Kraken bid has fallen below the Dukascopy ask.
    assert shares["1s"]["share"] == pytest.approx(1.0)
    assert shares["2s"]["share"] == pytest.approx(0.0)


def test_old_gap_overlap_maps_direction_by_kraken_side():
    crosses = [_cross(10_000, direction=tv.BUY_DUKA)]
    by_key = {("EUR/USD", tv.BUY_DUKA): crosses}
    gaps = [
        {"ts_ms": 10_400, "pair": "EUR/USD", "direction": tv.BUY_DUKA},   # matched
        {"ts_ms": 12_500, "pair": "EUR/USD", "direction": tv.BUY_DUKA},   # 2.5 s away: out of window
        {"ts_ms": 10_000, "pair": "EUR/USD", "direction": tv.BUY_KRAKEN},  # wrong direction
        {"ts_ms": 10_000, "pair": "GBP/USD", "direction": tv.BUY_DUKA},   # pair not analysed
    ]
    overlap = tv.old_gap_overlap(gaps, by_key, analysed_pairs=("EUR/USD",))
    assert overlap["matched"] == 1
    assert overlap["skipped_pairs"] == 1
    assert overlap["share"] == pytest.approx(0.25)


# ------------------------------------------------------------------ quote quality

def test_quote_quality_flags_a_defective_kraken_book():
    # Dukascopy quotes a 0.2-pip spread; Kraken's recorded book is 5 yen wide on USD/JPY (500 pips).
    duka = [tv.Quote(ms, 155.000, 155.002) for ms in range(0, 5_000, 500)]
    healthy = [tv.Quote(ms, 155.000, 155.002) for ms in range(0, 5_000, 500)]
    broken = [tv.Quote(ms, 155.000, 160.000) for ms in range(0, 5_000, 500)]
    ok = tv.quote_quality("USD/JPY", healthy, duka)
    bad = tv.quote_quality("USD/JPY", broken, duka)
    assert ok["kraken_share_over_10x_dukascopy"] == 0.0
    assert bad["kraken_share_over_10x_dukascopy"] == 1.0
    assert bad["kraken"]["median"] == pytest.approx(500.0)


def test_render_markdown_calls_out_a_defective_book():
    kraken = {"USD/JPY": [tv.Quote(ms, 155.000, 160.000) for ms in range(0, 5_000, 500)]}
    duka = {"USD/JPY": [tv.Quote(ms, 155.000, 155.002) for ms in range(0, 5_000, 500)]}
    result = tv.analyse(kraken, duka, [], name="synthetic", kind="session", path="x")
    text = tv.render_markdown([result])
    assert "Quote quality" in text
    assert "defective for USD/JPY" in text
    assert result["config"]["excluded_pairs"] == ["USD/JPY"]
    assert result["results"]["1000"]["excluded_pairs"] == ["USD/JPY"]


def test_venue_basis_reports_a_stable_offset():
    duka = [tv.Quote(ms, 1.1000, 1.1000) for ms in range(0, 10_000, 1_000)]
    # Every Kraken mid sits three pips above Dukascopy's, so the offset is a level, not a dislocation.
    kraken = [tv.Quote(ms + 100, 1.1003, 1.1003) for ms in range(0, 10_000, 1_000)]
    row = tv.venue_basis("EUR/USD", kraken, duka, lag_ms=0)
    assert row["n"] == 10
    assert row["mean_pips"] == pytest.approx(3.0)
    assert row["sd_pips"] == pytest.approx(0.0)
    assert row["first_half_mean_pips"] == pytest.approx(3.0)
    assert row["second_half_mean_pips"] == pytest.approx(3.0)


# ------------------------------------------------------------------ break-even fee

def _sized_episode(pips: float, *, pair: str = "EUR/USD", qty: float | None = None,
                   buy_venue: str = "dukascopy", sell_venue: str = "kraken") -> tv.Episode:
    buy = 1.1000
    sell = buy + pips * 0.0001
    cross = tv.Cross(0, pair, tv.BUY_DUKA, buy_venue, sell_venue, buy, sell, pips, qty)
    return tv.Episode(pair, tv.BUY_DUKA, buy_venue, sell_venue, 0, 0, cross, 1, [cross])


def test_breakeven_total_fee_in_pips_is_median_and_p90_of_gross():
    episodes = [_sized_episode(p) for p in (2.0, 4.0, 4.0, 6.0, 10.0)]
    be = tv.breakeven_summary(episodes)
    assert be["total_fee_pips"]["median"] == pytest.approx(4.0)
    assert be["total_fee_pips"]["p90"] == pytest.approx(float(__import__("numpy").quantile([2, 4, 4, 6, 10], 0.9)))


def test_breakeven_kraken_fee_nets_the_median_episode_to_zero():
    episodes = [_sized_episode(p) for p in (2.0, 4.0, 6.0)]
    be = tv.breakeven_summary(episodes, other_fee=0.000035)
    fee = be["kraken_fee_per_leg_pct"]["median"] / 100.0
    median_episode = episodes[1]
    net = tv.episode_pnl(median_episode, fees={"kraken": fee, "other": 0.000035})["net"]
    assert net == pytest.approx(0.0, abs=0.01)
    # 4 pips on a 1.1004 mid is 4e-4 / 1.1004 of notional, less the 0.0035% Dukascopy leg.
    assert fee == pytest.approx(0.0004 / 1.1004 - 0.000035, rel=1e-3)


def test_breakeven_tier_shares_follow_each_episodes_gross():
    # Break-even pips with Dukascopy at 0.0035%: $0+ tier (0.2035%) ~22.4; $500K+ (0.0435%) ~4.8;
    # $1M+ (0.0235%) ~2.6.
    episodes = [_sized_episode(p) for p in (3.0, 4.0, 6.0, 25.0)]
    tiers = {t["tier"]: t for t in tv.breakeven_summary(episodes)["tiers"]}
    assert len(tiers) == 8
    assert tiers["$0+"]["profitable"] == 1            # only the 25-pip episode beats 0.2035%
    assert tiers["$500K+"]["profitable"] == 2         # 6 and 25 pips beat 0.0435%
    assert tiers["$1M+"]["profitable"] == 4           # all four beat 0.0235%
    assert tiers["$100M+"]["profitable"] == 4
    assert tiers["$100M+"]["share"] == pytest.approx(1.0)
    # The tier counts agree with the explicit P&L on every episode.
    for label, fees in (("$500K+", 0.0004), ("$1M+", 0.0002)):
        explicit = sum(1 for e in episodes
                       if tv.episode_pnl(e, fees={"kraken": fees, "other": 0.000035})["net"] > 0)
        assert tiers[label]["profitable"] == explicit


def test_breakeven_without_a_known_other_fee_reports_total_only():
    be = tv.breakeven_summary([_sized_episode(4.0)], other_fee=None)
    assert be["kraken_fee_per_leg_pct"] is None and be["tiers"] is None
    assert be["total_fee_pct_of_notional"]["median"] == pytest.approx(100.0 * 0.0004 / 1.1004, rel=1e-3)


def test_breakeven_is_in_every_window_row():
    kraken = [tv.Quote(10_000, 1.1010, 1.1012), tv.Quote(60_000, 1.1010, 1.1012)]
    duka = [tv.Quote(9_990, 1.1000, 1.1002), tv.Quote(59_990, 1.1000, 1.1002)]
    out = tv.analyse_window({"EUR/USD": kraken}, {"EUR/USD": duka}, [], {"EUR/USD": 0}, max_ages=(1000,))
    row = out["1000"]
    assert row["breakeven"]["total_fee_pips"]["median"] == pytest.approx(8.0)
    assert row["by_pair"]["EUR/USD"]["breakeven"]["episodes"] == 2
    assert [t["tier"] for t in row["breakeven"]["tiers"]][0] == "$0+"


# ------------------------------------------------------------------ depth-limited value

def test_depth_summary_reports_top_of_book_on_the_side_taken():
    episodes = [_sized_episode(4.0, qty=q) for q in (1_000.0, 2_000.0, 3_000.0, 10_000.0)]
    episodes.append(_sized_episode(4.0, qty=None))
    depth = tv.depth_summary(episodes)
    assert depth["episodes"] == 5 and depth["with_depth"] == 4
    assert depth["qty_base"]["median"] == pytest.approx(2_500.0)
    assert depth["qty_usd"]["median"] == pytest.approx(2_500.0 * 1.1002)
    assert depth["below_notional"] == 4


def test_scenario_summary_has_capped_net_and_gross_without_scenarios():
    episodes = [_sized_episode(25.0, qty=2_000.0)]
    summary = tv._fee_summary(episodes, "kraken_best_tier")
    assert summary["capped_episodes"] == 1
    assert 0 < summary["capped_net_usd"] < summary["net_usd"]
    assert tv.episode_gross_usd(episodes[0]) == pytest.approx(0.0025 * 1_000_000.0)


# ------------------------------------------------------------------ TrueFX control and loaders

def _path_quotes(offset_pips: float, *, step_ms: int = 500, lag_ms: int = 0, length_ms: int = 600_000,
                 spread: float = 0.00002, seed: int = 11) -> list[tv.Quote]:
    """One shared random-walk mid (a value every 100 ms) sampled every `step_ms`, shifted by `offset_pips`."""
    rng = random.Random(seed)
    price, mids = 1.1, []
    for _ in range(length_ms // 100):
        price += rng.uniform(-1.0, 1.0) * 0.00002
        mids.append(price)
    shift = offset_pips * 0.0001
    return [tv.Quote(t + lag_ms, mids[t // 100] + shift - spread / 2, mids[t // 100] + shift + spread / 2)
            for t in range(0, length_ms, step_ms)]


def test_truefx_control_isolates_the_kraken_offset():
    duka = _path_quotes(0.0, step_ms=100)
    truefx = _path_quotes(0.05)                     # TrueFX sits 0.05 pip above Dukascopy
    kraken = _path_quotes(-3.8)                     # Kraken sits 3.8 pips below Dukascopy
    control = tv.truefx_control("EUR/USD", kraken, truefx, duka)
    assert control["truefx_minus_dukascopy"]["mean_pips"] == pytest.approx(0.05, abs=0.02)
    assert control["truefx_minus_dukascopy"]["sd_pips"] < 0.1
    assert control["kraken_minus_truefx"]["mean_pips"] == pytest.approx(-3.85, abs=0.02)
    assert control["truefx_vs_dukascopy_lag"]["lag_ms"] == 0
    assert "kraken_vs_truefx_lag" in control and control["truefx_quotes"] == len(truefx)


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(__import__("json").dumps(r) for r in rows) + "\n", encoding="utf-8")


def _row(provider, symbol, ts, bid, ask, qty=None):
    row = {"provider": provider, "symbol": symbol, "bid": bid, "ask": ask, "bid_qty": qty, "ask_qty": qty,
           "recv_ts_ms": ts, "exchange_ts_ms": ts + 5}
    if qty is not None:
        row["depth"] = {"bids": [{"price": bid, "qty": qty}], "asks": [{"price": ask, "qty": qty}]}
    return row


def test_load_session_reads_kraken_and_truefx_providers(tmp_path):
    _write_jsonl(tmp_path / "spot.jsonl", [
        _row("kraken", "EURUSD", 2_000, 1.1000, 1.1001, qty=500.0),
        _row("kraken", "EURUSD", 1_000, 1.0999, 1.1000, qty=400.0),
        _row("truefx", "EURUSD", 1_500, 1.1001, 1.1002),
        _row("truefx", "USDJPY", 1_500, 150.00, 150.01),
        _row("bitstamp", "EURUSD", 1_500, 1.1, 1.2),
    ])
    kraken, old_gaps, paths, truefx = tv.load_session(tmp_path)
    assert [q.ts_ms for q in kraken["EUR/USD"]] == [1_000, 2_000]
    assert kraken["EUR/USD"][0].bid_qty == 400.0
    assert set(truefx) == {"EUR/USD", "USD/JPY"} and truefx["EUR/USD"][0].bid == pytest.approx(1.1001)
    assert old_gaps == [] and "spot" in paths


def test_load_replay_reads_truefx_quotes(tmp_path):
    path = tmp_path / "replay.json"
    path.write_text(__import__("json").dumps({
        "pair": "EUR/USD",
        "quotes": {"kraken": [[1_000, 1.1, 1.1001]], "truefx": [[900, 1.1002, 1.1003], [1_100, 1.1002, 1.1004]]},
        "gaps": [],
    }), encoding="utf-8")
    kraken, _, _, truefx = tv.load_replay(path)
    assert len(kraken["EUR/USD"]) == 1 and [q.ts_ms for q in truefx["EUR/USD"]] == [900, 1_100]


def test_analyse_adds_truefx_control_when_truefx_present():
    duka = {"EUR/USD": _path_quotes(0.0, step_ms=100)}
    kraken = {"EUR/USD": _path_quotes(-3.8)}
    truefx = {"EUR/USD": _path_quotes(0.05)}
    result = tv.analyse(kraken, duka, [], name="x", kind="session", path="x", truefx_by_pair=truefx)
    assert result["truefx_control"]["EUR/USD"]["kraken_minus_truefx"]["mean_pips"] == pytest.approx(-3.85, abs=0.02)
    text = tv.render_markdown([result])
    assert "### TrueFX control" in text
    assert "agree to about 0.1 pip" in text
    assert "belongs to Kraken" in text


# ------------------------------------------------------------------ Bitstamp as leg B

def test_load_bitstamp_reads_the_sessions_utc_dates(tmp_path):
    day1_end = 1_796_688_000_000          # 2026-12-08 00:00:00 UTC
    _write_jsonl(tmp_path / "2026-12-07" / "bitstamp.jsonl", [
        _row("bitstamp", "EURUSD", day1_end - 5_000, 1.0847, 1.0849, qty=900.0),
        _row("bitstamp", "GBPUSD", day1_end - 4_000, 1.2700, 1.2702, qty=800.0),
        _row("bitstamp", "EURUSD", day1_end - 9_000_000, 1.0, 1.0),     # far outside the window
    ])
    _write_jsonl(tmp_path / "2026-12-08" / "bitstamp.jsonl", [
        _row("bitstamp", "EURUSD", day1_end + 5_000, 1.0848, 1.0850, qty=700.0),
    ])
    quotes, files = tv.load_bitstamp(tmp_path, day1_end - 10_000, day1_end + 10_000)
    assert [q.ts_ms for q in quotes["EUR/USD"]] == [day1_end - 5_000, day1_end + 5_000]
    assert quotes["EUR/USD"][0].bid_qty == 900.0
    assert len(files) == 2 and set(quotes) == {"EUR/USD", "GBP/USD"}
    assert tv.load_bitstamp(tmp_path / "missing", 0, 1)[0] == {}


def test_bitstamp_mode_applies_lag_zero_and_no_fee_scenarios():
    kraken, bitstamp = _synthetic_pair(1_500)       # lag search would find +1500 ms
    kraken_q = {"EUR/USD": [tv.Quote(q.ts_ms, q.bid, q.ask, 100.0, 100.0) for q in kraken]}
    result = tv.analyse(kraken_q, {"EUR/USD": bitstamp}, [], name="x_bitstamp", kind="session", path="x",
                        venue_b="bitstamp")
    clock = result["clock_alignment"]["per_pair"]["EUR/USD"]
    assert clock["lag_ms"] == 1_500 and clock["applied_lag_ms"] == 0
    assert result["config"]["fee_scenarios"] == {}
    assert "unverified" in result["config"]["fee_note"]
    assert result["lag_sensitivity"] == {}
    row = result["results"]["1000"]
    assert row["fee_scenarios"] == {} and "gross_usd" in row
    assert row["breakeven"]["tiers"] is None and row["breakeven"]["kraken_fee_per_leg_pct"] is None


def test_bitstamp_crosses_are_named_for_the_venue():
    kraken = [tv.Quote(10_000, 1.1010, 1.1012, 500.0, 500.0)]
    bitstamp = [tv.Quote(9_990, 1.1000, 1.1002)]
    crosses = tv.detect_crosses("EUR/USD", kraken, bitstamp, lag_ms=0, max_age_ms=250, venue_b="bitstamp")
    assert crosses[0].buy_venue == "bitstamp" and crosses[0].sell_venue == "kraken"
    assert tv.detect_crosses("EUR/USD", kraken, bitstamp, max_age_ms=250)[0].buy_venue == "dukascopy"


def test_three_way_basis_compares_all_three_venues():
    duka = _path_quotes(0.0, step_ms=100)
    bitstamp = _path_quotes(-8.7)
    kraken = _path_quotes(-7.6)
    three = tv.three_way_basis("EUR/USD", kraken, bitstamp, duka)
    assert three["kraken_minus_bitstamp"]["mean_pips"] == pytest.approx(1.1, abs=0.02)
    assert three["kraken_minus_dukascopy"]["mean_pips"] == pytest.approx(-7.6, abs=0.02)
    assert three["bitstamp_minus_dukascopy"]["mean_pips"] == pytest.approx(-8.7, abs=0.02)


def test_render_markdown_labels_bitstamp_fees_unverified_and_shows_three_way():
    duka = {"EUR/USD": _path_quotes(0.0, step_ms=100)}
    bitstamp = {"EUR/USD": _path_quotes(-8.7)}
    kraken = {"EUR/USD": [tv.Quote(q.ts_ms, q.bid, q.ask, 300.0, 300.0) for q in _path_quotes(-7.6)]}
    result = tv.analyse(kraken, bitstamp, [], name="s_bitstamp", kind="session", path="s", venue_b="bitstamp",
                        dukascopy_by_pair=duka, dukascopy_missing_hours=[1_796_641_200_000])
    text = tv.render_markdown([result])
    assert "Fees are unverified for Bitstamp" in text
    assert "Three-way basis: Kraken vs Bitstamp vs Dukascopy" in text
    assert "2026-12-07 11:00 UTC" in text
    assert "--venue-b bitstamp" in text
    assert "fx_only_account" not in text.split("## s_bitstamp")[1]


# ------------------------------------------------------------------ headline text

def _tradable_result(net_pips: float) -> dict:
    kraken = [tv.Quote(10_000 + i * 60_000, 1.1000 + net_pips * 0.0001, 1.1001 + net_pips * 0.0001, 800.0, 800.0)
              for i in range(5)]
    duka = [tv.Quote(9_990 + i * 60_000, 1.0990, 1.0991) for i in range(5)]
    return tv.analyse({"EUR/USD": kraken}, {"EUR/USD": duka}, [], name="synthetic", kind="session", path="p")


def test_headline_states_fx_only_result_break_even_tier_and_depth():
    text = tv.render_markdown([_tradable_result(10.0)])
    head = text.split("## Headline")[1].split("## synthetic")[0]
    assert "no episode is profitable" in head
    assert "Break-even Kraken fee" in head
    assert "of 30-day crypto volume" in head
    assert "At Kraken's quoted depth" in head
    assert "capped profit" in head
    assert "retail" not in text.lower() and "institutional" not in text.lower()


def test_fx_only_headline_reports_a_profitable_episode_when_there_is_one():
    text = tv.render_markdown([_tradable_result(60.0)])       # 60 pips beats even 0.2035%
    head = text.split("## Headline")[1].split("## synthetic")[0]
    assert "no episode is profitable" not in head


def test_unfinished_dukascopy_hour_is_skipped_without_a_request(tmp_path, monkeypatch):
    monkeypatch.setattr(tv, "CACHE", tmp_path)
    monkeypatch.setattr(tv, "_download", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no request expected")))
    future_hour = (int(tv.time.time() * 1000) // 3_600_000 + 1) * 3_600_000
    missing: list[int] = []
    ticks = tv.load_dukascopy("EUR/USD", future_hour + 1_000, future_hour + 2_000, margin_ms=0,
                              missing_hours=missing)
    assert ticks == [] and missing == [future_hour]
    with pytest.raises(tv.HourNotPublished):
        tv.load_dukascopy("EUR/USD", future_hour + 1_000, future_hour + 2_000, margin_ms=0)
