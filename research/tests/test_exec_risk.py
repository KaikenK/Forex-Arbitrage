"""research.exec_risk on synthetic quotes: the tradable-after-delay outcome, the lag feature, gap grouping, the data guard."""
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from research import exec_risk as er


def series(rows):
    a = np.array(rows, dtype=float)
    return er.Series(a[:, 0], a[:, 1], a[:, 2], a[:, 3])


def opp(ts, *, buy_ask, sell_bid, gap, sym="EURUSD", buy="kraken", sell="truefx", det=0.8, ratio=None, release=None):
    return {"timestamp_ms": ts, "symbols": [sym], "buy_source": f"spot_{buy}_{sym.lower()}",
            "sell_source": f"spot_{sell}_{sym.lower()}", "estimated_profit_pips": gap, "raw_confidence_score": det,
            "confidence_score": det, "details": {"buy_ask": buy_ask, "sell_bid": sell_bid, "buy_spread": 0.0001, "sell_spread": 0.0001},
            "semantic_snapshot": {"risk_channel": {"penalty": 0.0, "inputs": {"risk_ratio": ratio, "release_proximity": release}}}}


def test_fees_are_both_legs_in_pips_of_the_pair():
    assert er.fee_pips("EURUSD", 1.08) == pytest.approx(0.1)
    assert er.fee_pips("USDJPY", 160.0) == pytest.approx(10 / (1e6 * 0.01 / 160.0))
    assert er.fee_pips("USDCHF", 0.85) == pytest.approx(10 / (1e6 * 0.0001 / 0.85))


def test_fresh_quote_skips_venue_quotes_made_before_the_detection():
    t0 = 10_000
    s = series([[t0 + 2_700, 1.0, 1.1, t0 - 500],      # received after the delay but priced before the gap: stale
                [t0 + 4_000, 1.0, 1.1, t0 + 2_000],
                [t0 + 5_300, 1.0, 1.1, t0 + 3_000]])
    assert er.fresh_after(s, t0) == 1
    k = series([[t0 + 1_300, 1.0, 1.1, math.nan], [t0 + 2_600, 1.0, 1.1, math.nan]])   # no exchange time: receipt counts
    assert er.fresh_after(k, t0) == 1
    assert er.fresh_after(series([[t0 + 20_000, 1.0, 1.1, math.nan]]), t0) is None   # nothing within the wait


def test_a_gap_that_closes_before_you_can_trade_is_not_tradable():
    t0 = 1_000_000
    pre = [[t0 - 300_000 + i * 1_300, 1.08000, 1.08002, math.nan] for i in range(230)]
    kr = series(pre + [[t0, 1.08000, 1.08002, math.nan], [t0 + 2_600, 1.08010, 1.08012, math.nan]])
    tf = series([[p[0], 1.08030, 1.08032, p[0] - 1_000] for p in pre]
                + [[t0, 1.08030, 1.08032, t0 - 1_000], [t0 + 2_700, 1.08033, 1.08035, t0 + 1_500]])
    q = {("EURUSD", "kraken"): kr, ("EURUSD", "truefx"): tf}
    # detected: buy Kraken 1.08002, sell TrueFX 1.08030 -> 2.8 pips quoted, of which 0.5 unusual (usual 2.3)
    row = er.gap_row({"o": opp(t0, buy_ask=1.08002, sell_bid=1.08030, gap=0.5), "n": 1}, q)
    assert row["usual"] == pytest.approx(2.3)
    # after the delay: 1.08033 - 1.08012 = 2.1 pips quoted - 2.3 usual = -0.2 unusual: gone
    assert row["edge_after"] == pytest.approx(-0.2)
    assert row["tradable"] is False and row["lag"] is False


def test_a_venue_that_jumped_while_the_other_stood_still_is_a_lag():
    t0 = 1_000_000
    base = [[t0 - 300_000 + i * 1_300, 1.08000, 1.08002, math.nan] for i in range(220)]   # ends 15 s before t0
    kr = series(base + [[t0 - 3_000, 1.08000, 1.08002, math.nan], [t0, 1.08000, 1.08002, math.nan],
                        [t0 + 2_600, 1.08050, 1.08052, math.nan]])
    tf = series([[p[0], 1.08000, 1.08002, p[0] - 900] for p in base]
                + [[t0 - 3_000, 1.08000, 1.08002, t0 - 3_900], [t0, 1.08050, 1.08052, t0 - 900],
                   [t0 + 2_700, 1.08050, 1.08052, t0 + 1_800]])
    q = {("EURUSD", "kraken"): kr, ("EURUSD", "truefx"): tf}
    row = er.gap_row({"o": opp(t0, buy_ask=1.08002, sell_bid=1.08050, gap=4.8,
                              release={"phase": "post_release", "minutes": 0.1}), "n": 1}, q)
    assert row["lag"] is True and row["move_s"] == pytest.approx(5.0) and row["move_b"] == pytest.approx(0.0)
    assert row["rel_min"] == pytest.approx(0.1)
    assert row["tradable"] is False                      # Kraken caught up: the 4.8-pip "gap" was never there


def test_detections_of_one_gap_are_grouped_and_counted():
    o = lambda ts, buy="kraken": opp(ts, buy_ask=1.0, sell_bid=1.0001, gap=0.2, buy=buy, sell="truefx" if buy == "kraken" else "kraken")
    eps = er.first_detections([o(0), o(1_000), o(2_500, buy="truefx"), o(3_900), o(9_000)])
    assert [e["o"]["timestamp_ms"] for e in eps] == [0, 2_500, 9_000]
    assert [e["n"] for e in eps] == [3, 1, 1]


def test_cloud_data_reserved_for_the_confirmatory_test_is_refused(tmp_path: Path):
    with pytest.raises(SystemExit):
        er.build(tmp_path, cloud=True, start=er.DEV_START, end=datetime(2026, 12, 8, tzinfo=UTC))
    (tmp_path / "2026-12-07").mkdir()
    assert er._guard(tmp_path / "2026-12-07", cloud=True) is False
    assert er._guard(tmp_path / "2026-12-07", cloud=False) is True


def test_the_fitted_score_finds_a_volatility_signal_the_detector_misses():
    rng = np.random.default_rng(0)
    rows = []
    for d in range(6):
        for _ in range(400):
            gap, sigma, ratio = rng.uniform(0.1, 1.5), rng.uniform(0.1, 1.0), rng.uniform(0.5, 4.0)
            z = (gap - 0.1) / (sigma * math.sqrt(2) * (1.6 if ratio >= 3 else 1.0))
            rows.append({"day": f"2026-11-{23 + d}", "pair": "EURUSD", "det": float(rng.uniform(0.3, 0.9)), "adj": 0.5,
                         "gap": gap, "fee": 0.1, "usual": 2.0, "spread_b": 0.1, "spread_s": 0.1, "move_b": 0.0,
                         "move_s": 0.0, "lag": False, "sigma": sigma, "age_ref_ms": 1000.0, "ratio": ratio,
                         "exp_move_bps": 10.0, "rel_min": math.nan, "hour": 12,
                         "tradable": bool(rng.random() < 1 / (1 + math.exp(-(2 * z - 1)))), "edge_after": z - 0.5})
    out = er.evaluate(rows, draws=20)
    assert out["auc"]["exec_risk"] > out["auc"]["detector"] + 0.1          # the detector here is noise
    assert set(out["auc"]) >= {"recorded_adjusted", "retail_ui_penalty", "ceiling_gbm", "exec_risk_no_news", "readable"}
    assert out["auc"]["readable"] > out["auc"]["detector"] + 0.1
