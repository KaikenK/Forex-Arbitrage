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
    value = tv.episode_pnl(episode, notional=1_000_000.0, fees=tv.FEE_SCENARIOS["retail"])
    # gross = 0.0010 USD per unit x 1M; costs = 1.1005e6 x (0.20% + 0.0035%)
    assert value["gross"] == pytest.approx(1_000.0)
    assert value["costs"] == pytest.approx(1_100_500.0 * 0.002035)
    assert value["net"] == pytest.approx(1_000.0 - 1_100_500.0 * 0.002035)


def test_fee_arithmetic_usdjpy_uses_quote_currency_conversion():
    episode = _episode("USD/JPY", 150.00, 150.20)
    value = tv.episode_pnl(episode, notional=1_000_000.0, fees=tv.FEE_SCENARIOS["retail"])
    # One pip is 0.01 for JPY pairs and 0.20 JPY must be converted at the 150.10 mid.
    assert value["gross"] == pytest.approx(0.20 * 1_000_000.0 / 150.10)
    assert value["costs"] == pytest.approx(1_000_000.0 * 0.002035)
    assert value["net"] == pytest.approx(0.20 * 1_000_000.0 / 150.10 - 1_000_000.0 * 0.002035)


def test_institutional_scenario_uses_lower_fees():
    episode = _episode("EUR/USD", 1.1000, 1.1010)
    retail = tv.episode_pnl(episode, fees=tv.FEE_SCENARIOS["retail"])
    institutional = tv.episode_pnl(episode, fees=tv.FEE_SCENARIOS["institutional"])
    assert institutional["costs"] == pytest.approx(1_100_500.0 * 0.000010)
    assert institutional["net"] > retail["net"]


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
