"""Live per-currency bias (/v1/currency-index): same formula as research H6, live state only."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from market import currency_bias_core as core
from market.currency_bias_tracker import CurrencyBiasTracker, rolling_novelty
from market.runtime_factory import SentimentTap
from retrieval.embedder import LocalHashingEmbedder

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)


def _research_root() -> Path | None:
    env = os.environ.get("ARBEX_RESEARCH_ROOT")
    candidates = [Path(env)] if env else []
    here = Path(__file__).resolve()
    candidates += [here.parents[4] / "research", here.parents[5] / "Forex-Arbitrage" / "research"]
    for path in candidates:
        if (path / "semantic" / "currency_bias_core.py").exists():
            return path
    return None


def _tracker(clock, **settings) -> CurrencyBiasTracker:
    embedder = LocalHashingEmbedder(dimensions=64)
    return CurrencyBiasTracker(embedder.embed, clock=clock, settings={"zscore_min_history": 3, **settings})


def test_formula_is_byte_identical_to_the_research_copy() -> None:
    root = _research_root()
    if root is None:
        pytest.skip("research checkout not found (set ARBEX_RESEARCH_ROOT)")
    research = (root / "semantic" / "currency_bias_core.py").read_bytes()
    service = Path(core.__file__).read_bytes()
    assert hashlib.sha256(research).hexdigest() == hashlib.sha256(service).hexdigest()


def test_live_novelty_matches_the_research_definition() -> None:
    root = _research_root()
    if root is None:
        pytest.skip("research checkout not found")
    sys.path.insert(0, str(root.parent))
    try:
        import numpy as np
        from research.semantic.novelty import compute_novelty
    finally:
        sys.path.pop(0)
    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(8, 16))
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    times = [NOW + timedelta(hours=i) for i in range(8)]
    expected = {s.event_id: s.novelty for s in compute_novelty([str(i) for i in range(8)], times, vectors)}
    for i in range(8):
        live = rolling_novelty([list(v) for v in vectors[:i]], list(vectors[i]))
        assert (live is None and expected[str(i)] is None) or live == pytest.approx(expected[str(i)])


def test_usd_bullish_eur_bearish_makes_eur_usd_bearish() -> None:
    # Pair algebra only: the novelty / no-data policies are fixed explicitly so the few
    # synthetic headlines all count (the defaults follow H6 C7/C8; see the settings test).
    clock = {"now": NOW}
    tracker = _tracker(lambda: clock["now"], novelty_missing="as_novel", no_data_value="raw_zero")
    stamp = NOW - timedelta(hours=6)
    for k in range(6):   # warm-up history with mixed tone
        tracker.observe(headline=f"Dollar mixed as traders await data {k}", published_at=stamp - timedelta(hours=30 + k),
                        polarity=0.1 * (-1) ** k, confidence=0.9)
        tracker.observe(headline=f"Euro steady in quiet markets {k}", published_at=stamp - timedelta(hours=30 + k),
                        polarity=-0.1 * (-1) ** k, confidence=0.9)
    for k in range(4):
        tracker.observe(headline=f"Dollar surges as payrolls beat expectations, market cheers {k}",
                        published_at=stamp + timedelta(minutes=k), polarity=0.9, confidence=0.95)
        tracker.observe(headline=f"Euro slumps as eurozone economy weakens further {k}",
                        published_at=stamp + timedelta(minutes=k), polarity=-0.9, confidence=0.95)
    snap = tracker.snapshot()
    assert snap["currencies"]["USD"]["label"] == "bullish"
    assert snap["currencies"]["EUR"]["label"] == "bearish"
    pair = snap["pairs"]["EUR/USD"]
    assert pair["relative_bias"] < 0 and pair["label"] == "bearish"
    assert pair["components"]["base"] == "EUR" and pair["components"]["quote"] == "USD"
    assert snap["pairs"]["USD/JPY"]["relative_bias"] > 0
    assert snap["currencies"]["USD"]["top_headlines"], "contributing headlines are reported"


def test_headline_younger_than_15_minutes_is_not_used_yet() -> None:
    clock = {"now": NOW}
    tracker = _tracker(lambda: clock["now"], novelty_missing="as_novel")   # timing only; one headline
    tracker.observe(headline="Yen jumps as BoJ surprises markets", published_at=NOW - timedelta(minutes=5),
                    polarity=0.8, confidence=0.9)
    assert tracker.snapshot()["currencies"]["JPY"]["headline_count"] == 0
    clock["now"] = NOW + timedelta(minutes=11)
    assert tracker.snapshot()["currencies"]["JPY"]["headline_count"] == 1


def test_payload_declares_provisional_settings_gaps_and_horizon(tmp_path: Path) -> None:
    tracker = _tracker(lambda: NOW)
    snap = tracker.snapshot({"pair": "EUR/USD"})
    assert snap["horizon"]["label"] == "none established"
    assert snap["provisional_settings"]["novelty_missing"] == "drop_headline", "aligned with H6 C8"
    assert snap["provisional_settings"]["no_data_value"] == "z_zero", "aligned with H6 C7"
    assert any("consensus" in gap for gap in snap["live_input_gaps"])
    assert snap["pairs"]["EUR/USD"]["event_risk"]["release_proximity"] is None
    horizon = tmp_path / "h6_horizon.json"
    horizon.write_text(json.dumps({"horizon_minutes": 240, "label": "240 min"}), encoding="utf-8")
    tracker = CurrencyBiasTracker(LocalHashingEmbedder(16).embed, horizon_file=horizon, clock=lambda: NOW)
    assert tracker.snapshot()["horizon"]["horizon_minutes"] == 240


def test_default_drops_headlines_without_defined_novelty() -> None:
    """H6 C8 live: a currency's first stories have no novelty context and do not count."""
    tracker = _tracker(lambda: NOW)
    tracker.observe(headline="Yen jumps as BoJ surprises markets", published_at=NOW - timedelta(hours=1),
                    polarity=0.8, confidence=0.9)
    assert tracker.snapshot()["currencies"]["JPY"]["headline_count"] == 0


