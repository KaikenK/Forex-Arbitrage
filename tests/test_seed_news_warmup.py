"""Seeding the news warm-up from a prediction log: risk inputs land in the service's files, once."""
import json
from datetime import UTC, datetime, timedelta

from tools.seed_news_warmup import seed

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)


def _row(headline, pair, received, published=None, magnitude=0.001):
    return {"headline": headline, "pair": pair, "magnitude": magnitude, "confidence": 0.7, "sentiment_score": 0.2,
            "basis": "news", "published_at": received.isoformat(), "publisher_time": (published or received).isoformat()}


def test_seed_writes_fresh_relevant_inputs_once(tmp_path):
    log = tmp_path / "live_predictions.jsonl"
    rows = []
    for k in range(25):                                         # 25 dollar headlines over two days, all pairs scored
        t = NOW - timedelta(hours=2 * k + 1)
        for pair in ("EUR/USD", "USD/JPY"):
            rows.append(_row(f"Fed officials signal patience on rates {k}", pair, t))
    rows.append(_row("Stocks rally on tech earnings", "EUR/USD", NOW - timedelta(hours=1)))          # no currency
    rows.append(_row("Yen slides as BoJ holds rates", "USD/JPY", NOW - timedelta(hours=1),
                     published=NOW - timedelta(hours=5)))                                          # stale on arrival
    rows.append(_row("Fed officials signal patience on rates old", "EUR/USD", NOW - timedelta(days=9)))  # outside 7 days
    log.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    history = tmp_path / "history"
    out = seed(log, history, 7, NOW.timestamp())
    assert out["headlines"] == 27 and out["per_pair"]["EUR/USD"] == 25 and out["per_pair"]["USD/JPY"] == 25
    risk = [json.loads(line) for line in (history / "currency_bias_risk_inputs.jsonl").read_text().splitlines()]
    assert len(risk) == 50 and {r["p"] for r in risk} == {"EUR/USD", "USD/JPY"}
    assert seed(log, history, 7, NOW.timestamp())["added"] == 0                 # a second run adds nothing
    assert (history / "currency_bias_risk_inputs.jsonl.bak").exists()