def test_event_risk_uses_recent_reaction_magnitudes() -> None:
    tracker = _tracker(lambda: NOW)
    tracker.observe(headline="Dollar jumps after CPI surprise, markets react", published_at=NOW - timedelta(minutes=20),
                    polarity=0.5, confidence=0.8,
                    pair_scores={"EUR/USD": {"magnitude": 0.0012, "confidence": 0.7}})
    risk = tracker.snapshot()["pairs"]["EUR/USD"]["event_risk"]
    assert risk["expected_move_bps"] == pytest.approx(12.0 * core.decay(20 / 60), abs=1e-3)
    assert risk["recent_scored_items"] == 1
    assert risk["risk_ratio"] is None and risk["baseline_move_bps"] is None, "baseline warming up"


def _feed_hourly(tracker, clock, hours, *, magnitude=0.0005, headline="Fed officials signal patience on rates"):
    """One fresh USD headline an hour, each arriving as it is published (the clock moves with it)."""
    for k in range(hours):
        clock["now"] = NOW - timedelta(hours=hours - k)
        tracker.observe(headline=f"{headline} {k}", published_at=clock["now"], polarity=0.0, confidence=0.5,
                        pair_scores={"EUR/USD": {"magnitude": magnitude, "confidence": 0.5}})
    clock["now"] = NOW


def test_event_risk_ratio_compares_like_with_like() -> None:
    clock = {"now": NOW}
    tracker = _tracker(lambda: clock["now"])
    _feed_hourly(tracker, clock, 20)                       # 20 ordinary items, 5 bps each
    tracker.observe(headline="Dollar jumps after CPI surprise", published_at=NOW,
                    polarity=0.5, confidence=0.8, pair_scores={"EUR/USD": {"magnitude": 0.0015, "confidence": 0.7}})
    risk = tracker.snapshot()["pairs"]["EUR/USD"]["event_risk"]
    assert risk["baseline_items"] == 21
    assert risk["baseline_move_bps"] == pytest.approx((20 * 5.0 + 15.0) / 21, abs=1e-3)   # 24 h mean
    assert risk["recent_mean_move_bps"] == pytest.approx(10.0)       # the CPI item and the one exactly 60 min old
    assert risk["risk_ratio"] == pytest.approx(10.0 / ((20 * 5.0 + 15.0) / 21), abs=1e-3)
    assert risk["expected_move_bps"] == pytest.approx(15.0)                          # largest move, just published


def test_an_ordinary_busy_hour_is_not_above_normal() -> None:
    """The old max/median ratio read several ordinary headlines in one hour as a busy-news spike."""
    clock = {"now": NOW}
    tracker = _tracker(lambda: clock["now"])
    _feed_hourly(tracker, clock, 20)
    for k, size in enumerate((0.0003, 0.0005, 0.0007, 0.0005)):     # four ordinary stories in the last hour
        clock["now"] = NOW - timedelta(minutes=40 - 10 * k)
        tracker.observe(headline=f"Dollar steady as traders await data {k}", published_at=clock["now"],
                        polarity=0.0, confidence=0.5, pair_scores={"EUR/USD": {"magnitude": size, "confidence": 0.5}})
    clock["now"] = NOW
    risk = tracker.snapshot()["pairs"]["EUR/USD"]["event_risk"]
    assert risk["risk_ratio"] == pytest.approx(1.0, abs=1e-3)


def test_old_news_is_not_an_event_risk_input() -> None:
    """A story published hours before it reached us enters the news component at its own time,
    but not the event-risk inputs (restart bursts of hours-old RSS items)."""
    clock = {"now": NOW}
    tracker = _tracker(lambda: clock["now"], novelty_missing="as_novel")
    tracker.observe(headline="Yen slides as BoJ holds rates", published_at=NOW - timedelta(hours=3),
                    polarity=-0.5, confidence=0.8, pair_scores={"USD/JPY": {"magnitude": 0.002, "confidence": 0.7}})
    assert len(tracker._pair_baseline["USD/JPY"]) == 0 and len(tracker._pair_risk["USD/JPY"]) == 0
    assert list(tracker._currencies["JPY"].times) == [(NOW - timedelta(hours=3)).timestamp()]
    tracker.observe(headline="Yen jumps as BoJ surprises markets", published_at=NOW - timedelta(minutes=90),
                    polarity=0.5, confidence=0.8, pair_scores={"USD/JPY": {"magnitude": 0.002, "confidence": 0.7}})
    assert len(tracker._pair_baseline["USD/JPY"]) == 1                 # within the two-hour limit


def test_risk_inputs_count_only_for_pairs_the_story_is_about() -> None:
    tracker = _tracker(lambda: NOW)
    all_pairs = {p: {"magnitude": 0.001, "confidence": 0.5} for p in ("EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF")}
    tracker.observe(headline="Yen slides as BoJ holds rates", published_at=NOW, polarity=-0.5, confidence=0.8,
                    pair_scores=all_pairs)
    assert {p: len(q) for p, q in tracker._pair_baseline.items() if q} == {"USD/JPY": 1}
    tracker.observe(headline="Stocks rally on tech earnings", published_at=NOW, polarity=0.5, confidence=0.8,
                    pair_scores=all_pairs)                             # no currency: no pair's risk
    assert sum(len(q) for q in tracker._pair_baseline.values()) == 1
    tracker.observe(headline="Consumer prices rise 0.3% in October", published_at=NOW, polarity=0.2, confidence=0.8,
                    pair_scores={"EUR/USD": {"magnitude": 0.002, "confidence": 0.6, "basis": "release"},
                                 "USD/JPY": {"magnitude": 0.001, "confidence": 0.5, "basis": "news"}})
    assert len(tracker._pair_baseline["EUR/USD"]) == 1                 # the release model scored this pair
    assert len(tracker._pair_baseline["USD/JPY"]) == 1                 # untagged news score: not added


def test_a_macro_headline_naming_a_country_is_about_its_currency() -> None:
    from market.currency_bias_tracker import macro_currencies

    assert core.tag_currencies("Germany November flash manufacturing PMI 55.0 vs 54.0 expected") == []
    assert macro_currencies("Germany November flash manufacturing PMI 55.0 vs 54.0 expected") == {"EUR"}
    assert macro_currencies("U.S. International Transactions and Investment Position, 2nd Quarter 2026") == {"USD"}
    assert macro_currencies("UK signs £8bn deal to ensure submarines are 'warfighting ready'") == set()   # no indicator
    assert macro_currencies("Inflation worries weigh on us all") == set()                                 # 'us', not U.S.
    tracker = _tracker(lambda: NOW)
    tracker.observe(headline="Germany November flash manufacturing PMI 55.0 vs 54.0 expected", published_at=NOW,
                    polarity=0.3, confidence=0.8,
                    pair_scores={p: {"magnitude": 0.001, "confidence": 0.5} for p in ("EUR/USD", "USD/JPY")})
    assert {p: len(q) for p, q in tracker._pair_baseline.items() if q} == {"EUR/USD": 1}


def test_risk_inputs_survive_a_restart(tmp_path: Path) -> None:
    risk = tmp_path / "risk.jsonl"
    clock = {"now": NOW}
    embed = LocalHashingEmbedder(dimensions=64).embed
    first = CurrencyBiasTracker(embed, clock=lambda: clock["now"], risk_file=risk)
    for k in range(25):                                    # one EUR/USD input an hour, 5 bps
        clock["now"] = NOW - timedelta(hours=25 - k)
        first.observe(headline=f"Fed officials signal patience on rates {k}", published_at=clock["now"],
                      polarity=0.0, confidence=0.5, pair_scores={"EUR/USD": {"magnitude": 0.0005, "confidence": 0.5}})
    clock["now"] = NOW
    before = first.snapshot()["pairs"]["EUR/USD"]["event_risk"]
    restarted = CurrencyBiasTracker(embed, clock=lambda: clock["now"], risk_file=risk)
    after = restarted.snapshot()["pairs"]["EUR/USD"]["event_risk"]
    assert after["baseline_items"] == before["baseline_items"] == 25
    assert after["baseline_move_bps"] == pytest.approx(5.0) and after["risk_ratio"] == before["risk_ratio"]
    clock["now"] = NOW + timedelta(days=8)                 # older than the 7-day baseline: dropped on load
    assert CurrencyBiasTracker(embed, clock=lambda: clock["now"], risk_file=risk).snapshot()[
        "pairs"]["EUR/USD"]["event_risk"]["baseline_items"] == 0


def test_observer_files_stories_at_the_publishers_time() -> None:
    from types import SimpleNamespace

    clock = {"now": NOW}
    tracker = _tracker(lambda: clock["now"], novelty_missing="as_novel")
    _, observer = tracker.hooks()
    published = NOW - timedelta(minutes=50)
    article = SimpleNamespace(headline="Yen jumps as BoJ surprises markets", article_text="", published_at=NOW,
                              metadata={"publisher_time": published.isoformat()})
    analysis = SimpleNamespace(event_id="e1", sentiment_score=0.5, confidence=0.8,
                               pair_scores={"USD/JPY": {"magnitude": 0.001, "confidence": 0.5}})
    observer(article, analysis)
    assert list(tracker._currencies["JPY"].times) == [published.timestamp()]
    assert tracker._pair_risk["USD/JPY"][0][0] == published.timestamp()


def test_a_publisher_clock_ahead_of_ours_is_filed_as_now() -> None:
    tracker = _tracker(lambda: NOW, novelty_missing="as_novel")
    tracker.observe(headline="Yen jumps as BoJ surprises markets", published_at=NOW + timedelta(hours=5),
                    polarity=0.5, confidence=0.8)
    assert list(tracker._currencies["JPY"].times) == [NOW.timestamp()]


def test_seen_headlines_survive_a_restart(tmp_path: Path) -> None:
    """After a restart, a re-sent backlog keeps the time it was first seen instead of reading as fresh news."""
    seen = tmp_path / "seen.jsonl"
    clock = {"now": NOW - timedelta(hours=4)}
    embed = LocalHashingEmbedder(dimensions=64).embed
    first = CurrencyBiasTracker(embed, clock=lambda: clock["now"], seen_file=seen)
    first.observe(headline="Yen slides as BoJ holds rates", published_at=None, polarity=-0.5, confidence=0.8,
                  pair_scores={"USD/JPY": {"magnitude": 0.002, "confidence": 0.7}})
    assert len(first._pair_baseline["USD/JPY"]) == 1                   # fresh when first seen
    clock["now"] = NOW
    restarted = CurrencyBiasTracker(embed, clock=lambda: clock["now"], seen_file=seen)
    restarted.observe(headline="Yen slides as BoJ holds rates", published_at=None, polarity=-0.5, confidence=0.8,
                      pair_scores={"USD/JPY": {"magnitude": 0.002, "confidence": 0.7}})
    assert list(restarted._currencies["JPY"].times) == [(NOW - timedelta(hours=4)).timestamp()]
    assert len(restarted._pair_baseline["USD/JPY"]) == 0               # four hours old: not a risk input
    restarted.observe(headline="Yen slides as BoJ holds rates", published_at=None, polarity=-0.5, confidence=0.8)
    assert len(restarted._currencies["JPY"].times) == 1                # a second copy in one run is dropped
    seen.write_text("not json\n" + seen.read_text(encoding="utf-8"), encoding="utf-8")
    assert len(CurrencyBiasTracker(embed, clock=lambda: NOW, seen_file=seen)._seen) == 1   # bad lines skipped


@pytest.mark.asyncio
async def test_sentiment_tap_passes_the_score_through_unchanged() -> None:
    seen = {}

    class Inner:
        async def score(self, context):
            return "inference"

    class Ctx:
        class event:
            event_id = "e1"

    tap = SentimentTap(Inner(), lambda event_id, inference: seen.update({event_id: inference}))
    assert await tap.score(Ctx()) == "inference"
    assert seen == {"e1": "inference"}


@pytest.mark.asyncio
async def test_route_serves_the_tracker_when_wired() -> None:
    from api.main import build_app
    from tests.api.test_routes import _build_service, _request

    tracker = _tracker(lambda: NOW)
    status, payload = await _request(build_app(_build_service(), currency_index_provider=tracker.snapshot),
                                     "GET", "/v1/currency-index")
    assert status == 200 and payload["enabled"] is True
    assert set(payload["pairs"]) == {"EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "USD/INR"}


def test_a_repeated_headline_is_not_a_new_story() -> None:
    """C38: a resent backlog used to add every copy as news and as event-risk input."""
    clock = [NOW]
    tracker = CurrencyBiasTracker(LocalHashingEmbedder(dimensions=64).embed, clock=lambda: clock[0])
    for headline in ("Dollar rallies as Fed signals hikes", "DOLLAR rallies as Fed signals hikes!"):
        tracker.observe(headline=headline, published_at=NOW, polarity=0.8, confidence=0.7,
                        pair_scores={"EUR/USD": {"magnitude": 0.001, "confidence": 0.6}})
    state = tracker._currencies["USD"]
    assert len(state.times) == 1 and len(tracker._pair_baseline["EUR/USD"]) == 1


def test_vectorised_novelty_equals_the_pure_python_definition() -> None:
    import numpy as np

    rng = np.random.default_rng(1)
    prior = rng.normal(size=(40, 32))
    prior /= np.linalg.norm(prior, axis=1, keepdims=True)
    vector = prior[0] * 0.5 + rng.normal(size=32) * 0.5
    vector /= np.linalg.norm(vector)
    sims = sorted((sum(a * b for a, b in zip(p, vector)) for p in prior), reverse=True)[:5]
    assert rolling_novelty(list(prior), vector) == pytest.approx(1 - sum(sims) / 5, abs=1e-12)
    assert rolling_novelty(list(prior[:2]), vector) is None
